"""Merged correctness suite: ordering/idempotency/concurrency + bank mechanics.

Spec: Problem Statement (PS) 5.1, 6, 8, 10, 12; Rule Language (RL) 1.2, 1.6, 1.8.

Layout:
  A. Ordering, idempotency, sessions and concurrency (black-box SessionManager / HTTP).
  B. Pipeline, ledger, holds, verdicts, freezes and facts (white-box engine).

Only spec-backed behaviour is asserted; tests deliberately record no reading for
questions the spec leaves open (for example, which decision wins when several
non-stop rules match with different decisions).  No app code is modified.
"""

from __future__ import annotations

import asyncio
import time
import uuid
from concurrent.futures import ThreadPoolExecutor

from fastapi.testclient import TestClient

from app.engine import process_event_in_order
from app.main import app
from app.models import (
    AccountState,
    CompiledRule,
    CompiledRuleset,
    ConditionLeaf,
    SessionState,
)
from app.session import SessionManager

T0 = "2026-12-10T22:00:00+06:00"
NIGHT_END = "2026-12-11T04:00:00+06:00"
ACK = {
    "decision": "ACK",
    "reason_codes": ["NONE"],
    "matched_rules": [],
    "actions": [],
}


# --------------------------------------------------------------------- builders


def _ts(seq: int, hh: int = 22, mm: int | None = None, ss: int = 0) -> str:
    """A whole-second +06:00 timestamp that increases with seq by default."""
    return f"2026-12-10T{hh:02d}:{(seq if mm is None else mm):02d}:{ss:02d}+06:00"


def _customer(home_geo: str = "Dhaka") -> dict:
    return {
        "id": "C-1",
        "segment": "SALARIED",
        "age_band": "26-35",
        "account_age_days": 365,
        "last_active_days": 1,
        "avg_monthly_out": 10000,
        "home_geo": home_geo,
    }


def _start(
    sid: str,
    *,
    gap: int = 200,
    balance: int = 1000,
    cap: int = 5,
    decision: str = "APPROVE",
    reason: str = "NONE",
) -> dict:
    return {
        "session_id": sid,
        "seq": 1,
        "type": "SESSION_START",
        "ts": T0,
        "received_at": T0,
        "config": {
            "night_start": T0,
            "night_end": NIGHT_END,
            "hold_capacity_per_hour": cap,
            "gap_timeout_ms": gap,
            "accounts": [{"account_id": "A-1", "customer_id": "C-1", "balance": balance}],
            "rules": {
                "version": "R-1",
                "default": {"decision": decision, "reason": reason},
                "rules": [],
            },
        },
    }


def _rules_update(sid: str, seq: int, decision: str, reason: str) -> dict:
    ts = _ts(seq)
    return {
        "session_id": sid,
        "seq": seq,
        "type": "RULES_UPDATE",
        "ts": ts,
        "received_at": ts,
        "rules": {
            "version": "R-2",
            "default": {"decision": decision, "reason": reason},
            "rules": [],
        },
    }


def _login(sid: str, seq: int, success=True, ts: str | None = None) -> dict:
    ts = ts or _ts(seq)
    return {
        "session_id": sid,
        "seq": seq,
        "type": "LOGIN",
        "ts": ts,
        "received_at": ts,
        "customer": _customer(),
        "device_id": "D-1",
        "geo": "Dhaka",
        "success": success,
    }


def _sim_swap(sid: str, seq: int, home_geo: str = "Dhaka", ts: str | None = None) -> dict:
    ts = ts or _ts(seq)
    return {
        "session_id": sid,
        "seq": seq,
        "type": "SIM_SWAP",
        "ts": ts,
        "received_at": ts,
        "customer": _customer(home_geo),
    }


def _bill_pay(
    sid: str, seq: int, amount: int = 100, account: str = "A-1", ts: str | None = None
) -> dict:
    ts = ts or _ts(seq)
    return {
        "session_id": sid,
        "seq": seq,
        "type": "BILL_PAY",
        "ts": ts,
        "received_at": ts,
        "customer": _customer(),
        "account_id": account,
        "amount": amount,
        "biller_category": "ELECTRICITY",
    }


def _salary(sid: str, seq: int, amount: int, ts: str | None = None) -> dict:
    ts = ts or _ts(seq)
    return {
        "session_id": sid,
        "seq": seq,
        "type": "SALARY_CREDIT",
        "ts": ts,
        "received_at": ts,
        "customer": _customer(),
        "account_id": "A-1",
        "amount": amount,
        "source": "ACME LTD",
    }


def _remittance(sid: str, seq: int, amount: int, ts: str | None = None) -> dict:
    ts = ts or _ts(seq)
    return {
        "session_id": sid,
        "seq": seq,
        "type": "REMITTANCE_IN",
        "ts": ts,
        "received_at": ts,
        "customer": _customer(),
        "account_id": "A-1",
        "amount": amount,
        "source_country": "MY",
    }


def _transfer(
    seq: int,
    amount: int,
    *,
    sid: str = "S-T",
    rail: str = "NPSB",
    cp: str = "X-900",
    account: str = "A-1",
    first_seen: str | None = None,
    ts: str | None = None,
) -> dict:
    ts = ts or _ts(seq)
    return {
        "session_id": sid,
        "seq": seq,
        "type": "TRANSFER",
        "ts": ts,
        "received_at": ts,
        "customer": _customer(),
        "account_id": account,
        "amount": amount,
        "rail": rail,
        "device_id": "D-1",
        "geo": "Dhaka",
        "counterparty": {
            "account_id": cp,
            "bank": "Other Bank",
            "name": "Payee",
            "first_seen": first_seen,
        },
    }


def _verdict(sid: str, seq: int, ref_seq: int, outcome: str, ts: str | None = None) -> dict:
    ts = ts or _ts(seq)
    return {
        "session_id": sid,
        "seq": seq,
        "type": "ANALYST_VERDICT",
        "ts": ts,
        "received_at": ts,
        "ref_seq": ref_seq,
        "verdict": outcome,
    }


def _session_end(sid: str, seq: int, ts: str | None = None) -> dict:
    ts = ts or _ts(seq)
    return {
        "session_id": sid,
        "seq": seq,
        "type": "SESSION_END",
        "ts": ts,
        "received_at": ts,
    }


