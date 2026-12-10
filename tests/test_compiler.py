from app.compiler import compile_ruleset, extract_referenced_facts
from app.models import ConditionAll, ConditionAny, ConditionLeaf, ConditionNot


def test_compile_night0_r1_and_r2_rules():
    ruleset = compile_ruleset(
        {
            "version": "R-2",
            "default": {"decision": "APPROVE", "reason": "NONE"},
            "rules": [
                {
                    "id": "R-ATO-02",
                    "priority": 10,
                    "enabled": True,
                    "text": (
                        "Decline it as an account takeover and freeze the account when three things come together: "
                        "the customer's latest SIM swap was 60 minutes ago or less, "
                        "it's a transfer to a payee this customer has never paid before, and "
                        "either the amount is at least 50000 Taka or this account already made at least 1 outgoing payment "
                        "(a transfer, MFS cash-out, card payment or bill payment) in the 10 minutes before this one. "
                        "Once that matches, don't check any further rules."
                    ),
                },
                {
                    "id": "R-ATO-03",
                    "priority": 20,
                    "enabled": True,
                    "text": (
                        "If the customer has failed to log in 2 or more times in the 45 minutes before this event, "
                        "and their SIM was swapped 60 minutes ago or less, "
                        "hold it for the analysts as an account takeover, and keep checking the rest."
                    ),
                },
            ],
        }
    )
    r1, r2 = ruleset.rules
    assert r1.decision == "DECLINE"
    assert r1.reason == "ACCOUNT_TAKEOVER"
    assert r1.freeze is True
    assert r1.stop is True
    assert r1.when == ConditionAll(
        children=[
            ConditionLeaf(fact="f.mins_since_sim_swap", op="lte", value=60),
            ConditionLeaf(fact="counterparty.is_new", op="eq", value=True),
            ConditionAny(
                children=[
                    ConditionLeaf(fact="event.amount", op="gte", value=50000),
                    ConditionLeaf(fact="f.out_count_10m", op="gte", value=1),
                ]
            ),
        ]
    )
    assert extract_referenced_facts(r1) == {
        "f.mins_since_sim_swap",
        "counterparty.is_new",
        "event.amount",
        "f.out_count_10m",
    }

    assert r2.decision == "HOLD"
    assert r2.reason == "ACCOUNT_TAKEOVER"
    assert r2.freeze is False
    assert r2.stop is False
    assert r2.when == ConditionAll(
        children=[
            ConditionLeaf(fact="f.failed_logins_45m", op="gte", value=2),
            ConditionLeaf(fact="f.mins_since_sim_swap", op="lte", value=60),
        ]
    )
    assert extract_referenced_facts(r2) == {
        "f.failed_logins_45m",
        "f.mins_since_sim_swap",
    }


def test_unknown_concept_and_unsupported_window_compile_to_missing():
    ruleset = compile_ruleset(
        {
            "version": "R-X",
            "default": {"decision": "APPROVE", "reason": "NONE"},
            "rules": [
                {
                    "id": "R-UNK-1",
                    "priority": 10,
                    "enabled": True,
                    "text": "If the customer's risk score is 80 or more, decline it as card testing, and don't check any further rules.",
                },
                {
                    "id": "R-UNK-2",
                    "priority": 20,
                    "enabled": True,
                    "text": (
                        "If the number of outgoing payments (transfers, MFS cash-outs, card payments or bill payments) "
                        "from the same account in the 5 minutes before this one is 3 or more, "
                        "hold it for the analysts as mule activity, and keep checking the rest."
                    ),
                },
            ],
        }
    )
    # Undefined concepts and windows become a missing fact (§1.6 item 5). The exact
    # operator shape is not graded; what matters is that the rule can never fire.
    assert ruleset.rules[0].when.fact == "__unknown__"
    assert ruleset.rules[1].when.fact == "__unknown__"


