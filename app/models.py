from __future__ import annotations

import asyncio
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Any, Union

DHAKA_TZ = timezone(timedelta(hours=6))

EVENT_TYPES: frozenset[str] = frozenset(
    {
        "ANALYST_VERDICT",
        "BENEFICIARY_ADD",
        "BILL_PAY",
        "CARD_TXN",
        "DEVICE_CHANGE",
        "LOGIN",
        "MFS_CASHOUT",
        "PASSWORD_RESET",
        "REMITTANCE_IN",
        "RULES_UPDATE",
        "SALARY_CREDIT",
        "SESSION_END",
        "SESSION_START",
        "SIM_SWAP",
        "TRANSFER",
    }
)

MONEY_IN_TYPES: frozenset[str] = frozenset({"SALARY_CREDIT", "REMITTANCE_IN"})
MONEY_OUT_TYPES: frozenset[str] = frozenset(
    {"TRANSFER", "MFS_CASHOUT", "CARD_TXN", "BILL_PAY"}
)
MONEY_TYPES: frozenset[str] = MONEY_IN_TYPES | MONEY_OUT_TYPES
NON_MONEY_TYPES: frozenset[str] = EVENT_TYPES - MONEY_TYPES

RAILS: frozenset[str] = frozenset({"NPSB", "BEFTN", "RTGS", "INTERNAL"})
SEGMENTS: frozenset[str] = frozenset(
    {"STUDENT", "SALARIED", "BUSINESS", "ELDERLY", "EXPAT_FAMILY", "GENERAL"}
)
AGE_BANDS: frozenset[str] = frozenset({"18-25", "26-35", "36-45", "46-59", "60+"})
ENTRY_MODES: frozenset[str] = frozenset({"ONLINE", "POS"})
VERDICTS: frozenset[str] = frozenset({"FRAUD", "LEGIT"})
DECISIONS: frozenset[str] = frozenset({"APPROVE", "HOLD", "DECLINE"})
FRAUD_REASONS: frozenset[str] = frozenset(
    {
        "ACCOUNT_TAKEOVER",
        "MULE_ACTIVITY",
        "SOCIAL_ENGINEERING_SCAM",
        "CARD_TESTING",
        "DORMANT_REACTIVATION",
        "NONE",
    }
)

DECISION_SEVERITY: dict[str, int] = {"APPROVE": 1, "HOLD": 2, "DECLINE": 3}


class CompilationError(Exception):
    """Raised when a spoken-English ruleset cannot be compiled."""


def json_type_name(val: Any) -> str:
    """Return strict JSON type name, distinguishing bool from int."""
    if val is None:
        return "null"
    if isinstance(val, bool):
        return "bool"
    if isinstance(val, int):
        return "int"
    if isinstance(val, float):
        return "float"
    if isinstance(val, str):
        return "str"
    if isinstance(val, list):
        return "list"
    if isinstance(val, dict):
        return "dict"
    return type(val).__name__


def typed_key(val: Any) -> tuple[str, Any]:
    """Return a hashable key that keeps distinct JSON types separate (e.g. True vs 1)."""
    t = json_type_name(val)
    if t == "list":
        return (t, tuple(typed_key(item) for item in val))
    if t == "dict":
        return (t, tuple((k, typed_key(v)) for k, v in sorted(val.items())))
    return (t, val)


@dataclass(frozen=True)
class ConditionLeaf:
    fact: str
    op: str
    value: Any = None


@dataclass(frozen=True)
class ConditionAll:
    children: list[ConditionNode]


@dataclass(frozen=True)
class ConditionAny:
    children: list[ConditionNode]


@dataclass(frozen=True)
class ConditionNot:
    child: ConditionNode


ConditionNode = Union[ConditionLeaf, ConditionAll, ConditionAny, ConditionNot]


@dataclass(frozen=True)
class CompiledRule:
    id: str
    priority: int
    enabled: bool
    when: ConditionNode
    decision: str
    reason: str
    freeze: bool
    stop: bool
    referenced_facts: frozenset[str]


@dataclass(frozen=True)
class CompiledRuleset:
    version: str
    default_decision: str
    default_reason: str
    rules: list[CompiledRule]


@dataclass
class AccountState:
    account_id: str
    customer_id: str
    available_balance: int
    frozen: bool = False


@dataclass
class OpenHold:
    seq: int
    account_id: str
    amount: int
    is_internal_transfer: bool
    receiver_account_id: str | None = None


@dataclass
class HistoryEntry:
    seq: int
    event: dict[str, Any]
    ts_dt: datetime
    ts_sec: int


@dataclass
class PendingEntry:
    seq: int
    payload: dict[str, Any]
    future: asyncio.Future[tuple[int, dict[str, Any]]]
    arrival_monotonic: float


@dataclass
class SessionState:
    session_id: str
    night_start: str
    night_end: str
    hold_capacity_per_hour: int
    gap_timeout_ms: int
    accounts: dict[str, AccountState] = field(default_factory=dict)
    rules: CompiledRuleset = field(
        default_factory=lambda: CompiledRuleset(
            version="", default_decision="APPROVE", default_reason="NONE", rules=[]
        )
    )
    history: list[HistoryEntry] = field(default_factory=list)
    stored_responses: dict[int, tuple[dict[str, Any], int, dict[str, Any]]] = field(
        default_factory=dict
    )
    skipped_seqs: set[int] = field(default_factory=set)
    next_seq: int = 1
    pending: dict[int, PendingEntry] = field(default_factory=dict)
    open_holds: dict[int, OpenHold] = field(default_factory=dict)
    transfers_by_seq: dict[int, str] = field(default_factory=dict)
    holds_used_by_hour: dict[tuple[int, int, int, int], int] = field(
        default_factory=dict
    )
    confirmed_fraud_payees: set[str] = field(default_factory=set)
    lock: asyncio.Lock = field(default_factory=asyncio.Lock)
    gap_task: asyncio.Task[None] | None = None