def _rule(
    rid: str,
    priority: int,
    decision: str,
    reason: str,
    *,
    fact: str = "event.amount",
    op: str = "gte",
    value=0,
    freeze: bool = False,
    stop: bool = True,
    enabled: bool = True,
    refs: set[str] | None = None,
) -> CompiledRule:
    return CompiledRule(
        id=rid,
        priority=priority,
        enabled=enabled,
        when=ConditionLeaf(fact=fact, op=op, value=value),
        decision=decision,
        reason=reason,
        freeze=freeze,
        stop=stop,
        referenced_facts=frozenset(refs if refs is not None else {fact}),
    )


def _ruleset(*rules: CompiledRule, default: str = "APPROVE", reason: str = "NONE") -> CompiledRuleset:
    return CompiledRuleset(
        version="R-T", default_decision=default, default_reason=reason, rules=list(rules)
    )


def _session(
    *,
    cap: int = 10,
    balances: dict[str, tuple[str, int]] | None = None,
    rules: CompiledRuleset | None = None,
) -> SessionState:
    sess = SessionState(
        session_id="S-T",
        night_start=T0,
        night_end=NIGHT_END,
        hold_capacity_per_hour=cap,
        gap_timeout_ms=1500,
    )
    for aid, (cid, bal) in (
        balances or {"A-1": ("C-1", 10000), "A-2": ("C-2", 500)}
    ).items():
        sess.accounts[aid] = AccountState(account_id=aid, customer_id=cid, available_balance=bal)
    sess.rules = rules if rules is not None else _ruleset()
    return sess


def _hold_rule(refs: set[str] | None = None) -> CompiledRule:
    return _rule(
        "R-HOLD", 10, "HOLD", "MULE_ACTIVITY", value=1000, refs=refs or {"event.amount"}
    )


# =============================================================================
# A. Ordering, idempotency, sessions, concurrency
# =============================================================================


def test_duplicate_buffered_seq_same_payload_replays_and_different_payload_409():
    async def run() -> None:
        mgr = SessionManager()
        assert (await mgr.handle_event(_start("S-BUF", gap=300)))[0] == 200
        assert (await mgr.handle_event(_login("S-BUF", 2)))[0] == 200  # next_seq == 3

        # seq 4 arrives before seq 3: buffered, not executed.
        original = asyncio.create_task(mgr.handle_event(_sim_swap("S-BUF", 4)))
        await asyncio.sleep(0.05)
        assert not original.done(), "seq 4 must be held back while seq 3 is missing"

        assert await mgr.handle_event(_sim_swap("S-BUF", 4, home_geo="Rajshahi")) == (
            409,
            {"error": "PAYLOAD_MISMATCH"},
        )

        duplicate = asyncio.create_task(mgr.handle_event(_sim_swap("S-BUF", 4)))
        await asyncio.sleep(0.02)
        assert not duplicate.done()

        assert (await mgr.handle_event(_sim_swap("S-BUF", 3)))[0] == 200
        r_original, r_duplicate = await asyncio.gather(original, duplicate)
        assert r_original == r_duplicate == (200, ACK)

        # After processing: equal payload replays, differing payload 409s.
        assert await mgr.handle_event(_sim_swap("S-BUF", 4)) == r_original
        assert await mgr.handle_event(_sim_swap("S-BUF", 4, home_geo="Rajshahi")) == (
            409,
            {"error": "PAYLOAD_MISMATCH"},
        )

    asyncio.run(run())


def test_duplicate_after_processing_replays_stored_response_after_rules_change():
    async def run() -> None:
        mgr = SessionManager()
        assert (await mgr.handle_event(_start("S-IDEM", gap=150, balance=1000)))[0] == 200

        r2 = await mgr.handle_event(_bill_pay("S-IDEM", 2, 100))
        assert r2[0] == 200 and r2[1]["decision"] == "APPROVE"
        assert r2[1]["balance_after"] == 900

        # Complete replacement of the ruleset: the same event would now DECLINE.
        assert await mgr.handle_event(
            _rules_update("S-IDEM", 3, "DECLINE", "MULE_ACTIVITY")
        ) == (200, ACK)
        r4 = await mgr.handle_event(_bill_pay("S-IDEM", 4, 100))
        assert r4[1]["decision"] == "DECLINE" and r4[1]["balance_after"] == 900

        # The duplicate repeats the first answer and moves no money.
        assert await mgr.handle_event(_bill_pay("S-IDEM", 2, 100)) == r2
        assert (await mgr.handle_event(_remittance("S-IDEM", 5, 50)))[1][
            "balance_after"
        ] == 950
        assert await mgr.handle_event(_bill_pay("S-IDEM", 2, 150)) == (
            409,
            {"error": "PAYLOAD_MISMATCH"},
        )

    asyncio.run(run())


def test_duplicate_bool_vs_int_is_payload_mismatch():
    """true and 1 are different JSON values; the seq is known, so the answer is 409."""

    async def run() -> None:
        mgr = SessionManager()
        assert (await mgr.handle_event(_start("S-BOOL", gap=150)))[0] == 200
        assert await mgr.handle_event(_login("S-BOOL", 2, success=True)) == (200, ACK)
        assert await mgr.handle_event(_login("S-BOOL", 2, success=1)) == (
            409,
            {"error": "PAYLOAD_MISMATCH"},
        )

    asyncio.run(run())


def test_duplicate_with_changed_account_is_payload_mismatch():
    """A known seq with a different payload answers 409 before other checks."""

    async def run() -> None:
        mgr = SessionManager()
        assert (await mgr.handle_event(_start("S-DUP-ACC", gap=150, balance=1000)))[0] == 200
        r2 = await mgr.handle_event(_bill_pay("S-DUP-ACC", 2, 100))
        assert r2[0] == 200 and r2[1]["balance_after"] == 900

        assert await mgr.handle_event(
            _bill_pay("S-DUP-ACC", 2, 100, account="A-404")
        ) == (409, {"error": "PAYLOAD_MISMATCH"})

        # The mismatching delivery had no effect.
        r3 = await mgr.handle_event(_bill_pay("S-DUP-ACC", 3, 100))
        assert r3[0] == 200 and r3[1]["balance_after"] == 800

    asyncio.run(run())


