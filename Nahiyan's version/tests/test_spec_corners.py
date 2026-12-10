"""Corner cases taken clause by clause from the two PDFs.

Each test names the clause it checks: PS = Problem Statement, RL = Rule Language.
"""
import asyncio
import json
import os

import httpx
import pytest

os.environ["NW_LLM"] = "0"
from nightwatch.facts import MISSING, FactContext, eval_cond, eval_leaf, ts_seconds  # noqa: E402
from nightwatch.keywords import FEATURES  # noqa: E402
from nightwatch.server import app  # noqa: E402

from test_engine import CUST, CUST2, Night, ts  # noqa: E402


# --------------------------------------------------------------------------- helpers

def E(typ, minute, second=0, **kw):
    e = {"type": typ, "ts": ts(minute, second), **kw}
    e["_t"] = ts_seconds(e["ts"])
    return e


def TR(minute, amount=1000, acct="A-1", payee="X-1", cust=CUST, second=0, first_seen=None, memo=MISSING, **kw):
    e = E("TRANSFER", minute, second, customer=cust, account_id=acct, amount=amount, rail="NPSB",
          device_id=kw.pop("device_id", "D-1"), geo=kw.pop("geo", "Dhaka"),
          counterparty={"account_id": payee, "bank": "B", "name": "N", "first_seen": first_seen}, **kw)
    if memo is not MISSING:
        e["memo"] = memo
    return e


def CARD(minute, amount=50, card="K-1", second=0):
    return E("CARD_TXN", minute, second, customer=CUST, account_id="A-1", amount=amount, card_id=card,
             merchant={"id": "M", "category": "GROCERY", "country": "BD"}, entry_mode="ONLINE")


def CASH(minute, amount=1000, agent="AG-1", second=0, memo=MISSING):
    e = E("MFS_CASHOUT", minute, second, customer=CUST, account_id="A-1", amount=amount, agent_id=agent, geo="Dhaka")
    if memo is not MISSING:
        e["memo"] = memo
    return e


def LOGIN(minute, ok, device="D-1", cust=CUST, second=0):
    return E("LOGIN", minute, second, customer=cust, device_id=device, geo="Dhaka", success=ok)


def feat(name, cur, hist, balance=100000, payees=()):
    return FactContext(cur, hist, balance, set(payees)).get(name)


# --------------------------------------------------------------------------- RL 1.3 / 1.4 operators

def test_missing_fact_makes_every_operator_false_except_is_missing():
    for op, v in [("eq", 1), ("neq", 1), ("gt", 0), ("gte", 0), ("lt", 9), ("lte", 9),
                  ("in", [1]), ("not_in", [1]), ("contains_any", ["a"])]:
        assert eval_leaf(MISSING, op, v) is False, op
        assert eval_leaf(None, op, v) is False, op
    assert eval_leaf(MISSING, "is_missing", None) is True
    assert eval_leaf(None, "is_missing", "ignored") is True
    assert eval_leaf("", "is_missing", None) is False          # "" is present


def test_types_are_strict():
    assert eval_leaf(True, "eq", 1) is False                     # booleans are not numbers
    assert eval_leaf(1, "eq", True) is False
    assert eval_leaf(True, "gte", 0) is False
    assert eval_leaf("7000", "eq", 7000) is False
    assert eval_leaf(7000, "neq", "7000") is False               # neq needs the same type too
    assert eval_leaf(7000, "in", ["7000", 7000.5]) is False
    assert eval_leaf(7000, "not_in", ["7000"]) is True           # other-type element never equals
    assert eval_leaf("Dhaka", "eq", "dhaka") is False            # case-sensitive
    assert eval_leaf("Dhaka ", "eq", "Dhaka") is False           # no trimming
    assert eval_leaf(5, "gt", "4") is False
    assert eval_leaf(2 ** 40, "gt", 2 ** 33) is True             # may exceed 32 bits


def test_lists_and_contains_any():
    assert eval_leaf("A", "in", []) is False
    assert eval_leaf("A", "not_in", []) is True
    assert eval_leaf("abc", "contains_any", []) is False
    assert eval_leaf("abc", "contains_any", [""]) is True        # empty element matches any present string
    assert eval_leaf("", "contains_any", [""]) is True
    assert eval_leaf(5, "contains_any", ["5"]) is False          # not a string
    assert eval_leaf("Invest BONUS now", "contains_any", ["bonus"]) is True
    assert eval_leaf("CAFÉ", "contains_any", ["café"]) is True   # NFC on both sides
    assert eval_leaf("বিকাশ এ", "contains_any", ["বিকাশ"]) is True


