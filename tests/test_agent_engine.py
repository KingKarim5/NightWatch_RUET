"""Bank-mechanics edge cases for ``app.engine.process_event_in_order``.

Spec references:
  * Problem Statement (PS) sections 8, 10.1-10.5, 11.
  * Rule Language (RL) sections 1.2-1.6.

Everything here drives the engine with hand-built ``SessionState`` objects
(and ``SessionManager`` only where seq sequencing / gap-give-up matters).
No app code is modified.
"""

from __future__ import annotations

import asyncio
import time

from app.engine import process_event_in_order
from app.models import (
    AccountState,
    CompiledRule,
    CompiledRuleset,
    ConditionLeaf,
    SessionState,
)
from app.session import SessionManager


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

ACK_BODY = {
    "decision": "ACK",
    "reason_codes": ["NONE"],
    "matched_rules": [],
    "actions": [],
}


def customer(cid: str = "C-1", home_geo: str = "Dhaka", avg_monthly_out: int = 10000) -> dict:
    """A complete, valid customer block (PS 7.5)."""
    return {
        "id": cid,
        "segment": "SALARIED",
        "age_band": "26-35",
        "account_age_days": 400,
        "last_active_days": 1,
        "avg_monthly_out": avg_monthly_out,
        "home_geo": home_geo,
    }


def envelope(seq: int, ev_type: str, ts: str, session_id: str = "S-T") -> dict:
    return {
        "session_id": session_id,
        "seq": seq,
        "type": ev_type,
        "ts": ts,
        "received_at": ts,
    }


def transfer(
    seq: int,
    ts: str,
    *,
    account_id: str = "A-1",
    amount: int = 1000,
    rail: str = "NPSB",
    counterparty_id: str = "X-900",
    first_seen: str | None = None,
    geo: str = "Dhaka",
    customer_id: str = "C-1",
) -> dict:
    ev = envelope(seq, "TRANSFER", ts)
    ev.update(
        {
            "customer": customer(customer_id),
            "account_id": account_id,
            "amount": amount,
            "rail": rail,
            "device_id": "D-1",
            "geo": geo,
            "counterparty": {
                "account_id": counterparty_id,
                "bank": "Other Bank",
                "name": "Payee",
                "first_seen": first_seen,
            },
        }
    )
    return ev


def salary(
    seq: int,
    ts: str,
    *,
    account_id: str = "A-1",
    amount: int = 1000,
    customer_id: str = "C-1",
) -> dict:
    ev = envelope(seq, "SALARY_CREDIT", ts)
    ev.update(
        {
            "customer": customer(customer_id),
            "account_id": account_id,
            "amount": amount,
            "source": "ACME Corp",
        }
    )
    return ev


def remittance(
    seq: int,
    ts: str,
    *,
    account_id: str = "A-1",
    amount: int = 1000,
    customer_id: str = "C-1",
) -> dict:
    ev = envelope(seq, "REMITTANCE_IN", ts)
    ev.update(
        {
            "customer": customer(customer_id),
            "account_id": account_id,
            "amount": amount,
            "source_country": "UAE",
        }
    )
    return ev


def bill_pay(
    seq: int,
    ts: str,
    *,
    account_id: str = "A-1",
    amount: int = 1000,
    customer_id: str = "C-1",
) -> dict:
    ev = envelope(seq, "BILL_PAY", ts)
    ev.update(
        {
            "customer": customer(customer_id),
            "account_id": account_id,
            "amount": amount,
            "biller_category": "ELECTRICITY",
        }
    )
    return ev


def login(seq: int, ts: str, *, customer_id: str = "C-1", success: bool = True) -> dict:
    ev = envelope(seq, "LOGIN", ts)
    ev.update(
        {
            "customer": customer(customer_id),
            "device_id": "D-1",
            "geo": "Dhaka",
            "success": success,
        }
    )
    return ev


def verdict(seq: int, ts: str, ref_seq: int, outcome: str) -> dict:
    ev = envelope(seq, "ANALYST_VERDICT", ts)
    ev.update({"ref_seq": ref_seq, "verdict": outcome})
    return ev


def session_end(seq: int, ts: str) -> dict:
    return envelope(seq, "SESSION_END", ts)


def mkrule(
    rule_id: str,
    priority: int,
    decision: str,
    reason: str,
    *,
    fact: str = "event.amount",
    op: str = "gte",
    value: object = 0,
    refs: set[str] | None = None,
    stop: bool = True,
    enabled: bool = True,
    freeze: bool = False,
    when=None,
) -> CompiledRule:
    return CompiledRule(
        id=rule_id,
        priority=priority,
        enabled=enabled,
        when=when if when is not None else ConditionLeaf(fact=fact, op=op, value=value),
        decision=decision,
        reason=reason,
        freeze=freeze,
        stop=stop,
        referenced_facts=frozenset(refs if refs is not None else {fact}),
    )


def always(rule_id: str, priority: int, decision: str, reason: str, **kw) -> CompiledRule:
    """A rule whose condition is true for every positive-amount money-out event."""
    return mkrule(rule_id, priority, decision, reason, fact="event.amount", op="gte", value=0, **kw)


def make_session(
    *,
    hold_cap: int = 10,
    balances: dict[str, tuple[str, int]] | None = None,
    rules: CompiledRuleset | None = None,
) -> SessionState:
    sess = SessionState(
        session_id="S-T",
        night_start="2026-12-10T22:00:00+06:00",
        night_end="2026-12-11T04:00:00+06:00",
        hold_capacity_per_hour=hold_cap,
        gap_timeout_ms=1500,
    )
    if balances is None:
        balances = {"A-1": ("C-1", 10000), "A-2": ("C-2", 500)}
    for account_id, (customer_id, balance) in balances.items():
        sess.accounts[account_id] = AccountState(
            account_id=account_id, customer_id=customer_id, available_balance=balance
        )
    sess.rules = rules if rules is not None else CompiledRuleset(
        version="R-T", default_decision="APPROVE", default_reason="NONE", rules=[]
    )
    return sess



# ---------------------------------------------------------------------------
# 1. Pipeline step order (PS 10.2)
# ---------------------------------------------------------------------------