def test_given_up_seq_returns_stale_seq_and_has_no_ledger_effect():
    async def run() -> None:
        mgr = SessionManager()
        assert (await mgr.handle_event(_start("S-STALE", gap=150, balance=1000)))[0] == 200
        assert (await mgr.handle_event(_bill_pay("S-STALE", 2, 100)))[1][
            "balance_after"
        ] == 900

        # seq 3 never arrives; the gap timer gives it up and runs seq 4.
        r4 = await asyncio.wait_for(
            asyncio.create_task(mgr.handle_event(_bill_pay("S-STALE", 4, 200))), timeout=1.0
        )
        assert r4[0] == 200 and r4[1]["balance_after"] == 700

        assert await mgr.handle_event(_bill_pay("S-STALE", 3, 300)) == (
            409,
            {"error": "STALE_SEQ"},
        )
        assert (await mgr.handle_event(_remittance("S-STALE", 5, 50)))[1][
            "balance_after"
        ] == 750  # 1000 - 100 - 200 + 50

    asyncio.run(run())


def test_ooo_wave_4_then_3_returns_200_and_executes_3_before_4():
    async def run() -> None:
        mgr = SessionManager()
        assert (await mgr.handle_event(_start("S-WAVE", gap=1500, balance=1000)))[0] == 200
        assert (await mgr.handle_event(_login("S-WAVE", 2)))[0] == 200  # next_seq == 3

        t0 = time.monotonic()
        t4 = asyncio.create_task(mgr.handle_event(_bill_pay("S-WAVE", 4, 900)))
        await asyncio.sleep(0.03)
        t3 = asyncio.create_task(mgr.handle_event(_salary("S-WAVE", 3, 500)))
        r3, r4 = await asyncio.wait_for(asyncio.gather(t3, t4), timeout=2.0)
        assert time.monotonic() - t0 < 1.7

        assert r3[0] == r4[0] == 200
        # If 4 ran first it would be INSUFFICIENT_FUNDS; 3-first leaves 1500 then 600.
        assert r3[1]["decision"] == "APPROVE" and r3[1]["balance_after"] == 1500
        assert r4[1]["decision"] == "APPROVE" and r4[1]["balance_after"] == 600
        assert [h.seq for h in mgr.sessions["S-WAVE"].history] == [1, 2, 3, 4]

    asyncio.run(run())


def test_ooo_rules_update_does_not_apply_backwards():
    async def run() -> None:
        mgr = SessionManager()
        assert (await mgr.handle_event(_start("S-ORD-RULES", gap=300, balance=1000)))[0] == 200

        # next_seq == 2; seq 5 (rules) arrives before seq 4 (money), both buffered.
        t5 = asyncio.create_task(
            mgr.handle_event(_rules_update("S-ORD-RULES", 5, "DECLINE", "MULE_ACTIVITY"))
        )
        await asyncio.sleep(0.01)
        t4 = asyncio.create_task(mgr.handle_event(_bill_pay("S-ORD-RULES", 4, 100)))
        await asyncio.sleep(0.01)

        assert (await mgr.handle_event(_bill_pay("S-ORD-RULES", 2, 100)))[1][
            "balance_after"
        ] == 900
        assert (await mgr.handle_event(_bill_pay("S-ORD-RULES", 3, 100)))[1][
            "balance_after"
        ] == 800

        r4, r5 = await asyncio.wait_for(asyncio.gather(t4, t5), timeout=1.0)
        assert r5 == (200, ACK)
        assert r4[1]["decision"] == "APPROVE" and r4[1]["balance_after"] == 700

        r6 = await mgr.handle_event(_bill_pay("S-ORD-RULES", 6, 100))
        assert r6[1]["decision"] == "DECLINE" and r6[1]["balance_after"] == 700
        assert [h.seq for h in mgr.sessions["S-ORD-RULES"].history] == [1, 2, 3, 4, 5, 6]

    asyncio.run(run())


def test_chained_gaps_resolve_at_first_deadline_not_doubled():
    async def run() -> None:
        mgr = SessionManager()
        assert (await mgr.handle_event(_start("S-CHAIN", gap=1500, balance=1000)))[0] == 200
        assert (await mgr.handle_event(_login("S-CHAIN", 2)))[0] == 200  # next_seq == 3

        t0 = time.monotonic()
        t4 = asyncio.create_task(mgr.handle_event(_bill_pay("S-CHAIN", 4, 400)))
        await asyncio.sleep(0.03)
        t6 = asyncio.create_task(mgr.handle_event(_bill_pay("S-CHAIN", 6, 400)))

        r4 = await asyncio.wait_for(t4, timeout=3.0)
        e4 = time.monotonic() - t0
        r6 = await asyncio.wait_for(t6, timeout=3.0)
        e6 = time.monotonic() - t0

        assert r4[0] == 200 and r6[0] == 200
        assert 1.3 <= e4 <= 1.9, f"seq 4 resolved after {e4:.3f}s"
        assert 1.3 <= e6 <= 1.95, f"seq 6 resolved after {e6:.3f}s"
        assert e6 < 2.5, f"chained gap restarted a full timeout (seq 6 at {e6:.3f}s)"
        assert r4[1]["balance_after"] == 600 and r6[1]["balance_after"] == 200

        assert await mgr.handle_event(_bill_pay("S-CHAIN", 5, 100)) == (
            409,
            {"error": "STALE_SEQ"},
        )
        assert await mgr.handle_event(_login("S-CHAIN", 3)) == (
            409,
            {"error": "STALE_SEQ"},
        )

    asyncio.run(run())


def test_invalid_400_on_next_seq_does_not_consume_the_turn():
    async def run() -> None:
        mgr = SessionManager()
        assert (await mgr.handle_event(_start("S-400", gap=150, balance=1000)))[0] == 200

        bad2 = _login("S-400", 2)
        del bad2["device_id"]
        assert await mgr.handle_event(bad2) == (400, {"error": "MISSING_FIELD"})
        assert await mgr.handle_event(_login("S-400", 2, success=False)) == (200, ACK)

        assert await mgr.handle_event(_bill_pay("S-400", 3, 0)) == (
            400,
            {"error": "INVALID_FIELD"},
        )
        r3 = await mgr.handle_event(_bill_pay("S-400", 3, 100))
        assert r3[0] == 200 and r3[1]["balance_after"] == 900

        assert await mgr.handle_event(
            {
                "session_id": "S-400",
                "seq": 4,
                "type": "NOT_A_REAL_TYPE",
                "ts": _ts(4),
                "received_at": _ts(4),
            }
        ) == (400, {"error": "UNKNOWN_TYPE"})
        assert (await mgr.handle_event(_sim_swap("S-400", 4)))[0] == 200

    asyncio.run(run())