def test_empty_groups_and_not():
    ctx = FactContext(TR(1), [], 1000, set())
    assert eval_cond({"all": []}, ctx) is True
    assert eval_cond({"any": []}, ctx) is False
    miss = {"fact": "f.tr_max_60m", "op": "neq", "value": 5}
    assert eval_cond(miss, ctx) is False
    assert eval_cond({"not": miss}, ctx) is True                 # 'a surrounding not ... is intended'
    assert eval_cond({"fact": "risk.score", "op": "is_missing", "value": None}, ctx) is True


# --------------------------------------------------------------------------- RL 1.5 facts

def test_event_fields_and_undefined_paths():
    cur = TR(1, memo="")
    ctx = FactContext(cur, [], 1000, set())
    assert ctx.get("event.memo") == ""                           # present
    assert ctx.get("event.counterparty.first_seen") is MISSING   # null -> missing
    assert ctx.get("event.merchant.category") is MISSING         # does not apply to a transfer
    assert ctx.get("event.seq") is MISSING                       # not in the keyword table
    assert ctx.get("event.customer") is MISSING
    assert ctx.get("f.not_a_feature") is MISSING


def test_builtins_scope():
    card = CARD(1)
    ctx = FactContext(card, [], 777, set())
    assert ctx.get("account.balance") == 777
    assert ctx.get("txn.hour") == 22
    assert ctx.get("txn.geo_is_home") is MISSING                 # card payments carry no geo
    for f in ("counterparty.is_new", "counterparty.first_seen_days",
              "counterparty.confirmed_fraud", "counterparty.mins_since_beneficiary_add"):
        assert ctx.get(f) is MISSING, f                          # transfers only
    bill = E("BILL_PAY", 2, customer=CUST, account_id="A-1", amount=10, biller_category="GAS")
    assert FactContext(bill, [], 5, set()).get("txn.geo_is_home") is MISSING
    cash = CASH(3)
    assert FactContext(cash, [], 5, set()).get("txn.geo_is_home") is False   # Dhaka vs Rajshahi
    assert FactContext(cash, [], 5, set()).get("counterparty.is_new") is MISSING


def test_amount_pct_and_hour_and_first_seen_days():
    zero = dict(CUST, avg_monthly_out=0)
    t = TR(1, amount=250, cust=zero)
    assert FactContext(t, [], 1, set()).get("txn.amount_pct_of_monthly_avg") == 25000   # max(1, 0)
    t = TR(1, amount=1999, cust=dict(CUST, avg_monthly_out=1000))
    assert FactContext(t, [], 1, set()).get("txn.amount_pct_of_monthly_avg") == 199      # floor
    # 00:30 in Dhaka is already the next calendar day there
    late = TR(150, first_seen="2026-12-10")                       # 22:00 + 150 min = 00:30 on the 11th
    ctx = FactContext(late, [], 1, set())
    assert ctx.get("txn.hour") == 0
    assert ctx.get("counterparty.first_seen_days") == 1
    assert ctx.get("counterparty.is_new") is False
    assert FactContext(TR(1), [], 1, set()).get("counterparty.first_seen_days") is MISSING


def test_confirmed_fraud_and_beneficiary_add():
    cur = TR(30, payee="X-9")
    assert FactContext(cur, [], 1, {"X-9"}).get("counterparty.confirmed_fraud") is True
    assert FactContext(cur, [], 1, set()).get("counterparty.confirmed_fraud") is False
    add = lambda m, acct, cust=CUST: E("BENEFICIARY_ADD", m, customer=cust,   # noqa: E731
                                        beneficiary={"account_id": acct, "bank": "B", "name": "N"})
    hist = [add(1, "X-9"), add(10, "X-9", cust=CUST2), add(12, "X-8")]
    # latest add by THIS customer of THIS payee is minute 1 -> 29 full minutes
    assert FactContext(cur, hist, 1, set()).get("counterparty.mins_since_beneficiary_add") == 29
    assert FactContext(cur, [add(5, "X-8")], 1, set()).get("counterparty.mins_since_beneficiary_add") is MISSING


# --------------------------------------------------------------------------- RL 1.6 features

def test_window_includes_both_ends():
    cur = TR(60)
    hist = [TR(0), TR(30)]
    assert feat("f.out_cnt_60m", cur, [TR(0)]) == 1                       # exactly t-60m counts
    early = TR(0)
    early["_t"] -= 1                                                     # one second too early
    assert feat("f.out_cnt_60m", cur, [early]) == 0
    assert feat("f.out_cnt_60m", cur, hist) == 2


