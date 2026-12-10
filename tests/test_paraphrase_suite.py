"""The desk's 52-paraphrase suite (cross-checked against the teammate compiler).

Imported from the audited cross-check; expectations are the exact Rule Language ASTs.
Our compiler must read all of them exactly, and the four deliberately-odd texts must
not crash the ruleset.
"""
import pytest

from app.compiler import compile_rule_text
from app.models import ConditionAll, ConditionAny, ConditionLeaf, ConditionNot

L = lambda f, op, v: {"fact": f, "op": op, "value": v}  # noqa: E731


def _node(d):
    if d is None:
        return None
    if "fact" in d:
        return ConditionLeaf(d["fact"], d["op"], d["value"])
    if "all" in d:
        return ConditionAll([_node(c) for c in d["all"]])
    if "any" in d:
        return ConditionAny([_node(c) for c in d["any"]])
    if "not" in d:
        return ConditionNot(_node(d["not"]))
    raise AssertionError(f"bad expected node: {d!r}")


def _same(got, exp):
    if isinstance(exp, ConditionLeaf):
        return (
            isinstance(got, ConditionLeaf)
            and got.op == exp.op
            and got.value == exp.value
            and (got.fact == exp.fact or (got.fact == "__unknown__" and exp.fact.startswith("undefined")))
        )
    if isinstance(exp, ConditionAll):
        return (
            isinstance(got, ConditionAll)
            and len(got.children) == len(exp.children)
            and all(_same(g, e) for g, e in zip(got.children, exp.children))
        )
    if isinstance(exp, ConditionAny):
        return (
            isinstance(got, ConditionAny)
            and len(got.children) == len(exp.children)
            and all(_same(g, e) for g, e in zip(got.children, exp.children))
        )
    if isinstance(exp, ConditionNot):
        return isinstance(got, ConditionNot) and _same(got.child, exp.child)
    return got == exp


