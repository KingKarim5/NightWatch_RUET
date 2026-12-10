from __future__ import annotations

from typing import Any

from app.compiler import compile_ruleset
from app.features import compute_facts_map, eval_condition
from app.models import (
    DECISION_SEVERITY,
    DHAKA_TZ,
    MONEY_IN_TYPES,
    MONEY_OUT_TYPES,
    CompilationError,
    CompiledRule,
    CompiledRuleset,
    HistoryEntry,
    OpenHold,
    SessionState,
)
from app.validation import parse_iso_ts

ACK_BODY: dict[str, Any] = {
    "decision": "ACK",
    "reason_codes": ["NONE"],
    "matched_rules": [],
    "actions": [],
}


def _format_facts_for_explanation(facts: dict[str, Any]) -> str:
    if not facts:
        return "none"
    parts = []
    for k, v in facts.items():
        if isinstance(v, bool):
            parts.append(f"{k}={'true' if v else 'false'}")
        elif v is None:
            parts.append(f"{k}=null")
        else:
            parts.append(f"{k}={v}")
    return ", ".join(parts)


def apply_ruleset_compilation(session: SessionState, rules_obj: dict[str, Any], is_start: bool) -> tuple[int, dict[str, Any]]:
    """Compile ruleset for SESSION_START or RULES_UPDATE. Returns (status, body)."""
    try:
        compiled = compile_ruleset(rules_obj)
        session.rules = compiled
        return (200, dict(ACK_BODY))
    except CompilationError:
        if is_start:
            default_obj = rules_obj.get("default") or {}
            session.rules = CompiledRuleset(
                version=str(rules_obj.get("version", "")),
                default_decision=default_obj.get("decision", "APPROVE"),
                default_reason=default_obj.get("reason", "NONE"),
                rules=[],
            )
        return (422, {"error": "COMPILATION_FAILED"})