def test_current_event_counts_only_where_the_table_says():
    cur = TR(10, payee="X-7", acct="A-1")
    hist = [TR(5, payee="X-7", acct="A-2", cust=CUST2)]
    assert feat("f.payers_60m", cur, hist) == 1          # current does not count
    assert feat("f.senders_to_cp_60m", cur, hist) == 2   # current also counts
    assert feat("f.senders_15m", cur, hist) == 2
    assert feat("f.cp_senders_30m", cur, []) == 1         # only the current one
    assert feat("f.out_sum_30m_inc", TR(10, amount=700), [TR(1, amount=300)]) == 1000
    assert feat("f.out_sum_30m", TR(10, amount=700), [TR(1, amount=300)]) == 300
    c = CASH(20, agent="AG-2")
    assert feat("f.agents_90m", c, [CASH(1, agent="AG-1"), CASH(2, agent="AG-2")]) == 2
    assert feat("f.card_max_120m", CARD(5, amount=900), [CARD(1, amount=40)]) == 900
    assert feat("f.card_max_30m", CARD(5, amount=900), [CARD(1, amount=40)]) == 40


def test_missing_key_on_current_event_means_missing_feature():
    # card features on a transfer, device features on a cash-out, payee features on a card payment
    assert feat("f.card_count_10m", TR(5), [CARD(1)]) is MISSING
    assert feat("f.small_card_10m", TR(5), [CARD(1)]) is MISSING
    assert feat("f.dev_fail_30m", CASH(5), [LOGIN(1, False)]) is MISSING
    assert feat("f.dev_big_60m", CASH(5), []) is MISSING
    assert feat("f.payers_60m", CARD(5), [TR(1)]) is MISSING
    assert feat("f.senders_15m", CARD(5), []) is MISSING                 # even 'current counts' ones


def test_past_event_without_key_never_counts():
    # MFS cash-outs carry no device_id, so they never count for the device feature
    assert feat("f.dev_big_60m", TR(10, amount=5), [CASH(1, amount=50000), TR(2, amount=20000)]) == 1


def test_zero_vs_missing_and_sum_skips_missing_amounts():
    cur = TR(10)
    assert feat("f.out_count_10m", cur, []) == 0
    assert feat("f.out_sum_15m", cur, []) == 0
    assert feat("f.tr_max_60m", cur, []) is MISSING
    assert feat("f.cash_max_45m", CASH(10), []) is MISSING
    assert feat("f.mins_since_sim_swap", cur, []) is MISSING
    assert feat("f.last_memo", cur, []) is MISSING
    # logins have no amount: skipped, transfers summed
    assert feat("f.cust_amt_60m", cur, [LOGIN(1, True), TR(2, amount=400)]) == 400


def test_last_value_features_never_fall_back_to_older_events():
    cur = TR(30)
    hist = [TR(1, memo="gift"), TR(2)]                   # latest transfer has no memo
    assert feat("f.last_memo", cur, hist) is MISSING
    hist = [TR(1, memo="gift"), CASH(2, memo="rent")]
    assert feat("f.last_memo", cur, hist) == "gift"      # cash-outs are not in f.last_memo
    assert feat("f.last_out_memo", cur, hist) == "rent"
    hist = [TR(1, memo="gift"), TR(2, memo=None)]
    assert feat("f.last_memo", cur, hist) is MISSING     # null memo is no memo


def test_minutes_since_are_whole_minutes_rounded_down():
    swap = E("SIM_SWAP", 0, customer=CUST)
    cur = TR(0)
    cur["_t"] = swap["_t"] + 59
    assert feat("f.mins_since_sim_swap", cur, [swap]) == 0
    cur["_t"] = swap["_t"] + 61
    assert feat("f.mins_since_sim_swap", cur, [swap]) == 1
    other = E("SIM_SWAP", 0, customer=CUST2)
    assert feat("f.mins_since_sim_swap", TR(5), [other]) is MISSING     # another customer


def test_login_filters_and_distinct_values():
    hist = [LOGIN(1, False), LOGIN(2, True), LOGIN(3, False, device="D-2"), LOGIN(4, False, cust=CUST2)]
    cur = TR(10)
    assert feat("f.failed_logins_20m", cur, hist) == 2
    assert feat("f.failed_25m", cur, hist) == 2
    assert feat("f.mins_since_fail", cur, hist) == 7
    assert feat("f.mins_since_login", cur, hist) == 8
    assert feat("f.devices_60m", cur, hist) == 2
    assert feat("f.dev_fail_30m", cur, hist) == 2          # device D-1: C-1 at 1 and C-2 at 4
    assert feat("f.dev_people_60m", cur, hist) == 2