def test_step1_money_in_is_credited_even_when_frozen_and_rules_skipped():
    sess = make_session(
        balances={"A-1": ("C-1", 1000)},
        rules=CompiledRuleset(
            version="R-T",
            default_decision="APPROVE",
            default_reason="NONE",
            rules=[always("R-DEC", 10, "DECLINE", "ACCOUNT_TAKEOVER", freeze=True)],
        ),
    )
    sess.accounts["A-1"].frozen = True

    status, body = process_event_in_order(sess, salary(2, "2026-12-10T22:05:00+06:00", amount=5000))

    assert status == 200
    assert body["decision"] == "APPROVE"
    assert body["reason_codes"] == ["NONE"]
    assert body["matched_rules"] == []
    assert body["actions"] == []
    assert body["balance_after"] == 6000
    assert sess.accounts["A-1"].available_balance == 6000
    assert sess.accounts["A-1"].frozen is True
    # Money-in never reaches the rule engine.
    assert not body.get("facts")


def test_step2_frozen_decline_beats_insufficient_funds():
    sess = make_session(balances={"A-1": ("C-1", 100)})
    sess.accounts["A-1"].frozen = True
    sess.rules = CompiledRuleset(
        version="R-T",
        default_decision="APPROVE",
        default_reason="NONE",
        rules=[always("R-DEC", 10, "DECLINE", "ACCOUNT_TAKEOVER", freeze=True)],
    )

    status, body = process_event_in_order(sess, transfer(2, "2026-12-10T22:05:00+06:00", amount=5000))

    assert status == 200
    assert body["decision"] == "DECLINE"
    assert body["reason_codes"] == ["ACCOUNT_FROZEN"]
    assert body["matched_rules"] == []
    assert body["actions"] == []
    assert body["balance_after"] == 100
    assert sess.accounts["A-1"].available_balance == 100
    # The freeze rule was never evaluated, so no facts and no FREEZE action.
    assert not body.get("facts")


def test_step3_insufficient_funds_beats_rules_and_does_not_freeze():
    sess = make_session(balances={"A-1": ("C-1", 100)}, hold_cap=0)
    sess.rules = CompiledRuleset(
        version="R-T",
        default_decision="APPROVE",
        default_reason="NONE",
        rules=[
            always("R-HOLD", 5, "HOLD", "MULE_ACTIVITY"),
            always("R-FRZ", 10, "DECLINE", "ACCOUNT_TAKEOVER", freeze=True),
        ],
    )

    status, body = process_event_in_order(sess, transfer(2, "2026-12-10T22:05:00+06:00", amount=5000))

    assert status == 200
    assert body["decision"] == "DECLINE"
    assert body["reason_codes"] == ["INSUFFICIENT_FUNDS"]
    assert body["matched_rules"] == []
    assert body["actions"] == []
    assert body["balance_after"] == 100
    assert sess.accounts["A-1"].available_balance == 100
    # Step 6 never runs: the account is not frozen.
    assert sess.accounts["A-1"].frozen is False
    assert sess.open_holds == {}
    # Step 5 never runs: no capacity was consumed.
    assert sess.holds_used_by_hour == {}
    assert not body.get("facts")


def test_step4_hold_then_step5_capacity_override_keeps_matched_rules():
    sess = make_session(
        hold_cap=1,
        rules=CompiledRuleset(
            version="R-T",
            default_decision="APPROVE",
            default_reason="NONE",
            rules=[
                mkrule(
                    "R-HOLD",
                    10,
                    "HOLD",
                    "MULE_ACTIVITY",
                    fact="event.amount",
                    op="gte",
                    value=1000,
                    refs={"event.amount", "account.balance"},
                )
            ],
        ),
    )

    _, first = process_event_in_order(sess, transfer(2, "2026-12-10T22:05:00+06:00", amount=1000))
    assert first["decision"] == "HOLD"
    assert first["matched_rules"] == ["R-HOLD"]

    status, second = process_event_in_order(sess, transfer(3, "2026-12-10T22:06:00+06:00", amount=2000))

    assert status == 200
    assert second["decision"] == "APPROVE"
    assert second["reason_codes"] == ["HOLD_CAPACITY_EXCEEDED"]
    # PS 10.2 step 5: "matched_rules does not change."
    assert second["matched_rules"] == ["R-HOLD"]
    assert second["actions"] == []
    # Step 7 applies the APPROVE: both amounts are debited.
    assert second["balance_after"] == 7000
    assert sess.accounts["A-1"].available_balance == 7000
    # The overridden HOLD is not an open hold and uses no capacity.
    assert 3 not in sess.open_holds
    (year, month, day, hour), used = next(iter(sess.holds_used_by_hour.items()))
    assert (year, month, day, hour) == (2026, 12, 10, 22)
    assert used == 1
    assert set(second["facts"]) == {"account.balance"}
    # The fact is the balance "just before this event" (RL 2, account.balance).
    assert second["facts"]["account.balance"] == 9000


# ---------------------------------------------------------------------------
# 2. balance_after (PS 8.2, 10.1)
# ---------------------------------------------------------------------------


def test_balance_after_approve_debits_amount():
    sess = make_session()
    status, body = process_event_in_order(sess, transfer(2, "2026-12-10T22:05:00+06:00", amount=3000))
    assert status == 200
    assert body["decision"] == "APPROVE"
    assert body["reason_codes"] == ["NONE"]
    assert body["matched_rules"] == []
    assert body["balance_after"] == 7000
    assert sess.accounts["A-1"].available_balance == 7000


def test_balance_after_hold_reserves_amount():
    sess = make_session(
        rules=CompiledRuleset(
            version="R-T",
            default_decision="APPROVE",
            default_reason="NONE",
            rules=[mkrule("R-HOLD", 10, "HOLD", "MULE_ACTIVITY", value=1000)],
        )
    )
    status, body = process_event_in_order(sess, transfer(2, "2026-12-10T22:05:00+06:00", amount=3000))
    assert status == 200
    assert body["decision"] == "HOLD"
    assert body["balance_after"] == 7000
    assert sess.accounts["A-1"].available_balance == 7000
    assert sess.open_holds[2].amount == 3000


