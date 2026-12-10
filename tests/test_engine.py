from app.engine import process_event_in_order
from app.models import AccountState, CompiledRule, CompiledRuleset, ConditionLeaf, SessionState


def _base_session(hold_cap=1):
    sess = SessionState(
        session_id="S-1",
        night_start="2026-12-10T22:00:00+06:00",
        night_end="2026-12-11T04:00:00+06:00",
        hold_capacity_per_hour=hold_cap,
        gap_timeout_ms=1500,
    )
    sess.accounts["A-1"] = AccountState(account_id="A-1", customer_id="C-1", available_balance=10000)
    sess.accounts["A-2"] = AccountState(account_id="A-2", customer_id="C-2", available_balance=500)
    return sess


def test_internal_transfer_approve_and_confirmed_fraud_on_approved_transfer():
    sess = _base_session()
    sess.rules = CompiledRuleset(version="R-1", default_decision="APPROVE", default_reason="NONE", rules=[])
    status, body = process_event_in_order(
        sess,
        {
            "session_id": "S-1",
            "seq": 2,
            "type": "TRANSFER",
            "ts": "2026-12-10T22:10:00+06:00",
            "received_at": "2026-12-10T22:10:00+06:00",
            "account_id": "A-1",
            "amount": 2000,
            "rail": "INTERNAL",
            "device_id": "D-1",
            "geo": "Dhaka",
            "customer": {"id": "C-1", "avg_monthly_out": 1000, "home_geo": "Dhaka"},
            "counterparty": {"account_id": "A-2", "bank": "Byte", "name": "C2", "first_seen": None},
        },
    )
    assert status == 200
    assert body["decision"] == "APPROVE"
    assert body["balance_after"] == 8000
    assert sess.accounts["A-1"].available_balance == 8000
    assert sess.accounts["A-2"].available_balance == 2500

    # FRAUD verdict on approved TRANSFER has no money effect, but sets confirmed_fraud_payees
    v_status, v_body = process_event_in_order(
        sess,
        {
            "session_id": "S-1",
            "seq": 3,
            "type": "ANALYST_VERDICT",
            "ts": "2026-12-10T22:15:00+06:00",
            "received_at": "2026-12-10T22:15:00+06:00",
            "ref_seq": 2,
            "verdict": "FRAUD",
        },
    )
    assert v_status == 200
    assert v_body == {"decision": "ACK", "reason_codes": ["NONE"], "matched_rules": [], "actions": []}
    assert sess.accounts["A-1"].available_balance == 8000
    assert "A-2" in sess.confirmed_fraud_payees