def test_out_new_sum_counts_only_never_paid_payees():
    hist = [TR(1, amount=100), TR(2, amount=50, first_seen="2026-01-01")]
    assert feat("f.out_new_sum_90m", TR(10), hist) == 100


def test_every_feature_resolves_without_error_on_every_money_out_type():
    evs = [TR(5), CARD(5), CASH(5), E("BILL_PAY", 5, customer=CUST, account_id="A-1", amount=1, biller_category="GAS")]
    hist = [TR(1), CARD(2), CASH(3), LOGIN(4, False)]
    for cur in evs:
        for name in FEATURES:
            FactContext(cur, hist, 1, set()).get(name)      # must never raise


# --------------------------------------------------------------------------- end to end (HTTP)

@pytest.fixture
def client():
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://t", timeout=20)


def rule(rid, text, prio=10, enabled=True):
    return {"id": rid, "priority": prio, "enabled": enabled, "text": text}


def run(coro):
    return asyncio.run(coro)


def test_facts_cover_all_enabled_rules_even_after_a_stop(client):
    rules = [
        rule("A", "If the amount is 10 Taka or more, approve it with no fraud reason and don't check any further rules.", 1),
        rule("B", "If the largest amount among the earlier transfers of the same account in the 60 minutes before "
                  "this event is 5 Taka or more, hold it as mule activity and keep checking the rest.", 2),
        rule("C", "If the customer's SIM was swapped 60 minutes ago or less, decline it as an account takeover "
                  "and keep checking the rest.", 3, enabled=False),
        rule("D", "If what the customer could still spend from the account just before this event is less than 5 Taka, "
                  "hold it with no fraud reason and keep checking the rest.", 4),
    ]

    async def go():
        async with client:
            n = Night(client, rules)
            await n.start()
            s, b = await n.post(n.transfer(1, 100))
            assert s == 200 and b["decision"] == "APPROVE" and b["matched_rules"] == ["A"]
            # B's feature (null: no earlier transfer) and D's built-in are present; C is disabled; no event.*
            assert b["facts"] == {"f.tr_max_60m": None, "account.balance": 100000}
            assert b["explanation"]
    run(go())


def test_priority_ties_break_by_codepoint_and_stop(client):
    rules = [
        rule("R-9", "If the amount is 1 Taka or more, hold it as mule activity and keep checking the rest.", 5),
        rule("R-10", "If the amount is 1 Taka or more, approve it with no fraud reason and keep checking the rest.", 5),
        rule("R-b", "If the amount is 1 Taka or more, decline it as card testing and don't check any further rules.", 6),
        rule("R-a", "If the amount is 1 Taka or more, decline it as mule activity and keep checking the rest.", 7),
    ]

    async def go():
        async with client:
            n = Night(client, rules)
            await n.start()
            _, b = await n.post(n.transfer(1, 100))
            assert b["matched_rules"] == ["R-10", "R-9", "R-b"]      # 'R-1' < 'R-9'; R-a after the stop
            assert b["decision"] == "DECLINE"
            assert b["reason_codes"] == ["CARD_TESTING"]              # reasons of DECLINE rules only
    run(go())


def test_reason_codes_come_only_from_rules_with_the_winning_decision(client):
    """Organisers' clarification: strictest decision wins; reasons only from rules with that decision."""
    T = "If the amount is 1 Taka or more, {o} and keep checking the rest."
    rules = [
        rule("R1", T.format(o="hold it as mule activity"), 1),
        rule("R2", T.format(o="decline it with no fraud reason"), 2),
        rule("R3", T.format(o="approve it as card testing"), 3),
        rule("R4", T.format(o="decline it as an account takeover"), 4),
        rule("R5", T.format(o="hold it as a social engineering scam"), 5),
        rule("R6", T.format(o="decline it as an account takeover"), 6),
    ]

    async def go():
        async with client:
            n = Night(client, rules)
            await n.start()
            _, b = await n.post(n.transfer(1, 100))
            assert b["decision"] == "DECLINE"
            assert b["matched_rules"] == ["R1", "R2", "R3", "R4", "R5", "R6"]
            assert b["reason_codes"] == ["ACCOUNT_TAKEOVER"]      # NONE dropped, repeat listed once
            n2 = Night(client, rules[:3])
            await n2.start()
            _, b = await n2.post(n2.transfer(1, 100))
            assert (b["decision"], b["reason_codes"]) == ("DECLINE", ["NONE"])   # winner says no fraud reason
            n3 = Night(client, [rules[0], rules[2], rules[4]])
            await n3.start()
            _, b = await n3.post(n3.transfer(1, 100))
            assert (b["decision"], b["reason_codes"]) == ("HOLD", ["MULE_ACTIVITY", "SOCIAL_ENGINEERING_SCAM"])
    run(go())


