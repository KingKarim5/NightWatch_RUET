from datetime import datetime

from app.features import compute_fact, compute_facts_map, eval_condition
from app.models import (
    AccountState,
    ConditionLeaf,
    ConditionNot,
    HistoryEntry,
    SessionState,
)
from app.validation import parse_iso_ts


def _hist(ev: dict) -> HistoryEntry:
    dt = parse_iso_ts(ev["ts"])
    return HistoryEntry(seq=ev["seq"], event=ev, ts_dt=dt, ts_sec=int(dt.timestamp()))


def test_inclusive_windows_empty_defaults_and_distinct_types():
    sess = SessionState(
        session_id="S-1",
        night_start="2026-12-10T22:00:00+06:00",
        night_end="2026-12-11T04:00:00+06:00",
        hold_capacity_per_hour=5,
        gap_timeout_ms=1500,
    )
    sess.accounts["A-1"] = AccountState(
        account_id="A-1", customer_id="C-1", available_balance=50000
    )
    sess.history.append(
        _hist(
            {
                "seq": 2,
                "type": "MFS_CASHOUT",
                "ts": "2026-12-10T22:10:00+06:00",
                "account_id": "A-1",
                "customer": {"id": "C-1"},
                "agent_id": "AG-1",
                "amount": 1000,
            }
        )
    )
    cur = {
        "seq": 3,
        "type": "MFS_CASHOUT",
        "ts": "2026-12-10T23:40:00+06:00",
        "account_id": "A-1",
        "customer": {"id": "C-1", "home_geo": "Dhaka", "avg_monthly_out": 0},
        "agent_id": "AG-2",
        "geo": "Dhaka",
        "amount": 2000,
    }
    assert compute_fact("f.agents_90m", cur, sess) == 2
    assert compute_fact("f.cash_max_45m", cur, sess) is None
    assert compute_fact("f.cashouts_10m", cur, sess) == 0
    assert compute_fact("txn.amount_pct_of_monthly_avg", cur, sess) == 200000
    assert compute_fact("txn.geo_is_home", cur, sess) is True
    assert compute_fact("txn.hour", cur, sess) == 23
    assert compute_fact("account.balance", cur, sess) == 50000


def test_dhaka_calendar_days_and_beneficiary_mins():
    sess = SessionState(
        session_id="S-1",
        night_start="",
        night_end="",
        hold_capacity_per_hour=1,
        gap_timeout_ms=1500,
    )
    sess.history.append(
        _hist(
            {
                "seq": 2,
                "type": "BENEFICIARY_ADD",
                "ts": "2026-12-11T01:00:00+06:00",
                "customer": {"id": "C-1"},
                "beneficiary": {"account_id": "X-9", "bank": "B", "name": "N"},
            }
        )
    )
    cur = {
        "seq": 3,
        "type": "TRANSFER",
        "ts": "2026-12-11T01:15:59+06:00",
        "account_id": "A-1",
        "customer": {"id": "C-1", "avg_monthly_out": 1000, "home_geo": "Dhaka"},
        "counterparty": {"account_id": "X-9", "bank": "B", "name": "N", "first_seen": "2026-12-10"},
        "amount": 500,
    }
    # 01:15:59 BST is 2026-12-11 in Dhaka (though 19:15 on 12-10 in UTC!) -> 1 day
    assert compute_fact("counterparty.first_seen_days", cur, sess) == 1
    assert compute_fact("counterparty.mins_since_beneficiary_add", cur, sess) == 15


def test_last_memo_no_fallback_when_latest_lacks_memo():
    sess = SessionState(
        session_id="S-1", night_start="", night_end="", hold_capacity_per_hour=1, gap_timeout_ms=1500
    )
    sess.history.append(
        _hist({"seq": 2, "type": "TRANSFER", "ts": "2026-12-10T22:00:00+06:00", "account_id": "A-1", "memo": "old"})
    )
    sess.history.append(
        _hist({"seq": 3, "type": "TRANSFER", "ts": "2026-12-10T22:05:00+06:00", "account_id": "A-1", "memo": None})
    )
    cur = {"seq": 4, "type": "TRANSFER", "ts": "2026-12-10T22:10:00+06:00", "account_id": "A-1"}
    assert compute_fact("f.last_memo", cur, sess) is None


def test_missing_fact_neq_is_false_and_not_inverts_and_contains_any_nfc():
    sess = SessionState(
        session_id="S-1", night_start="", night_end="", hold_capacity_per_hour=1, gap_timeout_ms=1500
    )
    # NFD vs NFC normalization
    cur = {
        "seq": 2,
        "type": "TRANSFER",
        "ts": "2026-12-10T22:10:00+06:00",
        "account_id": "A-1",
        "memo": "Cafe\u0301 Urgent",
    }
    leaf = ConditionLeaf(fact="event.merchant.category", op="neq", value="GROCERY")
    assert eval_condition(leaf, cur, sess, {}) is False
    assert eval_condition(ConditionNot(child=leaf), cur, sess, {}) is True
    assert eval_condition(ConditionLeaf(fact="event.memo", op="contains_any", value=["caf\u00e9"]), cur, sess, {}) is True
    assert eval_condition(ConditionLeaf(fact="event.memo", op="contains_any", value=[""]), cur, sess, {}) is True
    assert eval_condition(ConditionLeaf(fact="event.memo", op="contains_any", value=[]), cur, sess, {}) is False
    # facts map excludes event.* and __unknown__
    fmap = compute_facts_map(["event.amount", "__unknown__", "f.last_memo"], cur, sess)
    assert fmap == {"f.last_memo": None}