def test_strict_types_contains_any_empty_lists_and_not():
    ruleset = compile_ruleset(
        {
            "version": "R-T",
            "default": {"decision": "APPROVE", "reason": "NONE"},
            "rules": [
                {
                    "id": "R-1",
                    "priority": 1,
                    "enabled": True,
                    "text": (
                        "If it is not the case that both whether the payee is new equals the number 1 "
                        'and the memo contains any of these, ignoring case: "Cash", "জরুরি", '
                        "then approve it with no fraud reason, and keep checking the rest."
                    ),
                },
                {
                    "id": "R-2",
                    "priority": 2,
                    "enabled": True,
                    "text": (
                        'If the merchant country is none of these: "BD" '
                        "and all of an empty list of conditions are met, which is always true, "
                        "then hold it as card testing, and don't check any further rules."
                    ),
                },
            ],
        }
    )
    assert isinstance(ruleset.rules[0].when, ConditionNot)
    assert ruleset.rules[0].when == ConditionNot(
        child=ConditionAll(
            children=[
                ConditionLeaf(fact="counterparty.is_new", op="eq", value=1),
                ConditionLeaf(fact="event.memo", op="contains_any", value=["Cash", "জরুরি"]),
            ]
        )
    )
    # "all of an empty list ... which is always true" is a tautology; the parser
    # simplifies it out of the conjunction (same meaning: A and true == A).
    assert ruleset.rules[1].when == ConditionAll(
        children=[
            ConditionLeaf(fact="event.merchant.country", op="not_in", value=["BD"]),
        ]
    )


def test_enums_built_in_facts_and_diverse_features():
    ruleset = compile_ruleset(
        {
            "version": "R-D",
            "default": {"decision": "APPROVE", "reason": "NONE"},
            "rules": [
                {
                    "id": "R-D1",
                    "priority": 1,
                    "enabled": True,
                    "text": (
                        "If both the customer's segment is elderly customers and the transfer is sent by RTGS "
                        "and the payee has been confirmed as a fraudster is true, "
                        "then decline it as a social engineering scam, and don't check any further rules."
                    ),
                },
                {
                    "id": "R-D2",
                    "priority": 2,
                    "enabled": True,
                    "text": (
                        "Hold it for the analysts as a dormant reactivation when all of these: "
                        "the customer's age band is aged 60 or more, "
                        "days since the customer's last activity before tonight is more than 180, "
                        "the amount as a percentage of the customer's average monthly outgoing amount is at least 300, "
                        "and the current place is the customer's home city is false. "
                        "Once that matches, keep checking the rest."
                    ),
                },
                {
                    "id": "R-D3",
                    "priority": 3,
                    "enabled": True,
                    "text": (
                        "If either the sum of outgoing payments (transfers, MFS cash-outs, card payments or bill payments) "
                        "from the same account in the 30 minutes before this one including this event is more than 100000 Taka "
                        "or the number of different senders transferring to the same payee account in the 60 minutes before this one "
                        "including this event is 4 or more, "
                        "then hold it as mule activity, and keep checking the rest."
                    ),
                },
            ],
        }
    )
    assert ruleset.rules[0].when == ConditionAll(
        children=[
            ConditionLeaf(fact="event.customer.segment", op="eq", value="ELDERLY"),
            ConditionLeaf(fact="event.rail", op="eq", value="RTGS"),
            ConditionLeaf(fact="counterparty.confirmed_fraud", op="eq", value=True),
        ]
    )
    assert ruleset.rules[1].when == ConditionAll(
        children=[
            ConditionLeaf(fact="event.customer.age_band", op="eq", value="60+"),
            ConditionLeaf(fact="event.customer.last_active_days", op="gt", value=180),
            ConditionLeaf(fact="txn.amount_pct_of_monthly_avg", op="gte", value=300),
            ConditionLeaf(fact="txn.geo_is_home", op="eq", value=False),
        ]
    )
    assert ruleset.rules[2].when == ConditionAny(
        children=[
            ConditionLeaf(fact="f.out_sum_30m_inc", op="gt", value=100000),
            ConditionLeaf(fact="f.senders_to_cp_60m", op="gte", value=4),
        ]
    )


def test_shorthand_event_type_segment_and_payers():
    ruleset = compile_ruleset(
        {
            "version": "R-S",
            "default": {"decision": "APPROVE", "reason": "NONE"},
            "rules": [
                {
                    "id": "R-S1",
                    "priority": 1,
                    "enabled": True,
                    "text": (
                        "If it is a card payment and the customer is an elderly customer "
                        "and the number of different payers to the same payee account in the 60 minutes before this event is 3 or more, "
                        "then hold it for the analysts as mule activity, and keep checking the rest."
                    ),
                }
            ],
        }
    )
    assert ruleset.rules[0].when == ConditionAll(
        children=[
            ConditionLeaf(fact="event.type", op="eq", value="CARD_TXN"),
            ConditionLeaf(fact="event.customer.segment", op="eq", value="ELDERLY"),
            ConditionLeaf(fact="f.payers_60m", op="gte", value=3),
        ]
    )