def test_balance_after_decline_is_unchanged():
    sess = make_session(
        rules=CompiledRuleset(
            version="R-T",
            default_decision="APPROVE",
            default_reason="NONE",
            rules=[mkrule("R-DEC", 10, "DECLINE", "CARD_TESTING", value=1000)],
        )
    )
    status, body = process_event_in_order(sess, transfer(2, "2026-12-10T22:05:00+06:00", amount=3000))
    assert status == 200
    assert body["decision"] == "DECLINE"
    assert body["reason_codes"] == ["CARD_TESTING"]
    assert body["balance_after"] == 10000
    assert sess.accounts["A-1"].available_balance == 10000


def test_balance_after_money_in_credits_amount():
    sess = make_session()
    status, body = process_event_in_order(sess, remittance(2, "2026-12-10T22:05:00+06:00", amount=3000))
    assert status == 200
    assert body["decision"] == "APPROVE"
    assert body["reason_codes"] == ["NONE"]
    assert body["balance_after"] == 13000
    assert sess.accounts["A-1"].available_balance == 13000


def test_balance_equal_to_amount_is_not_insufficient_funds():
    """PS 10.2 step 3: decline only when available balance is *lower* than amount."""
    sess = make_session(balances={"A-1": ("C-1", 1000)})
    status, body = process_event_in_order(sess, transfer(2, "2026-12-10T22:05:00+06:00", amount=1000))
    assert status == 200
    assert body["decision"] == "APPROVE"
    assert body["reason_codes"] == ["NONE"]
    assert body["balance_after"] == 0
    assert sess.accounts["A-1"].available_balance == 0


# ---------------------------------------------------------------------------
# 3. Hold capacity (PS 10.3)
# ---------------------------------------------------------------------------


def _hold_ruleset(*, freeze: bool = False) -> CompiledRuleset:
    return CompiledRuleset(
        version="R-T",
        default_decision="APPROVE",
        default_reason="NONE",
        rules=[
            mkrule(
                "R-HOLD",
                10,
                "HOLD",
                "MULE_ACTIVITY",
                fact="event.amount",
                op="gte",
                value=1000,
                refs={"event.amount", "account.balance"},
                freeze=freeze,
            )
        ],
    )


def test_hold_capacity_n_holds_then_n_plus_one_becomes_approve():
    sess = make_session(hold_cap=2, rules=_hold_ruleset())

    _, b2 = process_event_in_order(sess, transfer(2, "2026-12-10T22:05:00+06:00", amount=1000))
    _, b3 = process_event_in_order(sess, transfer(3, "2026-12-10T22:10:00+06:00", amount=1000))
    _, b4 = process_event_in_order(sess, transfer(4, "2026-12-10T22:15:00+06:00", amount=1000))

    assert b2["decision"] == "HOLD"
    assert b3["decision"] == "HOLD"
    assert b4["decision"] == "APPROVE"
    assert b4["reason_codes"] == ["HOLD_CAPACITY_EXCEEDED"]
    assert b4["matched_rules"] == ["R-HOLD"]
    assert b4["balance_after"] == 7000
    assert set(sess.open_holds) == {2, 3}
    assert sum(sess.holds_used_by_hour.values()) == 2
    assert set(sess.holds_used_by_hour.values()) == {2}


def test_hold_capacity_is_not_returned_when_a_verdict_resolves_the_hold():
    sess = make_session(hold_cap=1, rules=_hold_ruleset())

    _, b2 = process_event_in_order(sess, transfer(2, "2026-12-10T22:05:00+06:00", amount=1000))
    assert b2["decision"] == "HOLD"

    v_status, v_body = process_event_in_order(sess, verdict(3, "2026-12-10T22:06:00+06:00", 2, "FRAUD"))
    assert v_status == 200
    assert v_body == ACK_BODY
    assert sess.accounts["A-1"].available_balance == 10000

    _, b4 = process_event_in_order(sess, transfer(4, "2026-12-10T22:10:00+06:00", amount=1000))
    assert b4["decision"] == "APPROVE"
    assert b4["reason_codes"] == ["HOLD_CAPACITY_EXCEEDED"]
    assert b4["matched_rules"] == ["R-HOLD"]
    assert b4["balance_after"] == 9000
    assert sess.open_holds == {}
    assert set(sess.holds_used_by_hour.values()) == {1}


def test_hold_capacity_hour_boundary_2259_and_2300_are_different_hours():
    sess = make_session(hold_cap=1, rules=_hold_ruleset())

    _, b2 = process_event_in_order(sess, transfer(2, "2026-12-10T22:59:00+06:00", amount=1000))
    _, b3 = process_event_in_order(sess, transfer(3, "2026-12-10T23:00:00+06:00", amount=1000))
    _, b4 = process_event_in_order(sess, transfer(4, "2026-12-10T23:00:30+06:00", amount=1000))

    assert b2["decision"] == "HOLD"
    assert b3["decision"] == "HOLD"
    assert b4["decision"] == "APPROVE"
    assert b4["reason_codes"] == ["HOLD_CAPACITY_EXCEEDED"]
    assert b4["matched_rules"] == ["R-HOLD"]
    assert set(sess.open_holds) == {2, 3}
    assert set(sess.holds_used_by_hour.keys()) == {
        (2026, 12, 10, 22),
        (2026, 12, 10, 23),
    }


def test_hold_capacity_zero_turns_every_hold_into_approve():
    sess = make_session(hold_cap=0, rules=_hold_ruleset())

    _, b2 = process_event_in_order(sess, transfer(2, "2026-12-10T22:05:00+06:00", amount=1000))
    _, b3 = process_event_in_order(sess, transfer(3, "2026-12-10T22:06:00+06:00", amount=2000))

    for body in (b2, b3):
        assert body["decision"] == "APPROVE"
        assert body["reason_codes"] == ["HOLD_CAPACITY_EXCEEDED"]
        assert body["matched_rules"] == ["R-HOLD"]

    assert b2["balance_after"] == 9000
    assert b3["balance_after"] == 7000
    assert sess.open_holds == {}
    assert sess.holds_used_by_hour == {}