def test_unknown_account_and_unknown_session_do_not_block_or_consume_seq():
    async def run() -> None:
        mgr = SessionManager()

        t0 = time.monotonic()
        assert await mgr.handle_event(_sim_swap("S-UNK", 2)) == (
            400,
            {"error": "UNKNOWN_SESSION"},
        )
        assert time.monotonic() - t0 < 0.1
        assert (await mgr.handle_event(_start("S-UNK", gap=150)))[0] == 200
        assert (await mgr.handle_event(_sim_swap("S-UNK", 2)))[0] == 200

        assert (await mgr.handle_event(_start("S-UA", gap=300, balance=1000)))[0] == 200
        t0 = time.monotonic()
        assert await mgr.handle_event(_bill_pay("S-UA", 2, 100, account="A-404")) == (
            400,
            {"error": "UNKNOWN_ACCOUNT"},
        )
        assert time.monotonic() - t0 < 0.1
        assert (await mgr.handle_event(_bill_pay("S-UA", 2, 100)))[1][
            "balance_after"
        ] == 900

        # A future-seq 400 must not be buffered under that seq.
        t0 = time.monotonic()
        assert await mgr.handle_event(_bill_pay("S-UA", 5, 100, account="A-404")) == (
            400,
            {"error": "UNKNOWN_ACCOUNT"},
        )
        assert time.monotonic() - t0 < 0.1
        assert (await mgr.handle_event(_sim_swap("S-UA", 3)))[0] == 200
        assert (await mgr.handle_event(_sim_swap("S-UA", 4)))[0] == 200
        r5 = await mgr.handle_event(_bill_pay("S-UA", 5, 100))
        assert r5[0] == 200 and r5[1]["balance_after"] == 800

    asyncio.run(run())


def test_two_concurrent_sessions_isolated_balances_rulesets_and_holds():
    async def run() -> None:
        mgr = SessionManager()
        for sid, bal, cap in (("S-ISO-1", 1000, 5), ("S-ISO-2", 2000, 1)):
            assert (
                await mgr.handle_event(
                    _start(
                        sid,
                        gap=200,
                        balance=bal,
                        cap=cap,
                        decision="HOLD",
                        reason="MULE_ACTIVITY",
                    )
                )
            )[0] == 200

        events = [
            _bill_pay("S-ISO-1", 2, 100),
            _bill_pay("S-ISO-2", 2, 100),
            _bill_pay("S-ISO-1", 3, 100),
            _bill_pay("S-ISO-2", 3, 100),
        ]
        results = await asyncio.gather(*(mgr.handle_event(ev) for ev in events))
        assert all(r[0] == 200 for r in results)
        got = {(ev["session_id"], ev["seq"]): body for ev, (_, body) in zip(events, results)}

        assert got[("S-ISO-1", 2)]["decision"] == "HOLD"
        assert got[("S-ISO-1", 2)]["balance_after"] == 900
        assert got[("S-ISO-1", 3)]["decision"] == "HOLD"
        assert got[("S-ISO-1", 3)]["balance_after"] == 800
        assert got[("S-ISO-2", 2)]["decision"] == "HOLD"
        assert got[("S-ISO-2", 2)]["balance_after"] == 1900
        assert got[("S-ISO-2", 3)]["decision"] == "APPROVE"
        assert got[("S-ISO-2", 3)]["reason_codes"] == ["HOLD_CAPACITY_EXCEEDED"]
        assert got[("S-ISO-2", 3)]["balance_after"] == 1800

        # The update replaces only S-ISO-2's ruleset.
        assert await mgr.handle_event(
            _rules_update("S-ISO-2", 4, "DECLINE", "MULE_ACTIVITY")
        ) == (200, ACK)
        r1 = await mgr.handle_event(_bill_pay("S-ISO-1", 4, 100))
        r2 = await mgr.handle_event(_bill_pay("S-ISO-2", 5, 100))
        assert r1[1]["decision"] == "HOLD" and r1[1]["balance_after"] == 700
        assert r2[1]["decision"] == "DECLINE" and r2[1]["balance_after"] == 1800

        assert await mgr.handle_event(_bill_pay("S-ISO-1", 2, 100)) == (
            200,
            got[("S-ISO-1", 2)],
        )

    asyncio.run(run())


def test_rush_30_concurrent_requests_across_sessions_respond_within_8s():
    async def run() -> None:
        mgr = SessionManager()
        assert (await mgr.handle_event(_start("S-RUSH-1", gap=1500, balance=10000)))[0] == 200
        assert (await mgr.handle_event(_start("S-RUSH-2", gap=300, balance=10000)))[0] == 200
        assert (await mgr.handle_event(_start("S-RUSH-3", gap=300, balance=5000)))[0] == 200
        assert (await mgr.handle_event(_login("S-RUSH-1", 2)))[0] == 200

        entries: list[tuple[str, int, dict]] = []
        # seq 3 is missing: these eight requests are held back together (~1.5s).
        for seq in range(4, 12):
            entries.append(("S-RUSH-1", seq, _bill_pay("S-RUSH-1", seq, 500)))
        for seq in range(2, 13):
            entries.append(("S-RUSH-2", seq, _bill_pay("S-RUSH-2", seq, 1000)))
        for seq in range(2, 13):
            entries.append(("S-RUSH-3", seq, _bill_pay("S-RUSH-3", seq, 500)))
        assert len(entries) == 30

        t0 = time.monotonic()
        results = await asyncio.wait_for(
            asyncio.gather(*(mgr.handle_event(ev) for _, _, ev in entries)), timeout=8.0
        )
        assert time.monotonic() - t0 < 8.0
        assert all(r[0] == 200 for r in results), [
            (sid, seq, r) for (sid, seq, _), r in zip(entries, results) if r[0] != 200
        ]
        by_seq = {(sid, seq): body for (sid, seq, _), (_, body) in zip(entries, results)}

        assert sorted(
            by_seq[("S-RUSH-1", seq)]["balance_after"] for seq in range(4, 12)
        ) == [6000, 6500, 7000, 7500, 8000, 8500, 9000, 9500]
        for sid in ("S-RUSH-2", "S-RUSH-3"):
            assert [by_seq[(sid, seq)]["decision"] for seq in range(2, 12)] == [
                "APPROVE"
            ] * 10
            assert by_seq[(sid, 12)]["decision"] == "DECLINE"
            assert by_seq[(sid, 12)]["reason_codes"] == ["INSUFFICIENT_FUNDS"]
            assert by_seq[(sid, 12)]["balance_after"] == 0

    asyncio.run(run())