def test_hold_capacity_per_dhaka_hour_and_default_hold(client):
    async def go():
        async with client:
            n = Night(client, [], cap=1)
            n.rules = []
            e = n.ev("SESSION_START", 0, config={
                "night_start": ts(0), "night_end": ts(300), "hold_capacity_per_hour": 1, "gap_timeout_ms": 300,
                "accounts": n.accounts,
                "rules": {"version": "H", "default": {"decision": "HOLD", "reason": "NONE"}, "rules": []}})
            await n.post(e)
            _, b1 = await n.post(n.transfer(1, 100))                # 22:01 -> default HOLD, uses capacity
            _, b2 = await n.post(n.transfer(2, 100))                # same hour -> capacity gone
            assert (b1["decision"], b1["reason_codes"], b1["balance_after"]) == ("HOLD", ["NONE"], 99900)
            assert (b2["decision"], b2["reason_codes"], b2["matched_rules"]) == ("APPROVE", ["HOLD_CAPACITY_EXCEEDED"], [])
            assert b2["balance_after"] == 99800
            # resolving the hold does not give the capacity back
            await n.post(n.ev("ANALYST_VERDICT", 3, ref_seq=2, verdict="FRAUD"))
            _, b3 = await n.post(n.transfer(4, 100))
            assert b3["reason_codes"] == ["HOLD_CAPACITY_EXCEEDED"]
            assert b3["balance_after"] == 99800                       # +100 released, -100 approved
            _, b4 = await n.post(n.transfer(61, 100))               # 23:01: a new hour
            assert b4["decision"] == "HOLD"
    run(go())


def test_capacity_zero_and_matched_rules_kept(client):
    async def go():
        async with client:
            n = Night(client, [rule("R1", "If the amount is 50 Taka or more, hold it as mule activity and keep checking the rest.")], cap=0)
            await n.start()
            _, b = await n.post(n.transfer(1, 100))
            assert (b["decision"], b["reason_codes"], b["matched_rules"], b["actions"]) == \
                ("APPROVE", ["HOLD_CAPACITY_EXCEEDED"], ["R1"], [])
    run(go())


def test_default_decline_never_freezes_and_freeze_needs_a_decline_rule(client):
    async def go():
        async with client:
            n = Night(client, [])
            e = n.ev("SESSION_START", 0, config={
                "night_start": ts(0), "night_end": ts(300), "hold_capacity_per_hour": 5, "gap_timeout_ms": 300,
                "accounts": n.accounts,
                "rules": {"version": "D", "default": {"decision": "DECLINE", "reason": "MULE_ACTIVITY"}, "rules": []}})
            await n.post(e)
            _, b = await n.post(n.transfer(1, 100))
            assert (b["decision"], b["reason_codes"], b["actions"], b["balance_after"]) == ("DECLINE", ["MULE_ACTIVITY"], [], 100000)
            _, b = await n.post(n.transfer(2, 100))
            assert b["decision"] == "DECLINE" and b["reason_codes"] == ["MULE_ACTIVITY"]   # not frozen
    run(go())


def test_frozen_account_still_receives_money_and_declines_out(client):
    rules = [rule("F", "If the amount is 90000 Taka or more, decline it as an account takeover, freeze the account, "
                       "and don't check any further rules.")]

    async def go():
        async with client:
            n = Night(client, rules)
            await n.start()
            _, b = await n.post(n.transfer(1, 95000))
            assert b["actions"] == [{"type": "FREEZE", "account_id": "A-1"}] and b["balance_after"] == 100000
            _, b = await n.post(n.ev("SALARY_CREDIT", 2, customer=CUST, account_id="A-1", amount=500, source="ACME"))
            assert (b["decision"], b["reason_codes"], b["balance_after"]) == ("APPROVE", ["NONE"], 100500)
            _, b = await n.post(n.transfer(3, 1))
            assert (b["decision"], b["reason_codes"], b["matched_rules"], b["actions"]) == \
                ("DECLINE", ["ACCOUNT_FROZEN"], [], [])
            assert b["balance_after"] == 100500 and b.get("facts", {}) == {}
            # frozen is checked before funds
            _, b = await n.post(n.transfer(4, 10 ** 9))
            assert b["reason_codes"] == ["ACCOUNT_FROZEN"]
    run(go())