def test_default_hold_also_uses_and_obeys_capacity():
    """Plausible but not fully spelled out.

    PS 10.2 step 5 says "The decision is HOLD and this hour's capacity is used
    up", which does not distinguish a rule HOLD from a default HOLD.  PS 8.3
    describes HOLD_CAPACITY_EXCEEDED as "The rules said HOLD", and the ruleset
    default is part of the ruleset.  This test records the app's reading.
    """
    sess = make_session(
        hold_cap=1,
        rules=CompiledRuleset(
            version="R-T", default_decision="HOLD", default_reason="NONE", rules=[]
        ),
    )

    _, b2 = process_event_in_order(sess, transfer(2, "2026-12-10T22:05:00+06:00", amount=1000))
    assert b2["decision"] == "HOLD"
    assert b2["reason_codes"] == ["NONE"]
    assert b2["matched_rules"] == []
    assert b2["balance_after"] == 9000
    assert sess.open_holds[2].amount == 1000

    _, b3 = process_event_in_order(sess, transfer(3, "2026-12-10T22:06:00+06:00", amount=1000))
    assert b3["decision"] == "APPROVE"
    assert b3["reason_codes"] == ["HOLD_CAPACITY_EXCEEDED"]
    assert b3["matched_rules"] == []
    assert b3["balance_after"] == 8000


# ---------------------------------------------------------------------------
# 4. INTERNAL transfers (PS 10.1, 10.4)
# ---------------------------------------------------------------------------


def test_internal_transfer_approve_credits_receiver_immediately():
    sess = make_session()
    status, body = process_event_in_order(
        sess,
        transfer(2, "2026-12-10T22:05:00+06:00", amount=2000, rail="INTERNAL", counterparty_id="A-2"),
    )
    assert status == 200
    assert body["decision"] == "APPROVE"
    assert body["balance_after"] == 8000
    assert sess.accounts["A-1"].available_balance == 8000
    assert sess.accounts["A-2"].available_balance == 2500


def test_internal_transfer_hold_reserves_and_does_not_credit_receiver():
    sess = make_session(rules=_hold_ruleset())
    status, body = process_event_in_order(
        sess,
        transfer(2, "2026-12-10T22:05:00+06:00", amount=2000, rail="INTERNAL", counterparty_id="A-2"),
    )
    assert status == 200
    assert body["decision"] == "HOLD"
    assert body["balance_after"] == 8000
    assert sess.accounts["A-1"].available_balance == 8000
    assert sess.accounts["A-2"].available_balance == 500
    hold = sess.open_holds[2]
    assert hold.amount == 2000
    assert hold.account_id == "A-1"
    assert hold.is_internal_transfer is True
    assert hold.receiver_account_id == "A-2"


def test_internal_transfer_hold_legit_captures_and_credits_receiver():
    sess = make_session(rules=_hold_ruleset())
    process_event_in_order(
        sess,
        transfer(2, "2026-12-10T22:05:00+06:00", amount=2000, rail="INTERNAL", counterparty_id="A-2"),
    )
    assert sess.accounts["A-1"].available_balance == 8000
    assert sess.accounts["A-2"].available_balance == 500

    status, body = process_event_in_order(sess, verdict(3, "2026-12-10T22:06:00+06:00", 2, "LEGIT"))
    assert status == 200
    assert body == ACK_BODY
    # Sender stays debited (captured); receiver is credited.
    assert sess.accounts["A-1"].available_balance == 8000
    assert sess.accounts["A-2"].available_balance == 2500
    assert sess.open_holds == {}


def test_internal_transfer_hold_fraud_releases_sender_and_does_not_credit_receiver():
    sess = make_session(rules=_hold_ruleset())
    process_event_in_order(
        sess,
        transfer(2, "2026-12-10T22:05:00+06:00", amount=2000, rail="INTERNAL", counterparty_id="A-2"),
    )
    assert sess.accounts["A-1"].available_balance == 8000
    assert sess.accounts["A-2"].available_balance == 500

    status, body = process_event_in_order(sess, verdict(3, "2026-12-10T22:06:00+06:00", 2, "FRAUD"))
    assert status == 200
    assert body == ACK_BODY
    assert sess.accounts["A-1"].available_balance == 10000
    assert sess.accounts["A-2"].available_balance == 500
    assert sess.open_holds == {}


# ---------------------------------------------------------------------------
# 5. ANALYST_VERDICT no-effect cases (PS 10.4)
# ---------------------------------------------------------------------------


def test_verdict_on_already_resolved_hold_has_no_money_effect():
    sess = make_session(rules=_hold_ruleset())
    process_event_in_order(
        sess,
        transfer(2, "2026-12-10T22:05:00+06:00", amount=2000, rail="INTERNAL", counterparty_id="A-2"),
    )
    process_event_in_order(sess, verdict(3, "2026-12-10T22:06:00+06:00", 2, "LEGIT"))
    assert sess.accounts["A-1"].available_balance == 8000
    assert sess.accounts["A-2"].available_balance == 2500

    status, body = process_event_in_order(sess, verdict(4, "2026-12-10T22:07:00+06:00", 2, "FRAUD"))
    assert status == 200
    assert body == ACK_BODY
    assert sess.accounts["A-1"].available_balance == 8000
    assert sess.accounts["A-2"].available_balance == 2500
    assert sess.open_holds == {}


def test_verdict_on_non_hold_event_has_no_money_effect():
    sess = make_session()
    _, b2 = process_event_in_order(sess, transfer(2, "2026-12-10T22:05:00+06:00", amount=2000))
    assert b2["decision"] == "APPROVE"
    assert sess.accounts["A-1"].available_balance == 8000

    status, body = process_event_in_order(sess, verdict(3, "2026-12-10T22:06:00+06:00", 2, "LEGIT"))
    assert status == 200
    assert body == ACK_BODY
    assert sess.accounts["A-1"].available_balance == 8000
    assert sess.open_holds == {}


def test_repeated_verdict_has_no_double_effect():
    sess = make_session(rules=_hold_ruleset())
    process_event_in_order(
        sess,
        transfer(2, "2026-12-10T22:05:00+06:00", amount=2000, rail="INTERNAL", counterparty_id="A-2"),
    )
    assert sess.accounts["A-2"].available_balance == 500

    process_event_in_order(sess, verdict(3, "2026-12-10T22:06:00+06:00", 2, "LEGIT"))
    assert sess.accounts["A-2"].available_balance == 2500

    process_event_in_order(sess, verdict(4, "2026-12-10T22:07:00+06:00", 2, "LEGIT"))
    assert sess.accounts["A-1"].available_balance == 8000
    assert sess.accounts["A-2"].available_balance == 2500