def test_hold_capacity_override_internal_hold_verdict_and_freeze_allows_money_in():
    sess = _base_session(hold_cap=1)
    hold_rule = CompiledRule(
        id="R-HOLD",
        priority=10,
        enabled=True,
        when=ConditionLeaf(fact="event.amount", op="gte", value=1000),
        decision="HOLD",
        reason="MULE_ACTIVITY",
        freeze=False,
        stop=True,
        referenced_facts=frozenset({"event.amount"}),
    )
    freeze_rule = CompiledRule(
        id="R-FRZ",
        priority=5,
        enabled=True,
        when=ConditionLeaf(fact="event.amount", op="gte", value=5000),
        decision="DECLINE",
        reason="ACCOUNT_TAKEOVER",
        freeze=True,
        stop=True,
        referenced_facts=frozenset({"event.amount"}),
    )
    sess.rules = CompiledRuleset(
        version="R-1", default_decision="APPROVE", default_reason="NONE", rules=[hold_rule, freeze_rule]
    )

    # First HOLD consumes capacity (A-2 NOT credited yet!)
    _, b2 = process_event_in_order(
        sess,
        {
            "session_id": "S-1",
            "seq": 2,
            "type": "TRANSFER",
            "ts": "2026-12-10T22:10:00+06:00",
            "received_at": "2026-12-10T22:10:00+06:00",
            "account_id": "A-1",
            "amount": 2000,
            "rail": "INTERNAL",
            "device_id": "D-1",
            "geo": "Dhaka",
            "customer": {"id": "C-1", "avg_monthly_out": 1000, "home_geo": "Dhaka"},
            "counterparty": {"account_id": "A-2", "bank": "Byte", "name": "C2", "first_seen": None},
        },
    )
    assert b2["decision"] == "HOLD"
    assert b2["balance_after"] == 8000
    assert sess.accounts["A-2"].available_balance == 500

    # LEGIT verdict on seq 2 credits A-2, capacity does NOT come back
    process_event_in_order(
        sess,
        {
            "session_id": "S-1",
            "seq": 3,
            "type": "ANALYST_VERDICT",
            "ts": "2026-12-10T22:12:00+06:00",
            "received_at": "2026-12-10T22:12:00+06:00",
            "ref_seq": 2,
            "verdict": "LEGIT",
        },
    )
    assert sess.accounts["A-2"].available_balance == 2500

    # Second HOLD in same Dhaka hour -> HOLD_CAPACITY_EXCEEDED, matched_rules preserved!
    _, b4 = process_event_in_order(
        sess,
        {
            "session_id": "S-1",
            "seq": 4,
            "type": "BILL_PAY",
            "ts": "2026-12-10T22:20:00+06:00",
            "received_at": "2026-12-10T22:20:00+06:00",
            "account_id": "A-1",
            "amount": 1000,
            "biller_category": "ELECTRICITY",
            "customer": {"id": "C-1", "avg_monthly_out": 1000, "home_geo": "Dhaka"},
        },
    )
    assert b4["decision"] == "APPROVE"
    assert b4["reason_codes"] == ["HOLD_CAPACITY_EXCEEDED"]
    assert b4["matched_rules"] == ["R-HOLD"]
    assert b4["balance_after"] == 7000

    # Freeze rule fires -> FREEZE action, then later money-out gets ACCOUNT_FROZEN, money-in still credits!
    _, b5 = process_event_in_order(
        sess,
        {
            "session_id": "S-1",
            "seq": 5,
            "type": "BILL_PAY",
            "ts": "2026-12-10T22:25:00+06:00",
            "received_at": "2026-12-10T22:25:00+06:00",
            "account_id": "A-1",
            "amount": 5000,
            "biller_category": "GAS",
            "customer": {"id": "C-1", "avg_monthly_out": 1000, "home_geo": "Dhaka"},
        },
    )
    assert b5["decision"] == "DECLINE"
    assert b5["actions"] == [{"type": "FREEZE", "account_id": "A-1"}]
    assert b5["balance_after"] == 7000

    _, b6 = process_event_in_order(
        sess,
        {
            "session_id": "S-1",
            "seq": 6,
            "type": "BILL_PAY",
            "ts": "2026-12-10T22:30:00+06:00",
            "received_at": "2026-12-10T22:30:00+06:00",
            "account_id": "A-1",
            "amount": 100,
            "biller_category": "GAS",
            "customer": {"id": "C-1", "avg_monthly_out": 1000, "home_geo": "Dhaka"},
        },
    )
    assert b6["decision"] == "DECLINE"
    assert b6["reason_codes"] == ["ACCOUNT_FROZEN"]
    assert b6["matched_rules"] == []
    assert b6["actions"] == []

    _, b7 = process_event_in_order(
        sess,
        {
            "session_id": "S-1",
            "seq": 7,
            "type": "SALARY_CREDIT",
            "ts": "2026-12-10T22:35:00+06:00",
            "received_at": "2026-12-10T22:35:00+06:00",
            "account_id": "A-1",
            "amount": 3000,
            "source": "ACME",
            "customer": {"id": "C-1", "avg_monthly_out": 1000, "home_geo": "Dhaka"},
        },
    )
    assert b7["decision"] == "APPROVE"
    assert b7["balance_after"] == 10000