def test_duplicate_session_start_and_session_start_seq_must_be_one():
    async def run() -> None:
        mgr = SessionManager()
        first = await mgr.handle_event(_start("S-START", gap=150))
        assert first == (200, ACK)
        assert await mgr.handle_event(_start("S-START", gap=150)) == first

        changed = _start("S-START", gap=150)
        changed["config"]["accounts"][0]["balance"] = 9999
        assert await mgr.handle_event(changed) == (409, {"error": "PAYLOAD_MISMATCH"})

        misplaced = _start("S-START-2", gap=150)
        misplaced["seq"] = 2
        misplaced["ts"] = _ts(2)
        misplaced["received_at"] = _ts(2)
        assert await mgr.handle_event(misplaced) == (400, {"error": "INVALID_FIELD"})
        assert await mgr.handle_event(_login("S-START-2", 2)) == (
            400,
            {"error": "UNKNOWN_SESSION"},
        )
        assert (await mgr.handle_event(_start("S-START-2", gap=150)))[0] == 200
        assert (await mgr.handle_event(_login("S-START-2", 2)))[0] == 200
        assert (await mgr.handle_event(_login("S-START-2", 3)))[0] == 200
        assert await mgr.handle_event(_start("S-START-2", gap=150)) == (200, ACK)

    asyncio.run(run())


def test_pending_duplicate_with_different_payload_cannot_slip_through():
    async def run() -> None:
        mgr = SessionManager()
        assert (await mgr.handle_event(_start("S-PEND", gap=200, balance=1000)))[0] == 200

        original = asyncio.create_task(mgr.handle_event(_bill_pay("S-PEND", 4, 300)))
        await asyncio.sleep(0.03)
        assert not original.done()

        assert await mgr.handle_event(_bill_pay("S-PEND", 4, 500)) == (
            409,
            {"error": "PAYLOAD_MISMATCH"},
        )

        duplicate = asyncio.create_task(mgr.handle_event(_bill_pay("S-PEND", 4, 300)))
        await asyncio.sleep(0.02)
        assert not duplicate.done()

        assert (await mgr.handle_event(_login("S-PEND", 2)))[0] == 200
        assert (await mgr.handle_event(_sim_swap("S-PEND", 3)))[0] == 200
        r_original, r_duplicate = await asyncio.wait_for(
            asyncio.gather(original, duplicate), timeout=1.0
        )
        assert r_original == r_duplicate
        assert r_original[1]["decision"] == "APPROVE"
        assert r_original[1]["balance_after"] == 700  # the rejected 500 did not run

        assert await mgr.handle_event(_bill_pay("S-PEND", 4, 500)) == (
            409,
            {"error": "PAYLOAD_MISMATCH"},
        )
        assert await mgr.handle_event(_bill_pay("S-PEND", 4, 300)) == r_original
        assert (await mgr.handle_event(_remittance("S-PEND", 5, 1)))[1][
            "balance_after"
        ] == 701

    asyncio.run(run())


def test_http_threads_concurrent_requests_and_duplicate_consistency():
    sid = f"S-AGENT-HTTP-{uuid.uuid4().hex[:10]}"
    with TestClient(app) as client:
        assert client.get("/health").json() == {"status": "ok"}
        assert client.post("/decide", json=_start(sid, gap=300, balance=10000)).status_code == 200

        jobs = [(seq, _bill_pay(sid, seq, 1000)) for seq in range(2, 12)]
        jobs.append((6, _bill_pay(sid, 6, 1000)))
        jobs.append((6, _bill_pay(sid, 6, 1000)))
        with ThreadPoolExecutor(max_workers=10) as pool:
            futures = [(seq, pool.submit(client.post, "/decide", json=ev)) for seq, ev in jobs]
            responses = [(seq, fut.result(timeout=10)) for seq, fut in futures]

        assert all(resp.status_code == 200 for _, resp in responses), [
            (seq, resp.status_code) for seq, resp in responses
        ]
        bodies: dict[int, list[dict]] = {}
        for seq, resp in responses:
            bodies.setdefault(seq, []).append(resp.json())
        assert len(bodies[6]) == 3
        assert bodies[6][0] == bodies[6][1] == bodies[6][2]

        # Ten ordered debits consumed 10000 exactly once.
        assert sorted(
            {body["balance_after"] for seq_bodies in bodies.values() for body in seq_bodies}
        ) == list(range(0, 10000, 1000))

        bad = client.post("/decide", json=_bill_pay(sid, 6, 2000))
        assert bad.status_code == 409 and bad.json() == {"error": "PAYLOAD_MISMATCH"}

        dup = client.post("/decide", json=_start(sid, gap=300, balance=10000))
        assert dup.status_code == 200 and dup.json() == ACK
        changed = _start(sid, gap=300, balance=10000)
        changed["config"]["night_end"] = "2026-12-11T05:00:00+06:00"
        mismatch = client.post("/decide", json=changed)
        assert mismatch.status_code == 409
        assert mismatch.json() == {"error": "PAYLOAD_MISMATCH"}


# =============================================================================
# B. Pipeline, ledger, holds, verdicts, freezes, facts (engine)
# =============================================================================


def test_pipeline_steps_short_circuit_in_spec_order():
    # Step 1: money-in is credited even into a frozen account, without rules.
    sess = _session(
        balances={"A-1": ("C-1", 1000)},
        rules=_ruleset(_rule("R-DEC", 10, "DECLINE", "ACCOUNT_TAKEOVER", freeze=True)),
    )
    sess.accounts["A-1"].frozen = True
    status, body = process_event_in_order(sess, _salary("S-T", 2, 5000))
    assert status == 200
    assert (body["decision"], body["reason_codes"], body["matched_rules"], body["actions"]) == (
        "APPROVE",
        ["NONE"],
        [],
        [],
    )
    assert body["balance_after"] == 6000 and sess.accounts["A-1"].frozen is True
    assert not body.get("facts")

    # Step 2: frozen beats insufficient funds; no facts, no FREEZE action.
    sess = _session(
        balances={"A-1": ("C-1", 100)},
        rules=_ruleset(_rule("R-DEC", 10, "DECLINE", "ACCOUNT_TAKEOVER", freeze=True)),
    )
    sess.accounts["A-1"].frozen = True
    _, body = process_event_in_order(sess, _transfer(2, 5000))
    assert body["decision"] == "DECLINE" and body["reason_codes"] == ["ACCOUNT_FROZEN"]
    assert body["matched_rules"] == [] and body["actions"] == []
    assert body["balance_after"] == 100 and not body.get("facts")

    # Step 3: insufficient funds beats rules, freeze and capacity.
    sess = _session(
        balances={"A-1": ("C-1", 100)},
        cap=0,
        rules=_ruleset(
            _rule("R-HOLD", 5, "HOLD", "MULE_ACTIVITY", value=1000),
            _rule("R-FRZ", 10, "DECLINE", "ACCOUNT_TAKEOVER", value=1000, freeze=True),
        ),
    )
    _, body = process_event_in_order(sess, _transfer(2, 5000))
    assert body["decision"] == "DECLINE" and body["reason_codes"] == ["INSUFFICIENT_FUNDS"]
    assert body["matched_rules"] == [] and body["actions"] == []
    assert body["balance_after"] == 100
    assert sess.accounts["A-1"].frozen is False
    assert sess.open_holds == {} and sess.holds_used_by_hour == {}
    assert not body.get("facts")