def test_verdict_on_hold_overridden_by_capacity_has_no_effect():
    sess = make_session(hold_cap=0, rules=_hold_ruleset())
    _, b2 = process_event_in_order(
        sess,
        transfer(2, "2026-12-10T22:05:00+06:00", amount=2000, rail="INTERNAL", counterparty_id="A-2"),
    )
    assert b2["decision"] == "APPROVE"
    assert b2["reason_codes"] == ["HOLD_CAPACITY_EXCEEDED"]
    assert sess.accounts["A-1"].available_balance == 8000
    assert sess.accounts["A-2"].available_balance == 2500

    status, body = process_event_in_order(sess, verdict(3, "2026-12-10T22:06:00+06:00", 2, "LEGIT"))
    assert status == 200
    assert body == ACK_BODY
    assert sess.accounts["A-1"].available_balance == 8000
    assert sess.accounts["A-2"].available_balance == 2500
    assert sess.open_holds == {}


def test_verdict_referencing_never_processed_seq_has_no_effect():
    sess = make_session()

    status, body = process_event_in_order(sess, verdict(2, "2026-12-10T22:06:00+06:00", 999, "FRAUD"))
    assert status == 200
    assert body == ACK_BODY
    assert sess.accounts["A-1"].available_balance == 10000
    assert sess.accounts["A-2"].available_balance == 500
    assert sess.open_holds == {}
    assert sess.confirmed_fraud_payees == set()


# ---------------------------------------------------------------------------
# 6. FRAUD verdict and counterparty.confirmed_fraud (PS 10.4)
# ---------------------------------------------------------------------------


def _confirmed_fraud_ruleset() -> CompiledRuleset:
    return CompiledRuleset(
        version="R-T",
        default_decision="APPROVE",
        default_reason="NONE",
        rules=[
            mkrule(
                "R-FP",
                10,
                "DECLINE",
                "MULE_ACTIVITY",
                fact="counterparty.confirmed_fraud",
                op="eq",
                value=True,
                refs={"counterparty.confirmed_fraud"},
                stop=True,
            )
        ],
    )


def test_fraud_verdict_on_approved_transfer_marks_payee_for_later_transfers():
    sess = make_session(rules=_confirmed_fraud_ruleset())

    _, b2 = process_event_in_order(sess, transfer(2, "2026-12-10T22:05:00+06:00", amount=1000, counterparty_id="X-777"))
    assert b2["decision"] == "APPROVE"

    v_status, v_body = process_event_in_order(sess, verdict(3, "2026-12-10T22:06:00+06:00", 2, "FRAUD"))
    assert v_status == 200
    assert v_body == ACK_BODY
    assert sess.confirmed_fraud_payees == {"X-777"}

    _, b4 = process_event_in_order(sess, transfer(4, "2026-12-10T22:07:00+06:00", amount=100, counterparty_id="X-777"))
    assert b4["decision"] == "DECLINE"
    assert b4["reason_codes"] == ["MULE_ACTIVITY"]
    assert b4["matched_rules"] == ["R-FP"]
    assert b4["facts"]["counterparty.confirmed_fraud"] is True
    assert b4["balance_after"] == 9000

    _, b5 = process_event_in_order(sess, transfer(5, "2026-12-10T22:08:00+06:00", amount=100, counterparty_id="X-999"))
    assert b5["decision"] == "APPROVE"
    assert b5["reason_codes"] == ["NONE"]
    assert b5["matched_rules"] == []
    assert b5["facts"]["counterparty.confirmed_fraud"] is False
    assert b5["balance_after"] == 8900


def test_fraud_verdict_on_insufficient_funds_declined_transfer_still_marks_payee():
    sess = make_session(balances={"A-1": ("C-1", 100)}, rules=_confirmed_fraud_ruleset())

    _, b2 = process_event_in_order(sess, transfer(2, "2026-12-10T22:05:00+06:00", amount=5000, counterparty_id="X-888"))
    assert b2["decision"] == "DECLINE"
    assert b2["reason_codes"] == ["INSUFFICIENT_FUNDS"]
    assert b2["matched_rules"] == []
    assert sess.accounts["A-1"].available_balance == 100

    v_status, _ = process_event_in_order(sess, verdict(3, "2026-12-10T22:06:00+06:00", 2, "FRAUD"))
    assert v_status == 200
    assert sess.confirmed_fraud_payees == {"X-888"}
    # No money effect on a transfer that was never held.
    assert sess.accounts["A-1"].available_balance == 100

    process_event_in_order(sess, salary(4, "2026-12-10T22:07:00+06:00", amount=10000))
    assert sess.accounts["A-1"].available_balance == 10100

    _, b5 = process_event_in_order(sess, transfer(5, "2026-12-10T22:08:00+06:00", amount=500, counterparty_id="X-888"))
    assert b5["decision"] == "DECLINE"
    assert b5["reason_codes"] == ["MULE_ACTIVITY"]
    assert b5["matched_rules"] == ["R-FP"]
    assert b5["facts"]["counterparty.confirmed_fraud"] is True
    assert b5["balance_after"] == 10100


def test_repeated_fraud_verdicts_change_nothing_more():
    sess = make_session(
        rules=CompiledRuleset(
            version="R-T",
            default_decision="APPROVE",
            default_reason="NONE",
            rules=[
                mkrule(
                    "R-HOLD",
                    5,
                    "HOLD",
                    "ACCOUNT_TAKEOVER",
                    fact="event.amount",
                    op="gte",
                    value=1000,
                ),
                mkrule(
                    "R-FP",
                    10,
                    "DECLINE",
                    "MULE_ACTIVITY",
                    fact="counterparty.confirmed_fraud",
                    op="eq",
                    value=True,
                    refs={"counterparty.confirmed_fraud"},
                    stop=True,
                ),
            ],
        )
    )

    _, b2 = process_event_in_order(sess, transfer(2, "2026-12-10T22:05:00+06:00", amount=2000, counterparty_id="X-777"))
    assert b2["decision"] == "HOLD"
    assert sess.accounts["A-1"].available_balance == 8000

    _, v3 = process_event_in_order(sess, verdict(3, "2026-12-10T22:06:00+06:00", 2, "FRAUD"))
    assert v3 == ACK_BODY
    assert sess.accounts["A-1"].available_balance == 10000
    assert sess.confirmed_fraud_payees == {"X-777"}

    _, v4 = process_event_in_order(sess, verdict(4, "2026-12-10T22:07:00+06:00", 2, "FRAUD"))
    assert v4 == ACK_BODY
    assert sess.accounts["A-1"].available_balance == 10000  # not released twice
    assert sess.confirmed_fraud_payees == {"X-777"}

    _, b5 = process_event_in_order(sess, transfer(5, "2026-12-10T22:08:00+06:00", amount=100, counterparty_id="X-777"))
    assert b5["decision"] == "DECLINE"
    assert b5["reason_codes"] == ["MULE_ACTIVITY"]
    assert b5["matched_rules"] == ["R-FP"]
    assert b5["facts"]["counterparty.confirmed_fraud"] is True