def test_funds_boundary_and_internal_credit(client):
    other = {"account_id": "A-2", "customer_id": "C-2", "balance": 0}

    async def go():
        async with client:
            n = Night(client, [], balance=1000, extra_accounts=[other])
            await n.start()
            _, b = await n.post(n.transfer(1, 1001, payee="A-2", rail="INTERNAL"))
            assert b["reason_codes"] == ["INSUFFICIENT_FUNDS"] and b["balance_after"] == 1000
            _, b = await n.post(n.transfer(2, 1000, payee="A-2", rail="INTERNAL"))    # equal is enough
            assert b["decision"] == "APPROVE" and b["balance_after"] == 0
            # the receiver got it at once: it can now spend it
            _, b = await n.post(n.transfer(3, 1000, cust=CUST2, acct="A-2"))
            assert b["decision"] == "APPROVE" and b["balance_after"] == 0
    run(go())


def test_verdicts(client):
    other = {"account_id": "A-2", "customer_id": "C-2", "balance": 0}
    rules = [rule("H", "If the amount is 500 Taka or more, hold it as mule activity and keep checking the rest.")]

    async def go():
        async with client:
            n = Night(client, rules, balance=10000, extra_accounts=[other])
            await n.start()                                                         # seq 1
            await n.post(n.transfer(1, 600, payee="A-2", rail="INTERNAL"))         # 2 HOLD 9400
            await n.post(n.transfer(2, 700, payee="X-5"))                          # 3 HOLD 8700
            _, b = await n.post(n.transfer(3, 100, payee="X-6"))                   # 4 APPROVE 8600
            assert b["balance_after"] == 8600
            await n.post(n.ev("ANALYST_VERDICT", 4, ref_seq=2, verdict="LEGIT"))   # 5 capture, credit A-2
            await n.post(n.ev("ANALYST_VERDICT", 5, ref_seq=2, verdict="FRAUD"))   # 6 already resolved
            await n.post(n.ev("ANALYST_VERDICT", 6, ref_seq=3, verdict="FRAUD"))   # 7 release 700
            await n.post(n.ev("ANALYST_VERDICT", 7, ref_seq=3, verdict="FRAUD"))   # 8 repeated: nothing
            await n.post(n.ev("ANALYST_VERDICT", 8, ref_seq=4, verdict="FRAUD"))   # 9 not a hold: payee only
            await n.post(n.ev("ANALYST_VERDICT", 9, ref_seq=1, verdict="FRAUD"))   # 10 not a money event
            await n.post(n.ev("ANALYST_VERDICT", 10, ref_seq=99, verdict="LEGIT")) # 11 future seq
            _, b = await n.post(n.transfer(11, 1, payee="X-6"))                    # 12
            assert b["balance_after"] == 9300 - 1
            _, b2 = await n.post(n.transfer(12, 1, cust=CUST2, acct="A-2", payee="X-5"))
            assert b2["balance_after"] == 600 - 1                                 # LEGIT credited A-2
    run(go())


def test_fraud_verdict_confirms_payee_whatever_was_decided(client):
    rules = [rule("C", "If the payee has been confirmed as a fraudster by the bank's analysts, decline it as mule "
                       "activity and don't check any further rules.")]

    async def go():
        async with client:
            n = Night(client, rules, balance=100)
            await n.start()
            _, b = await n.post(n.transfer(1, 5000, payee="X-7"))       # seq 2: INSUFFICIENT_FUNDS
            assert b["reason_codes"] == ["INSUFFICIENT_FUNDS"]
            _, b = await n.post(n.transfer(2, 10, payee="X-7"))         # seq 3: not yet confirmed
            assert b["decision"] == "APPROVE" and b["facts"] == {"counterparty.confirmed_fraud": False}
            await n.post(n.ev("ANALYST_VERDICT", 3, ref_seq=2, verdict="FRAUD"))
            _, b = await n.post(n.transfer(4, 10, payee="X-7"))
            assert b["decision"] == "DECLINE" and b["facts"] == {"counterparty.confirmed_fraud": True}
    run(go())


def test_duplicates_replay_even_after_rules_change_and_ignore_received_at(client):
    async def go():
        async with client:
            n = Night(client, [])
            await n.start()
            first = n.transfer(1, 100)
            s1, b1 = await n.post(first)
            await n.post(n.ev("RULES_UPDATE", 2, rules={"version": "2", "default": {"decision": "DECLINE", "reason": "NONE"}, "rules": []}))
            again = dict(first, received_at=ts(9))
            assert await n.post(again) == (s1, b1)
            assert await n.post(dict(first, amount=101)) == (409, {"error": "PAYLOAD_MISMATCH"})
            start_dup = n.ev("SESSION_START", 0, seq=1, config={
                "night_start": ts(0), "night_end": ts(300), "hold_capacity_per_hour": 9, "gap_timeout_ms": 300,
                "accounts": n.accounts, "rules": {"version": "T", "default": {"decision": "APPROVE", "reason": "NONE"}, "rules": []}})
            assert await n.post(start_dup) == (409, {"error": "PAYLOAD_MISMATCH"})
    run(go())