def test_money_effects_and_balance_after_across_decisions():
    # APPROVE debits.
    sess = _session()
    _, body = process_event_in_order(sess, _transfer(2, 3000))
    assert body["decision"] == "APPROVE" and body["balance_after"] == 7000
    assert sess.accounts["A-1"].available_balance == 7000

    # HOLD reserves.
    sess = _session(rules=_ruleset(_hold_rule()))
    _, body = process_event_in_order(sess, _transfer(2, 3000))
    assert body["decision"] == "HOLD" and body["balance_after"] == 7000
    assert sess.open_holds[2].amount == 3000

    # DECLINE changes nothing.
    sess = _session(rules=_ruleset(_rule("R-DEC", 10, "DECLINE", "CARD_TESTING", value=1000)))
    _, body = process_event_in_order(sess, _transfer(2, 3000))
    assert body["decision"] == "DECLINE" and body["balance_after"] == 10000
    assert sess.accounts["A-1"].available_balance == 10000

    # Money-in credits.
    sess = _session()
    _, body = process_event_in_order(sess, _remittance("S-T", 2, 3000))
    assert body["decision"] == "APPROVE" and body["balance_after"] == 13000

    # PS 10.2 step 3: decline only when the balance is *lower* than the amount.
    sess = _session(balances={"A-1": ("C-1", 1000)})
    _, body = process_event_in_order(sess, _transfer(2, 1000))
    assert body["decision"] == "APPROVE" and body["balance_after"] == 0


def test_hold_capacity_limits_override_and_is_never_returned():
    # Two holds fit; the third becomes APPROVE, matched_rules unchanged.
    sess = _session(cap=2, rules=_ruleset(_hold_rule({"event.amount", "account.balance"})))
    _, b2 = process_event_in_order(sess, _transfer(2, 1000))
    _, b3 = process_event_in_order(sess, _transfer(3, 1000))
    _, b4 = process_event_in_order(sess, _transfer(4, 1000))
    assert b2["decision"] == b3["decision"] == "HOLD"
    assert b4["decision"] == "APPROVE"
    assert b4["reason_codes"] == ["HOLD_CAPACITY_EXCEEDED"]
    assert b4["matched_rules"] == ["R-HOLD"]
    assert b4["balance_after"] == 7000
    assert set(sess.open_holds) == {2, 3}
    assert set(sess.holds_used_by_hour.values()) == {2}
    # Facts see the balance just before this event (8000); event.* is never echoed.
    assert b4["facts"] == {"account.balance": 8000}

    # A verdict does not give the hour's capacity back.
    sess = _session(cap=1, rules=_ruleset(_hold_rule()))
    _, b2 = process_event_in_order(sess, _transfer(2, 1000))
    assert b2["decision"] == "HOLD" and b2["balance_after"] == 9000
    process_event_in_order(sess, _verdict("S-T", 3, 2, "FRAUD"))
    assert sess.accounts["A-1"].available_balance == 10000
    _, b4 = process_event_in_order(sess, _transfer(4, 1000))
    assert b4["decision"] == "APPROVE"
    assert b4["reason_codes"] == ["HOLD_CAPACITY_EXCEEDED"]
    assert b4["matched_rules"] == ["R-HOLD"]
    assert b4["balance_after"] == 9000
    assert sess.open_holds == {}
    assert set(sess.holds_used_by_hour.values()) == {1}


def test_hold_capacity_uses_dhaka_hour_and_zero_capacity():
    # 22:59 and 23:00 are different hours; the third hold in 23 is over capacity.
    sess = _session(cap=1, rules=_ruleset(_hold_rule()))
    _, b2 = process_event_in_order(sess, _transfer(2, 1000, ts=_ts(2, hh=22, mm=59)))
    _, b3 = process_event_in_order(sess, _transfer(3, 1000, ts=_ts(3, hh=23, mm=0)))
    _, b4 = process_event_in_order(sess, _transfer(4, 1000, ts=_ts(4, hh=23, mm=0, ss=30)))
    assert b2["decision"] == b3["decision"] == "HOLD"
    assert b4["decision"] == "APPROVE"
    assert b4["reason_codes"] == ["HOLD_CAPACITY_EXCEEDED"]
    assert b4["matched_rules"] == ["R-HOLD"]
    assert set(sess.open_holds) == {2, 3}
    assert set(sess.holds_used_by_hour) == {(2026, 12, 10, 22), (2026, 12, 10, 23)}

    # Capacity 0: every HOLD is converted to APPROVE and no capacity is used.
    sess = _session(cap=0, rules=_ruleset(_hold_rule()))
    _, b2 = process_event_in_order(sess, _transfer(2, 1000))
    _, b3 = process_event_in_order(sess, _transfer(3, 2000))
    for body in (b2, b3):
        assert body["decision"] == "APPROVE"
        assert body["reason_codes"] == ["HOLD_CAPACITY_EXCEEDED"]
        assert body["matched_rules"] == ["R-HOLD"]
    assert b2["balance_after"] == 9000 and b3["balance_after"] == 7000
    assert sess.open_holds == {} and sess.holds_used_by_hour == {}