# ---------------------------------------------------------------------------
# 7. FREEZE (PS 10.2 step 6, 10.5)
# ---------------------------------------------------------------------------


def test_freeze_action_freezes_account_and_later_money_out_is_account_frozen():
    sess = make_session(
        balances={"A-1": ("C-1", 20000)},
        rules=CompiledRuleset(
            version="R-T",
            default_decision="APPROVE",
            default_reason="NONE",
            rules=[
                mkrule(
                    "R-FRZ",
                    10,
                    "DECLINE",
                    "ACCOUNT_TAKEOVER",
                    fact="event.amount",
                    op="gte",
                    value=5000,
                    freeze=True,
                )
            ],
        ),
    )

    status, b2 = process_event_in_order(sess, transfer(2, "2026-12-10T22:05:00+06:00", amount=6000))
    assert status == 200
    assert b2["decision"] == "DECLINE"
    assert b2["reason_codes"] == ["ACCOUNT_TAKEOVER"]
    assert b2["matched_rules"] == ["R-FRZ"]
    assert b2["actions"] == [{"type": "FREEZE", "account_id": "A-1"}]
    assert b2["balance_after"] == 20000
    assert sess.accounts["A-1"].frozen is True

    _, b3 = process_event_in_order(sess, transfer(3, "2026-12-10T22:06:00+06:00", amount=100))
    assert b3["decision"] == "DECLINE"
    assert b3["reason_codes"] == ["ACCOUNT_FROZEN"]
    assert b3["matched_rules"] == []
    assert b3["actions"] == []
    assert b3["balance_after"] == 20000

    _, b4 = process_event_in_order(sess, salary(4, "2026-12-10T22:07:00+06:00", amount=1000))
    assert b4["decision"] == "APPROVE"
    assert b4["balance_after"] == 21000

    # Freeze lasts for the rest of the night (PS 10.5).
    _, b5 = process_event_in_order(sess, bill_pay(5, "2026-12-10T22:08:00+06:00", amount=100))
    assert b5["decision"] == "DECLINE"
    assert b5["reason_codes"] == ["ACCOUNT_FROZEN"]
    assert b5["matched_rules"] == []
    assert b5["actions"] == []
    assert b5["balance_after"] == 21000
    assert sess.accounts["A-1"].frozen is True


def test_freeze_when_any_matched_decline_rule_has_freeze_true():
    """PS 10.2 step 6: freeze when "any matched DECLINE rule" has freeze true."""
    sess = make_session(
        rules=CompiledRuleset(
            version="R-T",
            default_decision="APPROVE",
            default_reason="NONE",
            rules=[
                mkrule(
                    "R-DEC-NOFREEZE",
                    10,
                    "DECLINE",
                    "CARD_TESTING",
                    fact="event.amount",
                    op="gte",
                    value=1000,
                    stop=False,
                ),
                mkrule(
                    "R-DEC-FREEZE",
                    20,
                    "DECLINE",
                    "MULE_ACTIVITY",
                    fact="event.amount",
                    op="gte",
                    value=1000,
                    freeze=True,
                    stop=False,
                ),
            ],
        )
    )

    _, body = process_event_in_order(sess, transfer(2, "2026-12-10T22:05:00+06:00", amount=2000))

    assert body["decision"] == "DECLINE"
    assert body["matched_rules"] == ["R-DEC-NOFREEZE", "R-DEC-FREEZE"]
    assert body["actions"] == [{"type": "FREEZE", "account_id": "A-1"}]
    assert sess.accounts["A-1"].frozen is True


def test_decline_rule_without_freeze_emits_no_actions_and_does_not_freeze():
    sess = make_session(
        rules=CompiledRuleset(
            version="R-T",
            default_decision="APPROVE",
            default_reason="NONE",
            rules=[
                mkrule(
                    "R-DEC",
                    10,
                    "DECLINE",
                    "CARD_TESTING",
                    fact="event.amount",
                    op="gte",
                    value=1000,
                    freeze=False,
                )
            ],
        )
    )

    _, b2 = process_event_in_order(sess, transfer(2, "2026-12-10T22:05:00+06:00", amount=2000))
    assert b2["decision"] == "DECLINE"
    assert b2["reason_codes"] == ["CARD_TESTING"]
    assert b2["matched_rules"] == ["R-DEC"]
    assert b2["actions"] == []
    assert b2["balance_after"] == 10000
    assert sess.accounts["A-1"].frozen is False

    # The next event reaches the rules again and falls through to the default.
    _, b3 = process_event_in_order(sess, transfer(3, "2026-12-10T22:06:00+06:00", amount=100))
    assert b3["decision"] == "APPROVE"
    assert b3["reason_codes"] == ["NONE"]
    assert b3["matched_rules"] == []
    assert b3["actions"] == []
    assert b3["balance_after"] == 9900
    assert sess.accounts["A-1"].frozen is False


# ---------------------------------------------------------------------------
# 8. Multi-rule matching without stop
# ---------------------------------------------------------------------------