def process_event_in_order(session: SessionState, event: dict[str, Any]) -> tuple[int, dict[str, Any]]:
    """Execute one valid, in-order event against SessionState and return (status, body)."""
    seq: int = event["seq"]
    ev_type: str = event["type"]
    ts_dt = parse_iso_ts(event["ts"])
    ts_sec = int(ts_dt.timestamp())

    if ev_type == "RULES_UPDATE":
        status, body = apply_ruleset_compilation(session, event["rules"], is_start=False)
        if status == 200:
            session.history.append(HistoryEntry(seq=seq, event=event, ts_dt=ts_dt, ts_sec=ts_sec))
        return (status, body)

    if ev_type == "ANALYST_VERDICT":
        ref_seq: int = event["ref_seq"]
        verdict: str = event["verdict"]
        hold = session.open_holds.pop(ref_seq, None)
        if hold is not None:
            if verdict == "FRAUD":
                session.accounts[hold.account_id].available_balance += hold.amount
            elif verdict == "LEGIT":
                if hold.is_internal_transfer and hold.receiver_account_id:
                    session.accounts[hold.receiver_account_id].available_balance += hold.amount
        if verdict == "FRAUD" and ref_seq in session.transfers_by_seq:
            session.confirmed_fraud_payees.add(session.transfers_by_seq[ref_seq])
        session.history.append(HistoryEntry(seq=seq, event=event, ts_dt=ts_dt, ts_sec=ts_sec))
        return (200, dict(ACK_BODY))

    if ev_type not in MONEY_IN_TYPES and ev_type not in MONEY_OUT_TYPES:
        session.history.append(HistoryEntry(seq=seq, event=event, ts_dt=ts_dt, ts_sec=ts_sec))
        return (200, dict(ACK_BODY))

    # Track transfers for future ANALYST_VERDICT confirmed_fraud checks regardless of decision
    if ev_type == "TRANSFER":
        session.transfers_by_seq[seq] = event["counterparty"]["account_id"]

    acc = session.accounts[event["account_id"]]
    amount: int = event["amount"]

    # Step 1: Money coming in
    if ev_type in MONEY_IN_TYPES:
        acc.available_balance += amount
        session.history.append(HistoryEntry(seq=seq, event=event, ts_dt=ts_dt, ts_sec=ts_sec))
        return (
            200,
            {
                "decision": "APPROVE",
                "reason_codes": ["NONE"],
                "matched_rules": [],
                "actions": [],
                "balance_after": acc.available_balance,
                "explanation": f"APPROVE incoming {ev_type} of {amount} Taka.",
            },
        )

    # Step 2: Frozen account
    if acc.frozen:
        session.history.append(HistoryEntry(seq=seq, event=event, ts_dt=ts_dt, ts_sec=ts_sec))
        return (
            200,
            {
                "decision": "DECLINE",
                "reason_codes": ["ACCOUNT_FROZEN"],
                "matched_rules": [],
                "actions": [],
                "balance_after": acc.available_balance,
                "explanation": f"DECLINE {ev_type} (ACCOUNT_FROZEN): account {acc.account_id} is frozen.",
            },
        )

    # Step 3: Insufficient funds
    if acc.available_balance < amount:
        session.history.append(HistoryEntry(seq=seq, event=event, ts_dt=ts_dt, ts_sec=ts_sec))
        return (
            200,
            {
                "decision": "DECLINE",
                "reason_codes": ["INSUFFICIENT_FUNDS"],
                "matched_rules": [],
                "actions": [],
                "balance_after": acc.available_balance,
                "explanation": f"DECLINE {ev_type} (INSUFFICIENT_FUNDS): available balance {acc.available_balance} < amount {amount}.",
            },
        )

    # Step 4: Rule engine
    enabled_rules = sorted(
        (r for r in session.rules.rules if r.enabled),
        key=lambda r: (r.priority, r.id),
    )
    all_ref_facts: set[str] = set()
    for r in enabled_rules:
        all_ref_facts.update(r.referenced_facts)

    facts_map = compute_facts_map(all_ref_facts, event, session)
    eval_cache: dict[str, Any] = dict(facts_map)

    matched: list[CompiledRule] = []
    for r in enabled_rules:
        if eval_condition(r.when, event, session, eval_cache):
            matched.append(r)
            if r.stop:
                break

    if matched:
        decision = max((r.decision for r in matched), key=lambda d: DECISION_SEVERITY[d])
        seen_reasons: list[str] = []
        for r in matched:
            if r.reason not in seen_reasons:
                seen_reasons.append(r.reason)
        non_none = [rc for rc in seen_reasons if rc != "NONE"]
        reason_codes = non_none if non_none else ["NONE"]
        matched_rules = [r.id for r in matched]
        any_freeze = any(r.decision == "DECLINE" and r.freeze for r in matched)
    else:
        decision = session.rules.default_decision
        reason_codes = [session.rules.default_reason]
        matched_rules = []
        any_freeze = False

    # Step 5: Hold capacity
    if decision == "HOLD":
        ts_dhaka = ts_dt.astimezone(DHAKA_TZ)
        hour_key = (ts_dhaka.year, ts_dhaka.month, ts_dhaka.day, ts_dhaka.hour)
        used = session.holds_used_by_hour.get(hour_key, 0)
        if used >= session.hold_capacity_per_hour:
            decision = "APPROVE"
            reason_codes = ["HOLD_CAPACITY_EXCEEDED"]
        else:
            session.holds_used_by_hour[hour_key] = used + 1

    # Step 6: Freeze
    if decision == "DECLINE" and any_freeze:
        actions = [{"type": "FREEZE", "account_id": acc.account_id}]
        acc.frozen = True
    else:
        actions = []

    # Step 7: Apply and store
    is_internal = ev_type == "TRANSFER" and event.get("rail") == "INTERNAL"
    receiver_id = event["counterparty"]["account_id"] if is_internal else None

    if decision == "APPROVE":
        acc.available_balance -= amount
        if is_internal and receiver_id:
            session.accounts[receiver_id].available_balance += amount
    elif decision == "HOLD":
        acc.available_balance -= amount
        session.open_holds[seq] = OpenHold(
            seq=seq,
            account_id=acc.account_id,
            amount=amount,
            is_internal_transfer=is_internal,
            receiver_account_id=receiver_id,
        )

    session.history.append(HistoryEntry(seq=seq, event=event, ts_dt=ts_dt, ts_sec=ts_sec))

    rule_label = ", ".join(matched_rules) if matched_rules else "default"
    reason_label = ", ".join(reason_codes)
    explanation = (
        f"{decision} by {rule_label} ({reason_label}); "
        f"facts: {_format_facts_for_explanation(facts_map)}."
    )

    return (
        200,
        {
            "decision": decision,
            "reason_codes": reason_codes,
            "matched_rules": matched_rules,
            "actions": actions,
            "balance_after": acc.available_balance,
            "facts": facts_map,
            "explanation": explanation,
        },
    )
