"""Eight wordings an independent compiler got wrong; all must compile exactly."""
import pytest

from app.compiler import compile_rule_text
from app.models import ConditionAll, ConditionAny, ConditionLeaf, ConditionNot

L = lambda f, op, v: {"fact": f, "op": op, "value": v}  # noqa: E731


def _node(d):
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
        return isinstance(got, ConditionLeaf) and (got.fact, got.op, got.value) == (exp.fact, exp.op, exp.value)
    if isinstance(exp, ConditionAll):
        return isinstance(got, ConditionAll) and len(got.children) == len(exp.children) and all(_same(g, e) for g, e in zip(got.children, exp.children))
    if isinstance(exp, ConditionAny):
        return isinstance(got, ConditionAny) and len(got.children) == len(exp.children) and all(_same(g, e) for g, e in zip(got.children, exp.children))
    if isinstance(exp, ConditionNot):
        return isinstance(got, ConditionNot) and _same(got.child, exp.child)
    return got == exp


CASES = [
    # a parenthetical amount filter must not be dropped (was silently f.card_count_10m)
    ("If the number of earlier small card payments (amount 100 or less) of the same card in the 10 minutes before this "
     "event is 1 or more, then hold it for the analysts as mule activity, and keep checking the rest.",
     L("f.small_card_10m", "gte", 1)),
    # filter after the key phrase
    ("If the number of earlier transfers or MFS cash-outs of the same device whose amount is at least 10000 in the 60 "
     "minutes before this event is 1 or more, then hold it for the analysts as mule activity, and keep checking the rest.",
     L("f.dev_big_60m", "gte", 1)),
    # a parenthetical type list narrows 'outgoing payment'
    ("If the memo of the latest earlier outgoing payment (transfer or MFS cash-out) of the same account is \"gift\", "
     "then hold it for the analysts as mule activity, and keep checking the rest.",
     L("f.last_out_memo", "eq", "gift")),
    # 'it is a card payment' is the event type, not the card id
    ("If it is a card payment and the customer is an elderly customer and the number of different payers to the same "
     "payee account in the 60 minutes before this event is 3 or more, then hold it for the analysts as mule activity, "
     "and keep checking the rest.",
     {"all": [L("event.type", "eq", "CARD_TXN"), L("event.customer.segment", "eq", "ELDERLY"),
              L("f.payers_60m", "gte", 3)]}),
    # login outcome + percent unit after the number
    ("If it is not the case that the login failed, and the amount as a percentage of the customer's average monthly "
     "outgoing amount is 200 percent or more, then decline it as card testing, and don't check any further rules.",
     {"all": [{"not": L("event.success", "eq", False)}, L("txn.amount_pct_of_monthly_avg", "gte", 200)]}),
    # lists of event types and of age bands
    ("If either the event type is one of: a transfer, a card payment, or a bill payment, or the customer's age band is "
     "one of: aged 60 or more, 46-59, and the customer's SIM swap was 30 minutes ago or less, then hold it for the "
     "analysts as an account takeover, and keep checking the rest.",
     {"all": [{"any": [L("event.type", "in", ["TRANSFER", "CARD_TXN", "BILL_PAY"]),
                       L("event.customer.age_band", "in", ["60+", "46-59"])]},
              L("f.mins_since_sim_swap", "lte", 30)]}),
    # values that name their own field
    ("Decline it as mule activity when the customer is one of: elderly, student, and any one of these: the city where "
     "this event was made is the customer's home city, the payee was added as a beneficiary 10 minutes ago or less. "
     "Freeze the account, and don't check any further rules.",
     {"all": [L("event.customer.segment", "in", ["ELDERLY", "STUDENT"]),
              {"any": [L("txn.geo_is_home", "eq", True), L("counterparty.mins_since_beneficiary_add", "lte", 10)]}]}),
    ("If this is a transfer or a bill payment, and the amount is 5000 Taka or more, hold it with no fraud reason and "
     "keep checking the rest.",
     {"all": [L("event.type", "in", ["TRANSFER", "BILL_PAY"]), L("event.amount", "gte", 5000)]}),
]


@pytest.mark.parametrize("text,when", CASES)
def test_crosscheck_wording(text: str, when) -> None:
    rule = compile_rule_text("R-X", 1, True, text)
    assert _same(rule.when, _node(when)), rule.when