def test_internal_transfer_hold_resolution_and_repeats():
    # HOLD reserves without crediting; LEGIT captures and credits once.
    sess = _session(rules=_ruleset(_hold_rule()))
    _, body = process_event_in_order(sess, _transfer(2, 2000, rail="INTERNAL", cp="A-2"))
    assert body["decision"] == "HOLD" and body["balance_after"] == 8000
    assert sess.accounts["A-1"].available_balance == 8000
    assert sess.accounts["A-2"].available_balance == 500
    hold = sess.open_holds[2]
    assert (hold.amount, hold.account_id, hold.is_internal_transfer, hold.receiver_account_id) == (
        2000,
        "A-1",
        True,
        "A-2",
    )

    assert process_event_in_order(sess, _verdict("S-T", 3, 2, "LEGIT"))[1] == ACK
    assert sess.accounts["A-1"].available_balance == 8000
    assert sess.accounts["A-2"].available_balance == 2500
    assert sess.open_holds == {}
    process_event_in_order(sess, _verdict("S-T", 4, 2, "LEGIT"))
    assert sess.accounts["A-2"].available_balance == 2500  # not credited twice

    # FRAUD releases the sender and never credits the receiver.
    sess = _session(rules=_ruleset(_hold_rule()))
    process_event_in_order(sess, _transfer(2, 2000, rail="INTERNAL", cp="A-2"))
    process_event_in_order(sess, _verdict("S-T", 3, 2, "FRAUD"))
    assert sess.accounts["A-1"].available_balance == 10000
    assert sess.accounts["A-2"].available_balance == 500
    process_event_in_order(sess, _verdict("S-T", 4, 2, "FRAUD"))
    assert sess.accounts["A-1"].available_balance == 10000  # not released twice


def test_analyst_verdict_no_effect_cases():
    # Verdict on a non-hold (capacity-overridden) and on a never-processed seq.
    sess = _session(cap=0, rules=_ruleset(_hold_rule()))
    _, b2 = process_event_in_order(sess, _transfer(2, 2000))
    assert b2["decision"] == "APPROVE"
    assert b2["reason_codes"] == ["HOLD_CAPACITY_EXCEEDED"]
    assert sess.accounts["A-1"].available_balance == 8000
    assert process_event_in_order(sess, _verdict("S-T", 3, 2, "LEGIT"))[1] == ACK
    assert sess.accounts["A-1"].available_balance == 8000
    assert process_event_in_order(sess, _verdict("S-T", 4, 999, "FRAUD"))[1] == ACK
    assert sess.accounts["A-1"].available_balance == 8000
    assert sess.confirmed_fraud_payees == set()

    # Verdict on an already resolved hold changes nothing.
    sess = _session(cap=1, rules=_ruleset(_hold_rule()))
    process_event_in_order(sess, _transfer(2, 2000))
    assert sess.accounts["A-1"].available_balance == 8000
    process_event_in_order(sess, _verdict("S-T", 3, 2, "LEGIT"))
    assert sess.accounts["A-1"].available_balance == 8000
    process_event_in_order(sess, _verdict("S-T", 4, 2, "FRAUD"))
    assert sess.accounts["A-1"].available_balance == 8000


def test_fraud_verdict_marks_payee_even_without_a_hold():
    rule = _rule(
        "R-FP",
        10,
        "DECLINE",
        "MULE_ACTIVITY",
        fact="counterparty.confirmed_fraud",
        op="eq",
        value=True,
        refs={"counterparty.confirmed_fraud"},
    )
    sess = _session(
        balances={"A-1": ("C-1", 100), "A-2": ("C-2", 500)},
        rules=_ruleset(rule),
    )

    _, b2 = process_event_in_order(sess, _transfer(2, 5000, cp="X-888"))
    assert b2["decision"] == "DECLINE" and b2["reason_codes"] == ["INSUFFICIENT_FUNDS"]
    assert sess.accounts["A-1"].available_balance == 100

    process_event_in_order(sess, _verdict("S-T", 3, 2, "FRAUD"))
    assert sess.confirmed_fraud_payees == {"X-888"}
    assert sess.accounts["A-1"].available_balance == 100

    process_event_in_order(sess, _salary("S-T", 4, 10000))
    assert sess.accounts["A-1"].available_balance == 10100

    _, b5 = process_event_in_order(sess, _transfer(5, 500, cp="X-888"))
    assert b5["decision"] == "DECLINE"
    assert b5["matched_rules"] == ["R-FP"]
    assert b5["facts"] == {"counterparty.confirmed_fraud": True}
    assert b5["balance_after"] == 10100

    _, b6 = process_event_in_order(sess, _transfer(6, 500, cp="X-999"))
    assert b6["decision"] == "APPROVE"
    assert b6["facts"] == {"counterparty.confirmed_fraud": False}
    assert b6["balance_after"] == 9600

    process_event_in_order(sess, _verdict("S-T", 7, 2, "FRAUD"))
    assert sess.accounts["A-1"].available_balance == 9600
    assert sess.confirmed_fraud_payees == {"X-888"}


def test_freeze_when_any_matched_decline_rule_says_freeze():
    sess = _session(
        rules=_ruleset(
            _rule("R-DEC-NOFREEZE", 10, "DECLINE", "CARD_TESTING", value=1000, stop=False),
            _rule("R-DEC-FREEZE", 20, "DECLINE", "MULE_ACTIVITY", value=1000, freeze=True, stop=False),
        )
    )
    _, body = process_event_in_order(sess, _transfer(2, 2000))
    assert body["decision"] == "DECLINE"
    assert body["matched_rules"] == ["R-DEC-NOFREEZE", "R-DEC-FREEZE"]
    assert body["actions"] == [{"type": "FREEZE", "account_id": "A-1"}]
    assert sess.accounts["A-1"].frozen is True

    # A DECLINE without freeze emits no action and does not freeze.
    sess = _session(
        rules=_ruleset(_rule("R-DEC", 10, "DECLINE", "CARD_TESTING", value=1000, freeze=False))
    )
    _, body = process_event_in_order(sess, _transfer(2, 2000))
    assert body["decision"] == "DECLINE" and body["actions"] == []
    assert sess.accounts["A-1"].frozen is False
    _, body = process_event_in_order(sess, _transfer(3, 100))
    assert body["decision"] == "APPROVE" and body["balance_after"] == 9900


def test_freeze_blocks_money_out_but_not_money_in():
    sess = _session(
        balances={"A-1": ("C-1", 20000)},
        rules=_ruleset(_rule("R-FRZ", 10, "DECLINE", "ACCOUNT_TAKEOVER", value=5000, freeze=True)),
    )
    _, b2 = process_event_in_order(sess, _transfer(2, 6000))
    assert b2["decision"] == "DECLINE"
    assert b2["actions"] == [{"type": "FREEZE", "account_id": "A-1"}]
    assert b2["balance_after"] == 20000

    _, b3 = process_event_in_order(sess, _transfer(3, 100))
    assert b3["reason_codes"] == ["ACCOUNT_FROZEN"]
    assert b3["matched_rules"] == [] and b3["actions"] == []
    assert b3["balance_after"] == 20000

    _, b4 = process_event_in_order(sess, _salary("S-T", 4, 1000))
    assert b4["decision"] == "APPROVE" and b4["balance_after"] == 21000

    _, b5 = process_event_in_order(sess, _bill_pay("S-T", 5, 100))
    assert b5["reason_codes"] == ["ACCOUNT_FROZEN"] and b5["balance_after"] == 21000