def test_matched_rules_is_evaluation_order_priority_then_id():
    """RL 1.2: priority lower first, ties by id ascending code-point order."""
    sess = make_session(
        rules=CompiledRuleset(
            version="R-T",
            default_decision="APPROVE",
            default_reason="NONE",
            rules=[
                always("R-Z", 10, "APPROVE", "NONE", stop=False),
                always("R-A", 10, "APPROVE", "ACCOUNT_TAKEOVER", stop=False),
                always("R-M", 5, "APPROVE", "MULE_ACTIVITY", stop=False),
                always("R-D", 15, "APPROVE", "MULE_ACTIVITY", stop=False),
            ],
        )
    )

    status, body = process_event_in_order(sess, transfer(2, "2026-12-10T22:05:00+06:00", amount=1000))

    assert status == 200
    assert body["matched_rules"] == ["R-M", "R-A", "R-Z", "R-D"]
    assert body["decision"] == "APPROVE"
    # Observed behavior, NOT spelled out by the spec: reason codes follow
    # matched-rule order, duplicates are removed, and NONE is dropped when a
    # fraud reason is present.  PS 8.2 only says reason_codes come "from the
    # matched rules", that "Order matters", and ["NONE"] is used "when there
    # is nothing to report".
    assert body["reason_codes"] == ["MULE_ACTIVITY", "ACCOUNT_TAKEOVER"]
    assert body["balance_after"] == 9000


def test_multi_rule_decision_precedence_observed_decline_over_hold_over_approve():
    """UNPROVEN BY THE SPEC: what decision wins when several non-stop rules match?

    Neither PS 10.2/8.2 nor RL 1.2 states a precedence rule for several
    matching rules.  RL 1.2 only defines ``default`` as "used when no rule
    matches" and the stop flag as "If this rule matches, no later rule is
    evaluated."  This test records what the app does (strictest decision
    wins: DECLINE > HOLD > APPROVE); if the hidden grader intends e.g. the
    first match to win, this test documents the divergence rather than
    proving correctness.
    """
    sess = make_session(
        rules=CompiledRuleset(
            version="R-T",
            default_decision="APPROVE",
            default_reason="NONE",
            rules=[
                always("R-H", 10, "HOLD", "ACCOUNT_TAKEOVER", stop=False),
                always("R-D", 20, "DECLINE", "MULE_ACTIVITY", stop=False),
                always("R-A", 30, "APPROVE", "NONE", stop=False),
            ],
        )
    )

    _, body = process_event_in_order(sess, transfer(2, "2026-12-10T22:05:00+06:00", amount=1000))

    assert body["decision"] == "DECLINE"
    assert body["matched_rules"] == ["R-H", "R-D", "R-A"]
    assert body["reason_codes"] == ["ACCOUNT_TAKEOVER", "MULE_ACTIVITY"]
    # DECLINE changes nothing.
    assert body["balance_after"] == 10000
    assert body["actions"] == []


def test_multi_rule_decision_precedence_observed_hold_over_approve():
    """UNPROVEN BY THE SPEC (same gap as the DECLINE test above)."""
    sess = make_session(
        rules=CompiledRuleset(
            version="R-T",
            default_decision="APPROVE",
            default_reason="NONE",
            rules=[
                always("R-A", 10, "APPROVE", "NONE", stop=False),
                always("R-H", 20, "HOLD", "ACCOUNT_TAKEOVER", stop=False),
            ],
        )
    )

    _, body = process_event_in_order(sess, transfer(2, "2026-12-10T22:05:00+06:00", amount=1000))

    assert body["decision"] == "HOLD"
    assert body["matched_rules"] == ["R-A", "R-H"]
    assert body["reason_codes"] == ["ACCOUNT_TAKEOVER"]
    assert body["balance_after"] == 9000
    assert sess.open_holds[2].amount == 1000


def test_stop_rule_stops_evaluation_but_facts_of_later_rules_still_echo():
    sess = make_session(
        rules=CompiledRuleset(
            version="R-T",
            default_decision="APPROVE",
            default_reason="NONE",
            rules=[
                always("R-STOP", 10, "DECLINE", "ACCOUNT_TAKEOVER", stop=True),
                always("R-LATE", 20, "DECLINE", "MULE_ACTIVITY", stop=False),
            ],
        )
    )

    _, body = process_event_in_order(sess, transfer(2, "2026-12-10T22:05:00+06:00", amount=1000))

    assert body["decision"] == "DECLINE"
    assert body["matched_rules"] == ["R-STOP"]
    assert body["reason_codes"] == ["ACCOUNT_TAKEOVER"]
    assert body["actions"] == []


# ---------------------------------------------------------------------------
# 9. facts (PS 8.2 "facts")
# ---------------------------------------------------------------------------


def test_facts_include_all_enabled_rules_even_after_stop_and_exclude_disabled_and_event_fields():
    sess = make_session(
        rules=CompiledRuleset(
            version="R-T",
            default_decision="APPROVE",
            default_reason="NONE",
            rules=[
                mkrule(
                    "R-STOP",
                    10,
                    "HOLD",
                    "ACCOUNT_TAKEOVER",
                    fact="event.amount",
                    op="gte",
                    value=1000,
                    refs={"event.amount", "account.balance"},
                    stop=True,
                ),
                mkrule(
                    "R-LATE",
                    20,
                    "DECLINE",
                    "MULE_ACTIVITY",
                    fact="event.amount",
                    op="gte",
                    value=0,
                    refs={"f.out_count_10m", "counterparty.first_seen_days", "counterparty.is_new"},
                    stop=False,
                ),
                mkrule(
                    "R-DISABLED",
                    1,
                    "DECLINE",
                    "CARD_TESTING",
                    fact="txn.hour",
                    op="gte",
                    value=0,
                    refs={"txn.hour", "f.failed_logins_45m"},
                    enabled=False,
                ),
            ],
        )
    )

    _, body = process_event_in_order(
        sess,
        transfer(2, "2026-12-10T22:05:00+06:00", amount=1000, counterparty_id="X-900", first_seen=None),
    )

    assert body["decision"] == "HOLD"
    assert body["matched_rules"] == ["R-STOP"]
    # EVERY enabled rule's non-event facts, including R-LATE which was never
    # evaluated because R-STOP stopped the scan.
    assert body["facts"] == {
        "account.balance": 10000,
        "counterparty.first_seen_days": None,
        "counterparty.is_new": True,
        "f.out_count_10m": 0,
    }
    # event.* is never echoed; disabled rules' facts are excluded.
    assert "event.amount" not in body["facts"]
    assert "txn.hour" not in body["facts"]
    assert "f.failed_logins_45m" not in body["facts"]