def test_adversarial_precedence_nesting_lists_units_and_outcome_first():
    ruleset = compile_ruleset(
        {
            "version": "R-ADV",
            "default": {"decision": "APPROVE", "reason": "NONE"},
            "rules": [
                {
                    "id": "R-P1",
                    "priority": 1,
                    "enabled": True,
                    "text": (
                        "If it is not the case that the login failed, and the amount is 200 percent or more "
                        "of the monthly avg? Wait: the amount as a percentage of the customer's average monthly outgoing amount is 200 percent or more, "
                        "then decline it as card testing, and don't check any further rules."
                    ).replace(
                        "the amount is 200 percent or more of the monthly avg? Wait: ", ""
                    ),
                },
                {
                    "id": "R-P2",
                    "priority": 2,
                    "enabled": True,
                    "text": (
                        "If either the event type is one of: a transfer, a card payment, or a bill payment, "
                        "or the customer's age band is one of: aged 60 or more, 46-59, "
                        "and the customer's SIM swap was 30 minutes ago or less, "
                        "then hold it for the analysts as an account takeover, and keep checking the rest."
                    ),
                },
                {
                    "id": "R-P3",
                    "priority": 3,
                    "enabled": True,
                    "text": (
                        "Decline it as mule activity when the customer is one of: elderly, student, "
                        "and any one of these: the city where this event was made is the customer's home city, "
                        "the payee was added as a beneficiary 10 minutes ago or less. "
                        "Freeze the account, and don't check any further rules."
                    ),
                },
                {
                    "id": "R-P4",
                    "priority": 4,
                    "enabled": True,
                    "text": (
                        "If both the bank's analysts have confirmed this payee as a fraudster, "
                        "and the number of distinct MFS agents in the 90 minutes before this event including the current event is 3 or more, "
                        "then decline it as mule activity, and don't check any further rules."
                    ),
                },
                {
                    "id": "R-P5",
                    "priority": 5,
                    "enabled": True,
                    "text": (
                        "If the largest outgoing payment in the 10 minutes before this event is 5000 or more, "
                        "then hold it as card testing, and keep checking the rest."
                    ),
                },
            ],
        }
    )
    r1, r2, r3, r4, r5 = ruleset.rules
    assert r1.when == ConditionAll(
        children=[
            ConditionNot(child=ConditionLeaf(fact="event.success", op="eq", value=False)),
            ConditionLeaf(fact="txn.amount_pct_of_monthly_avg", op="gte", value=200),
        ]
    )
    assert r2.when == ConditionAll(
        children=[
            ConditionAny(
                children=[
                    ConditionLeaf(fact="event.type", op="in", value=["TRANSFER", "CARD_TXN", "BILL_PAY"]),
                    ConditionLeaf(fact="event.customer.age_band", op="in", value=["60+", "46-59"]),
                ]
            ),
            ConditionLeaf(fact="f.mins_since_sim_swap", op="lte", value=30),
        ]
    )
    assert r3.freeze is True and r3.stop is True and r3.decision == "DECLINE"
    assert r3.when == ConditionAll(
        children=[
            ConditionLeaf(fact="event.customer.segment", op="in", value=["ELDERLY", "STUDENT"]),
            ConditionAny(
                children=[
                    ConditionLeaf(fact="txn.geo_is_home", op="eq", value=True),
                    ConditionLeaf(fact="counterparty.mins_since_beneficiary_add", op="lte", value=10),
                ]
            ),
        ]
    )
    assert r4.when == ConditionAll(
        children=[
            ConditionLeaf(fact="counterparty.confirmed_fraud", op="eq", value=True),
            ConditionLeaf(fact="f.agents_90m", op="gte", value=3),
        ]
    )
    # "largest outgoing payment in 10 minutes" is not a defined feature: missing.
    assert r5.when.fact == "__unknown__"