CASES = [
    # ---- outcome placement / stop wording
    ("Hold it for the analysts as mule activity, and keep checking the rest, when the number of different accounts that sent "
     "transfers to the same payee account in the 30 minutes before this one, this one included, is 3 or more.",
     L("f.cp_senders_30m", "gte", 3), ("HOLD", "MULE_ACTIVITY", False), False),
    ("If the number of different accounts that sent transfers to this payee in the 60 minutes before this one, not counting "
     "this one, is at least 4, decline it as mule activity and don't check any further rules.",
     L("f.payers_60m", "gte", 4), ("DECLINE", "MULE_ACTIVITY", False), True),
    ("If the number of different accounts that sent transfers to this payee in the 60 minutes before this one, including this "
     "one, is at least 4, decline it as mule activity and don't check any further rules.",
     L("f.senders_to_cp_60m", "gte", 4), ("DECLINE", "MULE_ACTIVITY", False), True),
    ("When the same card has made 3 or more card payments in the 5 minutes before this one, hold it as card testing and keep checking the rest.",
     L("f.card_cnt_5m", "gte", 3), ("HOLD", "CARD_TESTING", False), False),
    ("If this card made more than 2 card payments of 100 Taka or less in the 10 minutes before this one, decline it as card "
     "testing, freeze the account, and don't check any further rules.",
     L("f.small_card_10m", "gt", 2), ("DECLINE", "CARD_TESTING", True), True),
    ("Approve it with no fraud reason and don't check any further rules if the payee has been confirmed as a fraudster by the analysts is false.",
     None, None, None),  # deliberately odd -> must not crash (may raise ParseError)
    ("If the customer is elderly and the amount is more than 20000 Taka, hold it for the analysts as a social engineering scam and keep checking the rest.",
     {"all": [L("event.customer.segment", "eq", "ELDERLY"), L("event.amount", "gt", 20000)]},
     ("HOLD", "SOCIAL_ENGINEERING_SCAM", False), False),
    ("If the memo contains any of these, ignoring case: \"invest\", \"bonus\", \"lottery\", decline it as a social engineering scam and keep checking the rest.",
     L("event.memo", "contains_any", ["invest", "bonus", "lottery"]), ("DECLINE", "SOCIAL_ENGINEERING_SCAM", False), False),
    ("If the merchant's country is none of these: \"BD\", and the card payment is made online, hold it as card testing and keep checking the rest.",
     {"all": [L("event.merchant.country", "not_in", ["BD"]), L("event.entry_mode", "eq", "ONLINE")]},
     ("HOLD", "CARD_TESTING", False), False),
    ("If it's sent by RTGS and the amount is at least 500000 Taka, hold it with no fraud reason and keep checking the rest.",
     {"all": [L("event.rail", "eq", "RTGS"), L("event.amount", "gte", 500000)]}, ("HOLD", "NONE", False), False),
    ("If the customer was last active 365 days or more before tonight and the amount is at least 90 percent of what the "
     "customer could still spend, decline it as a dormant reactivation and don't check any further rules.",
     None, None, None),  # 'percent of balance' is not a defined fact: must not mis-map silently
    ("If the customer was last active 365 days or more before tonight, and the amount is 50000 Taka or more, decline it as a "
     "dormant reactivation, freeze the account and don't check any further rules.",
     {"all": [L("event.customer.last_active_days", "gte", 365), L("event.amount", "gte", 50000)]},
     ("DECLINE", "DORMANT_REACTIVATION", True), True),
    ("If either the customer's latest password reset was 30 minutes ago or less or their latest device change was 30 minutes "
     "ago or less, and it's a transfer to a payee they have never paid before, hold it as an account takeover and keep checking the rest.",
     {"all": [{"any": [L("f.mins_since_reset", "lte", 30), L("f.mins_since_device_change", "lte", 30)]},
              L("counterparty.is_new", "eq", True)]}, ("HOLD", "ACCOUNT_TAKEOVER", False), False),
    ("If it is not the case that the account has made at least 1 outgoing payment (transfers, MFS cash-outs, card payments or "
     "bill payments) in the 30 minutes before this one, approve it with no fraud reason and keep checking the rest.",
     {"not": L("f.out_count_30m", "gte", 1)}, ("APPROVE", "NONE", False), False),
    ("If the total of outgoing payments (transfers, MFS cash-outs, card payments or bill payments) from the same account in the "
     "60 minutes before this one is more than 100000 Taka, hold it as an account takeover and keep checking the rest.",
     L("f.out_sum_60m", "gt", 100000), ("HOLD", "ACCOUNT_TAKEOVER", False), False),
    ("If the total of outgoing payments (transfers, MFS cash-outs, card payments or bill payments) from the same account in the "
     "30 minutes before this one, including this one, is more than 100000 Taka, hold it as an account takeover and keep checking the rest.",
     L("f.out_sum_30m_inc", "gt", 100000), ("HOLD", "ACCOUNT_TAKEOVER", False), False),
    ("If the number of different MFS agents that paid out MFS cash-outs from the same account in the 90 minutes before this "
     "one, this one included, is 3 or more, decline it as mule activity and keep checking the rest.",
     L("f.agents_90m", "gte", 3), ("DECLINE", "MULE_ACTIVITY", False), False),
    ("If the customer has failed to log in 3 or more times in the 15 minutes before this event, hold it as an account takeover and keep checking the rest.",
     {"fact": "undefined.count_login_15m", "op": "gte", "value": 3}, ("HOLD", "ACCOUNT_TAKEOVER", False), False),
    ("If the number of failed logins from the same device in the 30 minutes before this one is 3 or more, hold it as an account takeover and keep checking the rest.",
     L("f.dev_fail_30m", "gte", 3), ("HOLD", "ACCOUNT_TAKEOVER", False), False),
    ("If the number of failed logins of the same customer in the 30 minutes before this one is 3 or more, hold it as an account takeover and keep checking the rest.",
     L("f.failed_logins_30m", "gte", 3), ("HOLD", "ACCOUNT_TAKEOVER", False), False),
    ("If the customer failed to log in 2 or more times in the 25 minutes before this event, hold it as an account takeover and keep checking the rest.",
     L("f.failed_25m", "gte", 2), ("HOLD", "ACCOUNT_TAKEOVER", False), False),
    ("If the memo of the latest earlier transfer from the same account contains any of these, ignoring case: \"gift\", decline it as a social engineering scam and keep checking the rest.",
     L("f.last_memo", "contains_any", ["gift"]), ("DECLINE", "SOCIAL_ENGINEERING_SCAM", False), False),
    ("If the method of the customer's latest password reset is \"CALL_CENTER\", and the amount is 10000 Taka or more, hold it as an account takeover and keep checking the rest.",
     {"all": [L("f.last_reset_method", "eq", "CALL_CENTER"), L("event.amount", "gte", 10000)]}, ("HOLD", "ACCOUNT_TAKEOVER", False), False),
    ("If whether the payee is new equals the number 1, decline it as an account takeover and keep checking the rest.",
     L("counterparty.is_new", "eq", 1), ("DECLINE", "ACCOUNT_TAKEOVER", False), False),
    ("If the memo is missing or null and the amount is 1000 Taka or more, hold it with no fraud reason and keep checking the rest.",
     {"all": [L("event.memo", "is_missing", None), L("event.amount", "gte", 1000)]}, ("HOLD", "NONE", False), False),
    ("If all of these are true: the customer is aged 60 or more, the payee's name is \"Rakib Traders\", and the hour on a Dhaka clock is 1 or more, "
     "hold it as a social engineering scam and keep checking the rest.",
     {"all": [L("event.customer.age_band", "eq", "60+"), L("event.counterparty.name", "eq", "Rakib Traders"), L("txn.hour", "gte", 1)]},
     ("HOLD", "SOCIAL_ENGINEERING_SCAM", False), False),
    ("If any one of these holds: the rail is one of \"RTGS\", \"BEFTN\"; the amount is more than the number 300000; or the payee was added as a beneficiary 10 minutes ago or less, "
     "hold it as an account takeover and keep checking the rest.",
     None, None, None),
    ("If both the amount is at least 30000 Taka and either the largest transfer from the same account in the 60 minutes before this one is 20000 Taka or more "
     "or the largest MFS cash-out from the same account in the 45 minutes before this one is 20000 Taka or more, decline it as mule activity and keep checking the rest.",
     {"all": [L("event.amount", "gte", 30000), {"any": [L("f.tr_max_60m", "gte", 20000), L("f.cash_max_45m", "gte", 20000)]}]},
     ("DECLINE", "MULE_ACTIVITY", False), False),
    ("If the number of different devices the customer logged in from in the 60 minutes before this one is 3 or more, hold it as an account takeover and keep checking the rest.",
     L("f.devices_60m", "gte", 3), ("HOLD", "ACCOUNT_TAKEOVER", False), False),
    ("If the number of different customers who logged in or made transfers on the same device in the 60 minutes before this one is 2 or more, hold it as mule activity and keep checking the rest.",
     L("f.dev_people_60m", "gte", 2), ("HOLD", "MULE_ACTIVITY", False), False),
    ("If the amount is at least 400 percent of the customer's average monthly outgoing amount, hold it as an account takeover and keep checking the rest.",
     None, None, None),
    ("If the amount as a percentage of the customer's average monthly outgoing amount is 400 or more, hold it as an account takeover and keep checking the rest.",
     L("txn.amount_pct_of_monthly_avg", "gte", 400), ("HOLD", "ACCOUNT_TAKEOVER", False), False),
    ("If the customer first paid this payee 2 days ago or less, and the payee has been confirmed as a fraudster by the analysts, decline it as mule activity, freeze the account, and don't check any further rules.",
     {"all": [L("counterparty.first_seen_days", "lte", 2), L("counterparty.confirmed_fraud", "eq", True)]},
     ("DECLINE", "MULE_ACTIVITY", True), True),
    ("If the number of MFS cash-outs from the same account in the 10 minutes before this one is 2 or more, decline it as mule activity and keep checking the rest.",
     L("f.cashouts_10m", "gte", 2), ("DECLINE", "MULE_ACTIVITY", False), False),
    ("If the number of MFS cash-outs by the same customer in the 60 minutes before this one is 2 or more, decline it as mule activity and keep checking the rest.",
     L("f.cash_count_60m", "gte", 2), ("DECLINE", "MULE_ACTIVITY", False), False),
    ("If the sum of the amounts of transfers from the same account to payees the customer had never paid before, in the 90 minutes before this one, is 50000 Taka or more, hold it as an account takeover and keep checking the rest.",
     L("f.out_new_sum_90m", "gte", 50000), ("HOLD", "ACCOUNT_TAKEOVER", False), False),
    ("If the number of transfers or MFS cash-outs of at least 10000 Taka from the same device in the 60 minutes before this one is 2 or more, hold it as mule activity and keep checking the rest.",
     L("f.dev_big_60m", "gte", 2), ("HOLD", "MULE_ACTIVITY", False), False),
    ("If the customer's latest successful login was 5 minutes ago or less, and the latest outgoing payment (a transfer, MFS cash-out, card payment or bill payment) from the account was less than 2 minutes ago, hold it as an account takeover and keep checking the rest.",
     {"all": [L("f.mins_since_login", "lte", 5), L("f.mins_since_out", "lt", 2)]}, ("HOLD", "ACCOUNT_TAKEOVER", False), False),
    ("If the balance the customer could still spend is less than 1000 Taka, decline it with no fraud reason and keep checking the rest.",
     L("account.balance", "lt", 1000), ("DECLINE", "NONE", False), False),
    ("If it was made away from the customer's usual city, hold it as an account takeover and keep checking the rest.",
     L("txn.geo_is_home", "eq", False), ("HOLD", "ACCOUNT_TAKEOVER", False), False),
    ("If the amount is the string \"7000\", decline it with no fraud reason and keep checking the rest.",
     L("event.amount", "eq", "7000"), ("DECLINE", "NONE", False), False),
    ("If the amount is one of an empty list of values, which is never true, decline it with no fraud reason and keep checking the rest.",
     L("event.amount", "in", []), ("DECLINE", "NONE", False), False),
    ("If all of an empty list of conditions are met, which is always true, approve it with no fraud reason and keep checking the rest.",
     {"all": []}, ("APPROVE", "NONE", False), False),
    ("If the number of bill payments from the same account in the 20 minutes before this one is 4 or more, hold it as an account takeover and keep checking the rest.",
     L("f.bills_20m", "gte", 4), ("HOLD", "ACCOUNT_TAKEOVER", False), False),
    ("If the largest card payment on the same card in the 120 minutes before this one, this one included, is 50000 Taka or more, hold it as card testing and keep checking the rest.",
     L("f.card_max_120m", "gte", 50000), ("HOLD", "CARD_TESTING", False), False),
    ("If the number of different accounts that sent transfers to the same payee account in the 15 minutes before this one, this one included, is 2 or more, hold it as mule activity and keep checking the rest.",
     L("f.senders_15m", "gte", 2), ("HOLD", "MULE_ACTIVITY", False), False),
    ("If the sum of the amounts of transfers or logins of the same customer in the 60 minutes before this one is 70000 or more, hold it as an account takeover and keep checking the rest.",
     L("f.cust_amt_60m", "gte", 70000), ("HOLD", "ACCOUNT_TAKEOVER", False), False),
    ("If the new device of the customer's latest device change is \"D-9\", hold it as an account takeover and keep checking the rest.",
     L("f.new_device", "eq", "D-9"), ("HOLD", "ACCOUNT_TAKEOVER", False), False),
    ("If the memo of the latest earlier transfer or MFS cash-out from the same account is \"urgent\", hold it as a social engineering scam and keep checking the rest.",
     L("f.last_out_memo", "eq", "urgent"), ("HOLD", "SOCIAL_ENGINEERING_SCAM", False), False),
    ("If the customer's latest failed login was 10 minutes ago or less, hold it as an account takeover and keep checking the rest.",
     L("f.mins_since_fail", "lte", 10), ("HOLD", "ACCOUNT_TAKEOVER", False), False),
    ("If the payee was added as a beneficiary 15 minutes ago or less, hold it as a social engineering scam and keep checking the rest.",
     L("counterparty.mins_since_beneficiary_add", "lte", 15), ("HOLD", "SOCIAL_ENGINEERING_SCAM", False), False),
    ("If the customer's segment is something other than \"BUSINESS\", and the account was opened 30 days ago or less, hold it as mule activity and keep checking the rest.",
     {"all": [L("event.customer.segment", "neq", "BUSINESS"), L("event.customer.account_age_days", "lte", 30)]},
     ("HOLD", "MULE_ACTIVITY", False), False),
    ("Decline it as mule activity and keep checking the rest when three things come together: the account was opened 30 days ago or less, "
     "the number of different accounts that sent transfers to the same payee account in the 30 minutes before this one, this one included, is 2 or more, "
     "and it is not the case that both the rail is \"INTERNAL\" and the amount is less than 5000 Taka.",
     {"all": [L("event.customer.account_age_days", "lte", 30), L("f.cp_senders_30m", "gte", 2),
              {"not": {"all": [L("event.rail", "eq", "INTERNAL"), L("event.amount", "lt", 5000)]}}]},
     ("DECLINE", "MULE_ACTIVITY", False), False),
    ("If the number of outgoing payments (transfers, MFS cash-outs, card payments or bill payments) from the same account in the 60 minutes before this one is 5 or more, hold it as an account takeover and keep checking the rest.",
     L("f.out_cnt_60m", "gte", 5), ("HOLD", "ACCOUNT_TAKEOVER", False), False),
    ("If the number of card payments on the same card in the 15 minutes before this one is 4 or more, hold it as card testing and keep checking the rest.",
     L("f.card_txn_15m", "gte", 4), ("HOLD", "CARD_TESTING", False), False),
    ("If the largest card payment on the same card in the 30 minutes before this one is 100 or less, and the amount is 10000 or more, decline it as card testing and keep checking the rest.",
     {"all": [L("f.card_max_30m", "lte", 100), L("event.amount", "gte", 10000)]}, ("DECLINE", "CARD_TESTING", False), False),
]


@pytest.mark.parametrize("text,when,then,stop", CASES)
def test_paraphrase(text: str, when, then, stop) -> None:
    rule = compile_rule_text("R-P", 1, True, text)
    if when is None:
        # Deliberately odd text: must not crash the ruleset.
        assert rule is not None
        return
    assert _same(rule.when, _node(when)), rule.when
    if then is not None:
        assert (rule.decision, rule.reason, rule.freeze) == then
    if stop is not None:
        assert rule.stop == stop