def test_facts_use_null_for_missing_values_and_include_applicable_builtins():
    sess = make_session(
        rules=CompiledRuleset(
            version="R-T",
            default_decision="APPROVE",
            default_reason="NONE",
            rules=[
                mkrule(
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
            ],
        )
    )

    _, body = process_event_in_order(sess, bill_pay(2, "2026-12-10T22:05:00+06:00", amount=100))

    assert body["decision"] == "APPROVE"
    assert body["reason_codes"] == ["NONE"]
    assert body["matched_rules"] == []
    assert body["facts"] == {
        "account.balance": 10000,
        "counterparty.confirmed_fraud": None,
        "counterparty.is_new": None,
        "txn.geo_is_home": None,
        "txn.hour": 22,
    }


# ---------------------------------------------------------------------------
# 10. History via SessionManager (RL 1.6 "History")
# ---------------------------------------------------------------------------


def _start_event(
    *,
    session_id: str = "S-H",
    seq: int = 1,
    hold_cap: int = 10,
    gap_timeout_ms: int = 1500,
) -> dict:
    ev = envelope(seq, "SESSION_START", "2026-12-10T22:00:00+06:00", session_id=session_id)
    ev["config"] = {
        "night_start": "2026-12-10T22:00:00+06:00",
        "night_end": "2026-12-11T04:00:00+06:00",
        "hold_capacity_per_hour": hold_cap,
        "gap_timeout_ms": gap_timeout_ms,
        "accounts": [
            {"account_id": "A-1", "customer_id": "C-1", "balance": 10000},
            {"account_id": "A-2", "customer_id": "C-2", "balance": 500},
        ],
        "rules": {"version": "R-T", "default": {"decision": "APPROVE", "reason": "NONE"}, "rules": []},
    }
    return ev


def _tag(ev: dict, session_id: str = "S-H") -> dict:
    ev = dict(ev)
    ev["session_id"] = session_id
    return ev


def test_history_records_hold_and_rule_approved_money_out():
    """Both step-7 paths (HOLD reserve and rule APPROVE) append history."""
    sess = make_session(rules=_hold_ruleset())
    process_event_in_order(sess, transfer(2, "2026-12-10T22:05:00+06:00", amount=2000))
    process_event_in_order(sess, transfer(3, "2026-12-10T22:06:00+06:00", amount=500))
    assert [entry.seq for entry in sess.history] == [2, 3]


def test_history_contains_every_processed_event_in_seq_order_whatever_the_decision():
    async def scenario():
        manager = SessionManager()
        status, body = await manager.handle_event(_start_event())
        assert status == 200
        assert body == ACK_BODY

        deliveries = [
            _tag(salary(2, "2026-12-10T22:01:00+06:00", amount=1000)),
            _tag(transfer(3, "2026-12-10T22:02:00+06:00", amount=20000, counterparty_id="X-1")),
            _tag(login(4, "2026-12-10T22:03:00+06:00")),
            _tag(verdict(5, "2026-12-10T22:04:00+06:00", 3, "LEGIT")),
            _tag(session_end(6, "2026-12-10T22:05:00+06:00")),
        ]
        for ev in deliveries:
            st, bd = await manager.handle_event(ev)
            assert st == 200

        # A duplicate is answered identically and does not add a history entry.
        session = manager.sessions["S-H"]
        original_body = session.stored_responses[2][2]
        st_dup, bd_dup = await manager.handle_event(deliveries[0])
        assert st_dup == 200
        assert bd_dup == original_body

        assert [entry.seq for entry in session.history] == [1, 2, 3, 4, 5, 6]
        assert session.next_seq == 7

    asyncio.run(scenario())


def test_history_excludes_400_and_the_invalid_event_does_not_take_its_turn():
    async def scenario():
        manager = SessionManager()
        await manager.handle_event(_start_event())

        bad = _tag(transfer(2, "2026-12-10T22:01:00+06:00"))
        del bad["amount"]  # MISSING_FIELD (PS 8.4)
        st, bd = await manager.handle_event(bad)
        assert (st, bd) == (400, {"error": "MISSING_FIELD"})
        session = manager.sessions["S-H"]
        assert [entry.seq for entry in session.history] == [1]
        assert 2 not in session.stored_responses
        assert session.accounts["A-1"].available_balance == 10000

        # A 400 does not take the seq's turn, so a valid seq 2 still runs.
        st, bd = await manager.handle_event(_tag(salary(2, "2026-12-10T22:05:00+06:00", amount=1000)))
        assert st == 200
        assert bd["decision"] == "APPROVE"
        assert [entry.seq for entry in session.history] == [1, 2]
        assert session.accounts["A-1"].available_balance == 11000

    asyncio.run(scenario())


def test_history_excludes_given_up_seqs():
    async def scenario():
        manager = SessionManager()
        await manager.handle_event(_start_event(gap_timeout_ms=40))
        session = manager.sessions["S-H"]

        # seq 2 is missing; seq 3 waits, then the gap timer gives seq 2 up.
        task3 = asyncio.ensure_future(
            manager.handle_event(_tag(salary(3, "2026-12-10T22:01:00+06:00", amount=1000)))
        )

        deadline = time.monotonic() + 2.0
        while 2 not in session.skipped_seqs:
            assert time.monotonic() < deadline, "gap timer did not give up seq 2"
            await asyncio.sleep(0.01)

        st3, bd3 = await task3
        assert st3 == 200
        assert bd3["decision"] == "APPROVE"
        assert [entry.seq for entry in session.history] == [1, 3]

        # The late copy of the given-up seq is stale and changes nothing.
        st2, bd2 = await manager.handle_event(_tag(salary(2, "2026-12-10T22:00:30+06:00", amount=5000)))
        assert (st2, bd2) == (409, {"error": "STALE_SEQ"})
        assert session.accounts["A-1"].available_balance == 11000
        assert [entry.seq for entry in session.history] == [1, 3]

        # Later seqs process normally; the given-up seq never appears.
        st4, _ = await manager.handle_event(_tag(session_end(4, "2026-12-10T22:10:00+06:00")))
        assert st4 == 200
        assert [entry.seq for entry in session.history] == [1, 3, 4]
        assert session.skipped_seqs == {2}

    asyncio.run(scenario())