def test_invalid_event_does_not_take_its_seq(client):
    async def go():
        async with client:
            n = Night(client, [])
            await n.start()
            bad = dict(n.transfer(1, 100, seq=2), rail="SWIFT")
            assert await n.post(bad) == (400, {"error": "INVALID_FIELD"})
            s, b = await n.post(n.transfer(1, 100, seq=2))
            assert s == 200 and b["decision"] == "APPROVE" and b["balance_after"] == 99900
            assert (await n.post(n.transfer(2, 100, seq=3, acct="A-404")))[1] == {"error": "UNKNOWN_ACCOUNT"}
            assert (await n.post(n.transfer(2, 100, seq=3, payee="A-404", rail="INTERNAL")))[1] == {"error": "UNKNOWN_ACCOUNT"}
            ok = await n.post(n.transfer(2, 100, seq=3, payee="A-404", rail="NPSB"))       # not INTERNAL: fine
            assert ok[0] == 200 and ok[1]["balance_after"] == 99800
            other = dict(n.transfer(3, 1, seq=4), session_id="NOPE")
            assert await n.post(other) == (400, {"error": "UNKNOWN_SESSION"})
    run(go())


def test_gap_given_up_then_late_copy_is_stale(client):
    async def go():
        async with client:
            n = Night(client, [], gap=200)
            await n.start()
            e2, e3 = n.transfer(1, 100), n.transfer(2, 100)
            s, b = await n.post(e3)                                    # seq 2 never comes
            assert s == 200 and b["balance_after"] == 99900
            assert await n.post(e2) == (409, {"error": "STALE_SEQ"})
            assert await n.post(e3) == (s, b)                          # duplicate still replays
    run(go())


def test_history_counts_declined_events_and_rules_see_events_before_update(client):
    async def go():
        async with client:
            n = Night(client, [], balance=1000)
            await n.start()
            await n.post(n.transfer(1, 5000))                          # declined: insufficient funds
            await n.post(n.ev("LOGIN", 2, customer=CUST, device_id="D-1", geo="Dhaka", success=False))
            upd = {"version": "2", "default": {"decision": "APPROVE", "reason": "NONE"}, "rules": [
                rule("U", "If the account made 1 or more outgoing payments (transfers, MFS cash-outs, card payments or "
                          "bill payments) in the 10 minutes before this one, and the customer failed to log in 1 or more "
                          "times in the 30 minutes before this event, hold it as an account takeover and keep checking the rest.")]}
            await n.post(n.ev("RULES_UPDATE", 3, rules=upd))
            _, b = await n.post(n.transfer(4, 10))
            assert b["facts"] == {"f.out_count_10m": 1, "f.failed_logins_30m": 1}
            assert b["decision"] == "HOLD"
    run(go())


def test_ack_shapes_and_never_422(client):
    async def go():
        async with client:
            n = Night(client, [rule("X", "Whenever the moon is full, decline it as mule activity and keep checking the rest.")])
            s, b = await n.start()
            assert (s, b) == (200, {"decision": "ACK", "reason_codes": ["NONE"], "matched_rules": [], "actions": []})
            for e in (n.ev("SIM_SWAP", 1, customer=CUST), n.ev("PASSWORD_RESET", 2, customer=CUST, device_id="D", method="SMS_OTP"),
                      n.ev("DEVICE_CHANGE", 3, customer=CUST, old_device_id="a", new_device_id="b"),
                      n.ev("BENEFICIARY_ADD", 4, customer=CUST, beneficiary={"account_id": "X", "bank": "B", "name": "N"}),
                      n.ev("LOGIN", 5, customer=CUST, device_id="D", geo="G", success=True),
                      n.ev("RULES_UPDATE", 6, rules={"version": "z", "default": {"decision": "APPROVE", "reason": "NONE"},
                                                     "rules": [rule("Y", "Hold it whenever the risk is high.")]})):
                assert await n.post(e) == (200, {"decision": "ACK", "reason_codes": ["NONE"], "matched_rules": [], "actions": []})
            s, b = await n.post(n.ev("REMITTANCE_IN", 7, customer=CUST, account_id="A-1", amount=5, source_country="AE"))
            assert s == 200 and b["decision"] == "APPROVE" and b["balance_after"] == 100005 and b["explanation"]
            assert await n.post(n.ev("SESSION_END", 8)) == \
                (200, {"decision": "ACK", "reason_codes": ["NONE"], "matched_rules": [], "actions": []})
    run(go())


