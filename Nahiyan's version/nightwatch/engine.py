"""Night Watch engine: per-night state, ordering, idempotency and the decision pipeline.

Ordering model
--------------
Every valid event is parked in `pending[seq]` and the night is drained strictly
in seq order under a per-night lock. When the next seq is missing while later
ones wait, a gap timer (config.gap_timeout_ms) starts; when it fires, every
missing seq below the lowest waiting one is given up. A late copy of a given-up
seq is answered 409 STALE_SEQ. Duplicates replay the stored first answer.
"""
from __future__ import annotations

import asyncio
import json
import logging
import os
import time
from typing import Any, Optional

from .compiler import RulesetJob
from .facts import MISSING, FactContext, cond_facts, eval_cond, ts_seconds
from .keywords import MONEY_IN, MONEY_OUT, SEVERITY, is_reportable
from .render import render

log = logging.getLogger("nightwatch.engine")

ACK = {"decision": "ACK", "reason_codes": ["NONE"], "matched_rules": [], "actions": []}

# Interpretation switches (defaults = our reading of the spec).
COMBINE = os.getenv("NW_COMBINE", "severity")          # severity | first
REASON_DEDUPE = os.getenv("NW_REASON_DEDUPE", "1") != "0"

# Answers must leave well inside the grader's 8 s limit.
REQUEST_BUDGET_S = 7.2

# Extra wait before giving up a missing seq, on top of config.gap_timeout_ms. A wave's
# events leave the grader at most 100 ms apart, and a late copy of a really dropped event
# comes at least 4 s after its slot was given up (PS 6.2). So waiting up to 4 s can never
# change a correct answer, while it absorbs network/proxy jitter that would otherwise
# make us give up an event that was merely slow to arrive.
GAP_GRACE_S = max(0.0, min(2.0, float(os.getenv("NW_GAP_GRACE_MS", "1500")) / 1000.0))


def ack() -> tuple[int, dict]:
    return 200, dict(ACK, reason_codes=["NONE"], matched_rules=[], actions=[])


def err(status: int, code: str) -> tuple[int, dict]:
    return status, {"error": code}


def canonical(ev: dict) -> str:
    """Payload identity for duplicate detection. received_at is network metadata."""
    return json.dumps({k: v for k, v in ev.items() if k != "received_at"},
                      sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def _fmt(v: Any) -> str:
    if v is MISSING or v is None:
        return "null"
    if isinstance(v, bool):
        return "true" if v else "false"
    if isinstance(v, str):
        return json.dumps(v, ensure_ascii=False)
    return str(v)


class Session:
    def __init__(self, sid: str, start_ev: dict):
        cfg = start_ev["config"]
        self.sid = sid
        self.created = time.monotonic()
        self.lock = asyncio.Lock()
        self.gap_s = max(0, int(cfg.get("gap_timeout_ms", 1500))) / 1000.0 + GAP_GRACE_S
        self.hold_cap = int(cfg.get("hold_capacity_per_hour", 0))
        self.balances: dict[str, int] = {}
        self.owner: dict[str, str] = {}
        for a in cfg["accounts"]:
            self.balances[a["account_id"]] = int(a["balance"])
            self.owner[a["account_id"]] = a["customer_id"]
        self.frozen: set[str] = set()
        self.holds: dict[int, dict] = {}          # seq -> open/closed hold record
        self.hold_used: dict[str, int] = {}       # "YYYY-MM-DDTHH" -> holds used
        self.confirmed_payees: set[str] = set()
        self.history: list[dict] = []
        self.events: dict[int, dict] = {}         # processed events by seq
        self.done: dict[int, tuple[int, dict]] = {}
        self.canon: dict[int, str] = {}
        self.pending: dict[int, tuple[dict, str, asyncio.Future, float]] = {}
        self.given_up: set[int] = set()
        self.next_seq = 1
        self.ended = False
        self.timer: Optional[asyncio.Task] = None
        self.timer_seq: Optional[int] = None
        self.job: RulesetJob = RulesetJob(cfg["rules"])

    # ------------------------------------------------------------------ ordering

    async def submit(self, ev: dict, canon: str, arrival: float) -> tuple[int, dict]:
        seq = ev["seq"]
        if seq in self.done:
            return self.done[seq] if self.canon[seq] == canon else err(409, "PAYLOAD_MISMATCH")
        if seq in self.pending:
            _, pcanon, pfut, _ = self.pending[seq]
            if pcanon != canon:
                return err(409, "PAYLOAD_MISMATCH")
            return await self._await(pfut, arrival)
        if seq < self.next_seq or seq in self.given_up or self.ended:
            return err(409, "STALE_SEQ")
        fut = asyncio.get_running_loop().create_future()
        self.pending[seq] = (ev, canon, fut, arrival)
        await self.drain()
        return await self._await(fut, arrival)

    async def _await(self, fut: asyncio.Future, arrival: float) -> tuple[int, dict]:
        remaining = REQUEST_BUDGET_S + 0.6 - (time.monotonic() - arrival)
        try:
            return await asyncio.wait_for(asyncio.shield(fut), timeout=max(0.05, remaining))
        except asyncio.TimeoutError:
            log.error("session %s: request timed out waiting for its turn", self.sid)
            return ack()

    async def drain(self) -> None:
        async with self.lock:
            while self.next_seq in self.pending:
                seq = self.next_seq
                ev, canon, fut, arrival = self.pending.pop(seq)
                try:
                    resp = await self.process(ev, arrival)
                except Exception:  # never let one event kill the night
                    log.exception("session %s seq %s: processing failed", self.sid, seq)
                    resp = ack()
                self.done[seq] = resp
                self.canon[seq] = canon
                self.next_seq = seq + 1
                if not fut.done():
                    fut.set_result(resp)
            self._arm_gap_timer()

    def _arm_gap_timer(self) -> None:
        gap = bool(self.pending) and self.next_seq not in self.pending
        if not gap:
            if self.timer and not self.timer.done():
                self.timer.cancel()
            self.timer, self.timer_seq = None, None
            return
        if self.timer is not None and not self.timer.done() and self.timer_seq == self.next_seq:
            return  # already waiting for exactly this hole
        if self.timer is not None and not self.timer.done():
            self.timer.cancel()
        # We have been waiting for this hole since the earliest event behind it arrived,
        # so consecutive holes in one burst never stack their timeouts.
        waiting_since = min(p[3] for p in self.pending.values())
        delay = max(0.0, waiting_since + self.gap_s - time.monotonic())
        self.timer_seq = self.next_seq
        self.timer = asyncio.create_task(self._gap_wait(self.next_seq, delay))

    async def _gap_wait(self, hole: int, delay: float) -> None:
        try:
            await asyncio.sleep(delay)
        except asyncio.CancelledError:
            return
        async with self.lock:
            if self.next_seq == hole and self.pending and hole not in self.pending:
                low = min(self.pending)
                for s in range(hole, low):
                    self.given_up.add(s)
                log.info("session %s: gave up seq %s..%s", self.sid, hole, low - 1)
                self.next_seq = low
            if self.timer is asyncio.current_task():
                self.timer, self.timer_seq = None, None
        await self.drain()

    # ------------------------------------------------------------------ processing

    async def process(self, ev: dict, arrival: float) -> tuple[int, dict]:
        ev["_t"] = ts_seconds(ev["ts"])
        typ = ev["type"]
        seq = ev["seq"]
        try:
            if typ == "SESSION_START":
                return ack()
            if typ == "SESSION_END":
                self.ended = True
                return ack()
            if typ == "RULES_UPDATE":
                self.job = RulesetJob(ev["rules"], previous=self.job)
                return ack()
            if typ == "ANALYST_VERDICT":
                self._verdict(ev)
                return ack()
            if typ in MONEY_IN:
                acct = ev["account_id"]
                self.balances[acct] += ev["amount"]
                return 200, {
                    "decision": "APPROVE", "reason_codes": ["NONE"], "matched_rules": [],
                    "actions": [], "balance_after": self.balances[acct], "facts": {},
                    "explanation": f"APPROVE: incoming {typ} of {ev['amount']} Taka credited; "
                                   f"money coming in is never checked against the rules.",
                }
            if typ in MONEY_OUT:
                return await self._money_out(ev, arrival)
            return ack()
        finally:
            self.events[seq] = ev
            self.history.append(ev)

    def _verdict(self, ev: dict) -> None:
        ref = ev["ref_seq"]
        target = self.events.get(ref)
        if target is None:
            return  # never processed, given up, or still in the future
        hold = self.holds.get(ref)
        if hold is not None and hold["open"]:
            hold["open"] = False
            if ev["verdict"] == "FRAUD":
                self.balances[hold["account"]] += hold["amount"]          # released
            else:
                if hold.get("credit_to"):                                # captured
                    self.balances[hold["credit_to"]] += hold["amount"]
        if ev["verdict"] == "FRAUD" and target["type"] == "TRANSFER":
            payee = (target.get("counterparty") or {}).get("account_id")
            if isinstance(payee, str):
                self.confirmed_payees.add(payee)

    async def _money_out(self, ev: dict, arrival: float) -> tuple[int, dict]:
        acct, amt, seq = ev["account_id"], ev["amount"], ev["seq"]
        bal = self.balances[acct]

        def simple(code: str, why: str) -> tuple[int, dict]:
            return 200, {"decision": "DECLINE", "reason_codes": [code], "matched_rules": [],
                         "actions": [], "balance_after": bal, "facts": {},
                         "explanation": f"DECLINE ({code}): {why}"}

        if acct in self.frozen:
            return simple("ACCOUNT_FROZEN", f"account {acct} was frozen earlier tonight.")
        if bal < amt:
            return simple("INSUFFICIENT_FUNDS", f"available balance {bal} is lower than the amount {amt}.")

        # Step 4: rule engine
        budget = REQUEST_BUDGET_S - (time.monotonic() - arrival)
        rs = await self.job.ready(timeout=max(0.2, budget))
        ctx = FactContext(ev, self.history, bal, self.confirmed_payees)
        rules = [r for r in rs.rules if r.get("enabled", True)]
        rules.sort(key=lambda r: (r.get("priority", 0), r.get("id", "")))

        names: list[str] = []
        for r in rules:
            if r.get("when") is not None:
                cond_facts(r["when"], names)
        facts = {n: (None if ctx.get(n) is MISSING else ctx.get(n)) for n in names if is_reportable(n)}

        matched: list[dict] = []
        for r in rules:
            if r.get("when") is None:
                continue
            if eval_cond(r["when"], ctx):
                matched.append(r)
                if r.get("stop"):
                    break

        if matched:
            if COMBINE == "first":
                decision = matched[0]["then"]["decision"]
            else:  # the strictest matched outcome wins (DECLINE > HOLD > APPROVE)
                decision = max((m["then"]["decision"] for m in matched), key=lambda d: SEVERITY[d])
            # Organisers' clarification: reasons come only from the matched rules whose
            # decision is the winning one, in evaluation order.
            reasons: list[str] = []
            for m in matched:
                if m["then"]["decision"] != decision:
                    continue
                rc = m["then"].get("reason", "NONE")
                if rc != "NONE" and (rc not in reasons or not REASON_DEDUPE):
                    reasons.append(rc)
            reasons = reasons or ["NONE"]
        else:
            decision = rs.default.get("decision", "APPROVE")
            reasons = [rs.default.get("reason", "NONE") or "NONE"]
        matched_ids = [m["id"] for m in matched]

        # Step 5: analyst capacity, per Dhaka clock hour in which the event happened
        capacity_note = ""
        if decision == "HOLD":
            hour = ev["ts"][:13]
            if self.hold_used.get(hour, 0) >= self.hold_cap:
                decision, reasons = "APPROVE", ["HOLD_CAPACITY_EXCEEDED"]
                capacity_note = f" Analyst capacity for hour {hour[-2:]}:00 is used up, so it is approved."
            else:
                self.hold_used[hour] = self.hold_used.get(hour, 0) + 1

        # Step 6: freeze
        actions: list[dict] = []
        if decision == "DECLINE" and any(
                m["then"]["decision"] == "DECLINE" and m["then"].get("freeze") for m in matched):
            actions = [{"type": "FREEZE", "account_id": acct}]
            self.frozen.add(acct)

        # Step 7: money effect
        internal_to = None
        if ev["type"] == "TRANSFER" and ev.get("rail") == "INTERNAL":
            cp = (ev.get("counterparty") or {}).get("account_id")
            internal_to = cp if cp in self.balances else None
        if decision == "APPROVE":
            self.balances[acct] -= amt
            if internal_to:
                self.balances[internal_to] += amt
        elif decision == "HOLD":
            self.balances[acct] -= amt
            self.holds[seq] = {"account": acct, "amount": amt, "open": True, "credit_to": internal_to}

        fact_txt = ", ".join(f"{k}={_fmt(v)}" for k, v in facts.items())
        if matched_ids:
            why = f"{decision} by {', '.join(matched_ids)} ({', '.join(reasons)})"
        else:
            why = f"{decision}: no rule matched, ruleset {rs.version} default"
        explanation = f"{why}; facts: {fact_txt or 'none'}."
        for m in matched:
            explanation += f" {m['id']} matched: {render(m['when'], ctx)}."
        if matched and matched[-1].get("stop"):
            explanation += f" {matched[-1]['id']} stops evaluation."
        explanation += capacity_note
        if actions:
            explanation += f" Account {acct} frozen."

        return 200, {
            "decision": decision, "reason_codes": reasons, "matched_rules": matched_ids,
            "actions": actions, "balance_after": self.balances[acct], "facts": facts,
            "explanation": explanation,
        }


class Engine:
    def __init__(self) -> None:
        self.sessions: dict[str, Session] = {}
        self._create_lock = asyncio.Lock()

    async def submit(self, ev: dict) -> tuple[int, dict]:
        arrival = time.monotonic()
        sid, typ = ev["session_id"], ev["type"]
        canon = canonical(ev)
        s = self.sessions.get(sid)
        if s is None:
            if typ != "SESSION_START":
                return err(400, "UNKNOWN_SESSION")
            async with self._create_lock:
                s = self.sessions.get(sid)
                if s is None:
                    s = Session(sid, ev)
                    self.sessions[sid] = s
        if typ in MONEY_IN + MONEY_OUT and ev["account_id"] not in s.balances:
            return err(400, "UNKNOWN_ACCOUNT")
        if (typ == "TRANSFER" and ev.get("rail") == "INTERNAL"
                and (ev.get("counterparty") or {}).get("account_id") not in s.balances):
            return err(400, "UNKNOWN_ACCOUNT")
        return await s.submit(ev, canon, arrival)

    def prune(self, max_age_s: float = 6 * 3600) -> None:
        now = time.monotonic()
        for sid in [k for k, s in self.sessions.items() if now - s.created > max_age_s]:
            self.sessions.pop(sid, None)
