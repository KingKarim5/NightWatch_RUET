"""The keyword table of the Rule Language (section 2), as data.

Every feature is described declaratively (what is measured, which event types,
which key is shared with the current event, filter, window, whether the
current event counts). One generic engine (features.py) computes all of them,
and the NL compiler matches spoken descriptions against the same descriptors.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Callable, Optional

MONEY_OUT = ("TRANSFER", "MFS_CASHOUT", "CARD_TXN", "BILL_PAY")
MONEY_IN = ("SALARY_CREDIT", "REMITTANCE_IN")
MONEY = MONEY_OUT + MONEY_IN

EVENT_TYPES = (
    "ANALYST_VERDICT", "BENEFICIARY_ADD", "BILL_PAY", "CARD_TXN", "DEVICE_CHANGE",
    "LOGIN", "MFS_CASHOUT", "PASSWORD_RESET", "REMITTANCE_IN", "RULES_UPDATE",
    "SALARY_CREDIT", "SESSION_END", "SESSION_START", "SIM_SWAP", "TRANSFER",
)

DECISIONS = ("APPROVE", "HOLD", "DECLINE")
SEVERITY = {"APPROVE": 0, "HOLD": 1, "DECLINE": 2}
FRAUD_REASONS = (
    "ACCOUNT_TAKEOVER", "MULE_ACTIVITY", "SOCIAL_ENGINEERING_SCAM",
    "CARD_TESTING", "DORMANT_REACTIVATION", "NONE",
)
OPERATORS = ("eq", "neq", "gt", "gte", "lt", "lte", "in", "not_in", "contains_any", "is_missing")

ENUMS = {
    "rail": ("NPSB", "BEFTN", "RTGS", "INTERNAL"),
    "segment": ("STUDENT", "SALARIED", "BUSINESS", "ELDERLY", "EXPAT_FAMILY", "GENERAL"),
    "age_band": ("18-25", "26-35", "36-45", "46-59", "60+"),
    "entry_mode": ("ONLINE", "POS"),
    "verdict": ("FRAUD", "LEGIT"),
}

# Event fields a rule may read (event.<path>).
EVENT_FIELDS = (
    "event.type", "event.amount", "event.account_id", "event.customer.id",
    "event.customer.segment", "event.customer.age_band", "event.customer.account_age_days",
    "event.customer.last_active_days", "event.customer.avg_monthly_out",
    "event.customer.home_geo", "event.geo", "event.device_id", "event.rail", "event.memo",
    "event.counterparty.account_id", "event.counterparty.bank", "event.counterparty.name",
    "event.counterparty.first_seen", "event.agent_id", "event.card_id", "event.merchant.id",
    "event.merchant.category", "event.merchant.country", "event.entry_mode",
    "event.biller_category", "event.source", "event.source_country", "event.success",
    "event.old_device_id", "event.new_device_id", "event.method",
    "event.beneficiary.account_id", "event.beneficiary.bank", "event.beneficiary.name",
    "event.ref_seq", "event.verdict",
)

BUILTINS = (
    "account.balance", "txn.hour", "txn.geo_is_home", "txn.amount_pct_of_monthly_avg",
    "counterparty.is_new", "counterparty.first_seen_days", "counterparty.confirmed_fraud",
    "counterparty.mins_since_beneficiary_add",
)


def _amount_gte_10000(e: dict) -> bool:
    a = e.get("amount")
    return type(a) is int and a >= 10000


def _amount_lte_100(e: dict) -> bool:
    a = e.get("amount")
    return type(a) is int and a <= 100


def _login_failed(e: dict) -> bool:
    return e.get("success") is False


def _login_ok(e: dict) -> bool:
    return e.get("success") is True


def _payee_new(e: dict) -> bool:
    cp = e.get("counterparty")
    return not isinstance(cp, dict) or cp.get("first_seen") is None


@dataclass(frozen=True)
class Feature:
    name: str
    kind: str                 # count | sum | max | distinct | since | last
    types: tuple
    key: str                  # dotted path shared with the current event
    window: Optional[int] = None   # minutes; None for since/last
    include_current: bool = False
    filter: Optional[str] = None   # name of a filter (see FILTERS)
    field: Optional[str] = None    # summed / maxed / distinct / last-value field
    window_family: Optional[str] = None  # e.g. "failed_logins" for f.failed_logins_{N}m


FILTERS: dict[str, Callable[[dict], bool]] = {
    "amount_gte_10000": _amount_gte_10000,
    "amount_lte_100": _amount_lte_100,
    "login_failed": _login_failed,
    "login_ok": _login_ok,
    "payee_new": _payee_new,
}

ACC, CUST, CARD, DEV, PAYEE = "account_id", "customer.id", "card_id", "device_id", "counterparty.account_id"


def _build() -> dict[str, Feature]:
    fs: list[Feature] = [
        Feature("f.agents_90m", "distinct", ("MFS_CASHOUT",), ACC, 90, True, field="agent_id"),
        Feature("f.bills_20m", "count", ("BILL_PAY",), ACC, 20),
        Feature("f.card_30m", "count", ("CARD_TXN",), CARD, 30),
        Feature("f.card_cnt_5m", "count", ("CARD_TXN",), CARD, 5),
        Feature("f.card_count_10m", "count", ("CARD_TXN",), CARD, 10),
        Feature("f.card_max_120m", "max", ("CARD_TXN",), CARD, 120, True, field="amount"),
        Feature("f.card_max_30m", "max", ("CARD_TXN",), CARD, 30, field="amount"),
        Feature("f.card_txn_15m", "count", ("CARD_TXN",), CARD, 15),
        Feature("f.cash_count_60m", "count", ("MFS_CASHOUT",), CUST, 60),
        Feature("f.cash_max_45m", "max", ("MFS_CASHOUT",), ACC, 45, field="amount"),
        Feature("f.cashouts_10m", "count", ("MFS_CASHOUT",), ACC, 10),
        Feature("f.cp_senders_30m", "distinct", ("TRANSFER",), PAYEE, 30, True, field="account_id"),
        Feature("f.cust_amt_60m", "sum", ("TRANSFER", "LOGIN"), CUST, 60, field="amount"),
        Feature("f.dev_big_60m", "count", ("TRANSFER", "MFS_CASHOUT"), DEV, 60, filter="amount_gte_10000"),
        Feature("f.dev_fail_30m", "count", ("LOGIN",), DEV, 30, filter="login_failed"),
        Feature("f.dev_people_60m", "distinct", ("LOGIN", "TRANSFER"), DEV, 60, field="customer.id"),
        Feature("f.devices_60m", "distinct", ("LOGIN",), CUST, 60, field="device_id"),
        Feature("f.failed_25m", "count", ("LOGIN",), CUST, 25, filter="login_failed"),
        Feature("f.last_memo", "last", ("TRANSFER",), ACC, field="memo"),
        Feature("f.last_out_memo", "last", ("TRANSFER", "MFS_CASHOUT"), ACC, field="memo"),
        Feature("f.last_reset_method", "last", ("PASSWORD_RESET",), CUST, field="method"),
        Feature("f.mins_since_device_change", "since", ("DEVICE_CHANGE",), CUST),
        Feature("f.mins_since_fail", "since", ("LOGIN",), CUST, filter="login_failed"),
        Feature("f.mins_since_login", "since", ("LOGIN",), CUST, filter="login_ok"),
        Feature("f.mins_since_out", "since", MONEY_OUT, ACC),
        Feature("f.mins_since_reset", "since", ("PASSWORD_RESET",), CUST),
        Feature("f.mins_since_sim_swap", "since", ("SIM_SWAP",), CUST),
        Feature("f.new_device", "last", ("DEVICE_CHANGE",), CUST, field="new_device_id"),
        Feature("f.out_cnt_60m", "count", MONEY_OUT, ACC, 60),
        Feature("f.out_new_sum_90m", "sum", ("TRANSFER",), ACC, 90, filter="payee_new", field="amount"),
        Feature("f.out_sum_30m_inc", "sum", MONEY_OUT, ACC, 30, True, field="amount"),
        Feature("f.payers_60m", "distinct", ("TRANSFER",), PAYEE, 60, field="account_id"),
        Feature("f.senders_15m", "distinct", ("TRANSFER",), PAYEE, 15, True, field="account_id"),
        Feature("f.senders_to_cp_60m", "distinct", ("TRANSFER",), PAYEE, 60, True, field="account_id"),
        Feature("f.small_card_10m", "count", ("CARD_TXN",), CARD, 10, filter="amount_lte_100"),
        Feature("f.tr_max_60m", "max", ("TRANSFER",), ACC, 60, field="amount"),
    ]
    for n in (20, 30, 45, 60):
        fs.append(Feature(f"f.failed_logins_{n}m", "count", ("LOGIN",), CUST, n,
                          filter="login_failed", window_family="failed_logins"))
    for n in (10, 15, 20, 25, 30):
        fs.append(Feature(f"f.out_count_{n}m", "count", MONEY_OUT, ACC, n, window_family="out_count"))
    for n in (15, 30, 60, 90):
        fs.append(Feature(f"f.out_sum_{n}m", "sum", MONEY_OUT, ACC, n, field="amount", window_family="out_sum"))
    return {f.name: f for f in fs}


FEATURES: dict[str, Feature] = _build()

DEFINED_FACTS = frozenset(EVENT_FIELDS) | frozenset(BUILTINS) | frozenset(FEATURES)


def is_defined(fact: str) -> bool:
    return fact in DEFINED_FACTS


def is_reportable(fact: str) -> bool:
    """Facts echoed in the response: defined built-ins and features, never event.*."""
    return fact in FEATURES or fact in BUILTINS