def test_rush_on_one_account_never_overdraws(client):
    async def go():
        async with client:
            n = Night(client, [], balance=1000)
            await n.start()
            evs = [n.transfer(1, 100) for _ in range(30)]
            res = await asyncio.gather(*(n.post(e) for e in reversed(evs)))
            dec = [b["decision"] for _, b in reversed(res)]
            assert dec[:10] == ["APPROVE"] * 10 and dec[10:] == ["DECLINE"] * 20
            assert min(b["balance_after"] for _, b in res) == 0
    run(go())


# --------------------------------------------------------------------------- PS 8.4 validation

BASE_TR = {"session_id": "V", "seq": 2, "type": "TRANSFER", "ts": "2026-12-10T22:01:00+06:00",
           "received_at": "2026-12-10T22:01:02+06:00", "customer": CUST, "account_id": "A-1", "amount": 10,
           "rail": "NPSB", "device_id": "D", "geo": "G",
           "counterparty": {"account_id": "X", "bank": "B", "name": "N", "first_seen": None}}


def _mut(**kw):
    e = json.loads(json.dumps(BASE_TR))
    for k, v in kw.items():
        if v is KeyError:
            e.pop(k)
        else:
            e[k] = v
    return e


@pytest.mark.parametrize("ev,code", [
    (_mut(seq=0), "INVALID_FIELD"),
    (_mut(seq=2.0), "INVALID_FIELD"),
    (_mut(seq=True), "INVALID_FIELD"),
    (_mut(seq="2"), "INVALID_FIELD"),
    (_mut(seq=KeyError), "MISSING_FIELD"),
    (_mut(session_id=None), "MISSING_FIELD"),
    (_mut(type="WIRE"), "UNKNOWN_TYPE"),
    (_mut(type=None), "MISSING_FIELD"),
    (_mut(ts="2026-12-10T22:01:00Z"), "INVALID_FIELD"),
    (_mut(ts="2026-12-10T22:01:00.5+06:00"), "INVALID_FIELD"),
    (_mut(ts="2026-12-10T24:01:00+06:00"), "INVALID_FIELD"),
    (_mut(ts="2026-02-30T22:01:00+06:00"), "INVALID_FIELD"),
    (_mut(received_at="2026-12-10T22:00:59+06:00"), "INVALID_FIELD"),
    (_mut(amount=-5), "INVALID_FIELD"),
    (_mut(memo=5), "INVALID_FIELD"),
    (_mut(counterparty={"account_id": "X", "bank": "B", "name": "N"}), "MISSING_FIELD"),
    (_mut(counterparty={"account_id": "X", "bank": "B", "name": "N", "first_seen": "2026-13-01"}), "INVALID_FIELD"),
    (_mut(customer=dict(CUST, segment="VIP")), "INVALID_FIELD"),
    (_mut(customer=dict(CUST, age_band="60-")), "INVALID_FIELD"),
    (_mut(customer={k: v for k, v in CUST.items() if k != "home_geo"}), "MISSING_FIELD"),
    (_mut(customer=dict(CUST, account_age_days="9")), "INVALID_FIELD"),
])
def test_validation_codes(ev, code):
    from nightwatch.validation import Invalid, validate_event
    with pytest.raises(Invalid) as e:
        validate_event(ev)
    assert e.value.code == code and e.value.status == 400


def test_valid_variants_pass_validation():
    from nightwatch.validation import validate_event
    validate_event(_mut(memo=None))                         # memo may be null
    validate_event(_mut(memo="\u09ac\u09bf\u0995\u09be\u09b6"))
    validate_event(_mut(received_at=BASE_TR["ts"]))         # equal to ts is fine
    validate_event(_mut(extra_field={"anything": [1, None]}))   # unknown fields are ignored
    validate_event(_mut(amount=2 ** 40))
    validate_event(_mut(customer=dict(CUST, avg_monthly_out=0)))


def test_malformed_bodies(client):
    async def go():
        async with client:
            for raw in (b"", b"{", b"null", b"42", b"\"s\"", b"[]", b"{\"seq\": NaN}", b"\xff\xfe"):
                r = await client.post("/decide", content=raw)
                assert (r.status_code, r.json()) == (400, {"error": "MALFORMED_JSON"}), raw
            r = await client.get("/health")
            assert (r.status_code, r.json()) == (200, {"status": "ok"})
    run(go())