def test_facts_cover_enabled_rules_only_and_survive_stop():
    sess = _session(
        rules=_ruleset(
            _rule(
                "R-STOP",
                10,
                "HOLD",
                "ACCOUNT_TAKEOVER",
                value=1000,
                refs={"event.amount", "account.balance"},
                stop=True,
            ),
            _rule(
                "R-LATE",
                20,
                "DECLINE",
                "MULE_ACTIVITY",
                value=0,
                refs={"f.out_count_10m", "counterparty.first_seen_days", "counterparty.is_new"},
                stop=False,
            ),
            _rule(
                "R-DISABLED",
                1,
                "DECLINE",
                "CARD_TESTING",
                value=0,
                refs={"txn.hour", "f.failed_logins_45m"},
                enabled=False,
            ),
        )
    )
    _, body = process_event_in_order(sess, _transfer(2, 1000, cp="X-900", first_seen=None))
    assert body["decision"] == "HOLD" and body["matched_rules"] == ["R-STOP"]
    # Every enabled rule's non-event fact, including the rule skipped by stop.
    assert body["facts"] == {
        "account.balance": 10000,
        "counterparty.first_seen_days": None,
        "counterparty.is_new": True,
        "f.out_count_10m": 0,
    }
    assert not {"event.amount", "txn.hour", "f.failed_logins_45m"} & set(body["facts"])

    # Missing values are null; built-ins that do not apply to the event are null.
    sess = _session(
        rules=_ruleset(
            _rule(
                "R-MISS",
                10,
                "DECLINE",
                "CARD_TESTING",
                fact="txn.geo_is_home",
                op="eq",
                value=True,
                refs={
                    "txn.geo_is_home",
                    "account.balance",
                    "txn.hour",
                    "counterparty.is_new",
                    "counterparty.confirmed_fraud",
                },
            )
        )
    )
    _, body = process_event_in_order(sess, _bill_pay("S-T", 2, 100))
    assert body["decision"] == "APPROVE" and body["matched_rules"] == []
    assert body["facts"] == {
        "account.balance": 10000,
        "counterparty.confirmed_fraud": None,
        "counterparty.is_new": None,
        "txn.geo_is_home": None,
        "txn.hour": 22,
    }


def test_matched_rules_order_and_stop_flag():
    # RL 1.2: lower priority first; ties by id ascending code-point order.
    sess = _session(
        rules=_ruleset(
            _rule("R-Z", 10, "APPROVE", "NONE", stop=False),
            _rule("R-A", 10, "APPROVE", "NONE", stop=False),
            _rule("R-M", 5, "APPROVE", "NONE", stop=False),
            _rule("R-D", 15, "APPROVE", "NONE", stop=False),
        )
    )
    _, body = process_event_in_order(sess, _transfer(2, 1000))
    assert body["matched_rules"] == ["R-M", "R-A", "R-Z", "R-D"]
    assert body["decision"] == "APPROVE" and body["reason_codes"] == ["NONE"]
    assert body["balance_after"] == 9000

    # A matching stop rule ends evaluation; later rules are not evaluated.
    sess = _session(
        rules=_ruleset(
            _rule("R-STOP", 10, "DECLINE", "ACCOUNT_TAKEOVER", value=1000, stop=True),
            _rule("R-LATE", 20, "HOLD", "MULE_ACTIVITY", value=0, stop=False),
        )
    )
    _, body = process_event_in_order(sess, _transfer(2, 1000))
    assert body["matched_rules"] == ["R-STOP"]
    assert body["decision"] == "DECLINE"
    assert body["reason_codes"] == ["ACCOUNT_TAKEOVER"]
    assert body["actions"] == [] and body["balance_after"] == 10000


def test_history_contains_processed_events_only():
    async def run() -> None:
        mgr = SessionManager()
        assert (await mgr.handle_event(_start("S-H", gap=1500, balance=10000)))[0] == 200
        session = mgr.sessions["S-H"]

        deliveries = [
            _salary("S-H", 2, 1000, ts=_ts(2, mm=1)),
            _transfer(3, 20000, sid="S-H", ts=_ts(3, mm=2)),  # INSUFFICIENT_FUNDS
            _login("S-H", 4, ts=_ts(4, mm=3)),
            _verdict("S-H", 5, 3, "LEGIT", ts=_ts(5, mm=4)),
            _session_end("S-H", 6, ts=_ts(6, mm=5)),
        ]
        for ev in deliveries:
            assert (await mgr.handle_event(ev))[0] == 200

        original = session.stored_responses[2][2]
        assert await mgr.handle_event(deliveries[0]) == (200, original)
        assert [h.seq for h in session.history] == [1, 2, 3, 4, 5, 6]

        # A 400 is not in history and does not take its turn.
        bad = _transfer(7, 100, sid="S-H", ts=_ts(7, mm=6))
        del bad["amount"]
        assert await mgr.handle_event(bad) == (400, {"error": "MISSING_FIELD"})
        assert [h.seq for h in session.history] == [1, 2, 3, 4, 5, 6]
        assert 7 not in session.stored_responses
        assert (await mgr.handle_event(_session_end("S-H", 7, ts=_ts(7, mm=7))))[0] == 200
        assert [h.seq for h in session.history] == [1, 2, 3, 4, 5, 6, 7]

        # A given-up seq never reaches history; its late copy is stale.
        assert (await mgr.handle_event(_start("S-H2", gap=150)))[0] == 200
        session2 = mgr.sessions["S-H2"]
        t3 = asyncio.create_task(mgr.handle_event(_salary("S-H2", 3, 1000)))
        assert (await asyncio.wait_for(t3, timeout=1.0))[0] == 200
        assert [h.seq for h in session2.history] == [1, 3]
        assert await mgr.handle_event(_salary("S-H2", 2, 5000)) == (
            409,
            {"error": "STALE_SEQ"},
        )
        assert [h.seq for h in session2.history] == [1, 3]
        assert (await mgr.handle_event(_session_end("S-H2", 4)))[0] == 200
        assert [h.seq for h in session2.history] == [1, 3, 4]
        assert session2.skipped_seqs == {2}

    asyncio.run(run())
