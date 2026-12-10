from __future__ import annotations

import unicodedata
from dataclasses import dataclass
from datetime import date
from typing import Any, Callable, Iterable

from app.models import (
    DHAKA_TZ,
    MONEY_OUT_TYPES,
    ConditionAll,
    ConditionAny,
    ConditionLeaf,
    ConditionNode,
    ConditionNot,
    SessionState,
    json_type_name,
    typed_key,
)
from app.validation import is_strict_int, parse_iso_ts


def _get_path(event: dict[str, Any], dotted_path: str) -> Any:
    """Resolve dotted path inside event dict; return None if absent or null."""
    cur: Any = event
    for part in dotted_path.split("."):
        if not isinstance(cur, dict) or part not in cur:
            return None
        cur = cur[part]
        if cur is None:
            return None
    return cur


# ---------------------------------------------------------------------------
# Feature Descriptor Table (all 49 f.* features from Rule Language §2)
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class WindowFeatureSpec:
    kind: str  # "count" | "sum" | "max" | "distinct"
    event_types: frozenset[str]
    key_path: str
    window_minutes: int
    inclusive: bool
    value_path: str | None = None
    extra_filter: Callable[[dict[str, Any]], bool] | None = None


@dataclass(frozen=True)
class LatestFeatureSpec:
    mode: str  # "field" | "mins_since"
    event_types: frozenset[str]
    key_path: str
    value_path: str | None = None
    extra_filter: Callable[[dict[str, Any]], bool] | None = None


_OUT_EVENTS = frozenset({"TRANSFER", "MFS_CASHOUT", "CARD_TXN", "BILL_PAY"})
_TRANSFER_ONLY = frozenset({"TRANSFER"})
_MFS_ONLY = frozenset({"MFS_CASHOUT"})
_CARD_ONLY = frozenset({"CARD_TXN"})
_BILL_ONLY = frozenset({"BILL_PAY"})
_LOGIN_ONLY = frozenset({"LOGIN"})


def _is_failed_login(ev: dict[str, Any]) -> bool:
    return ev.get("success") is False


def _is_success_login(ev: dict[str, Any]) -> bool:
    return ev.get("success") is True


def _is_big_txn(ev: dict[str, Any]) -> bool:
    amt = ev.get("amount")
    return is_strict_int(amt) and amt >= 10000


def _is_small_card(ev: dict[str, Any]) -> bool:
    amt = ev.get("amount")
    return is_strict_int(amt) and amt <= 100


def _is_new_cp(ev: dict[str, Any]) -> bool:
    cp = ev.get("counterparty")
    return isinstance(cp, dict) and cp.get("first_seen") is None


WINDOW_FEATURES: dict[str, WindowFeatureSpec] = {
    "f.agents_90m": WindowFeatureSpec("distinct", _MFS_ONLY, "account_id", 90, True, "agent_id"),
    "f.bills_20m": WindowFeatureSpec("count", _BILL_ONLY, "account_id", 20, False),
    "f.card_30m": WindowFeatureSpec("count", _CARD_ONLY, "card_id", 30, False),
    "f.card_cnt_5m": WindowFeatureSpec("count", _CARD_ONLY, "card_id", 5, False),
    "f.card_count_10m": WindowFeatureSpec("count", _CARD_ONLY, "card_id", 10, False),
    "f.card_max_120m": WindowFeatureSpec("max", _CARD_ONLY, "card_id", 120, True, "amount"),
    "f.card_max_30m": WindowFeatureSpec("max", _CARD_ONLY, "card_id", 30, False, "amount"),
    "f.card_txn_15m": WindowFeatureSpec("count", _CARD_ONLY, "card_id", 15, False),
    "f.cash_count_60m": WindowFeatureSpec("count", _MFS_ONLY, "customer.id", 60, False),
    "f.cash_max_45m": WindowFeatureSpec("max", _MFS_ONLY, "account_id", 45, False, "amount"),
    "f.cashouts_10m": WindowFeatureSpec("count", _MFS_ONLY, "account_id", 10, False),
    "f.cp_senders_30m": WindowFeatureSpec("distinct", _TRANSFER_ONLY, "counterparty.account_id", 30, True, "account_id"),
    "f.cust_amt_60m": WindowFeatureSpec("sum", frozenset({"TRANSFER", "LOGIN"}), "customer.id", 60, False, "amount"),
    "f.dev_big_60m": WindowFeatureSpec("count", frozenset({"TRANSFER", "MFS_CASHOUT"}), "device_id", 60, False, extra_filter=_is_big_txn),
    "f.dev_fail_30m": WindowFeatureSpec("count", _LOGIN_ONLY, "device_id", 30, False, extra_filter=_is_failed_login),
    "f.dev_people_60m": WindowFeatureSpec("distinct", frozenset({"LOGIN", "TRANSFER"}), "device_id", 60, False, "customer.id"),
    "f.devices_60m": WindowFeatureSpec("distinct", _LOGIN_ONLY, "customer.id", 60, False, "device_id"),
    "f.failed_25m": WindowFeatureSpec("count", _LOGIN_ONLY, "customer.id", 25, False, extra_filter=_is_failed_login),
    "f.failed_logins_20m": WindowFeatureSpec("count", _LOGIN_ONLY, "customer.id", 20, False, extra_filter=_is_failed_login),
    "f.failed_logins_30m": WindowFeatureSpec("count", _LOGIN_ONLY, "customer.id", 30, False, extra_filter=_is_failed_login),
    "f.failed_logins_45m": WindowFeatureSpec("count", _LOGIN_ONLY, "customer.id", 45, False, extra_filter=_is_failed_login),
    "f.failed_logins_60m": WindowFeatureSpec("count", _LOGIN_ONLY, "customer.id", 60, False, extra_filter=_is_failed_login),
    "f.out_cnt_60m": WindowFeatureSpec("count", _OUT_EVENTS, "account_id", 60, False),
    "f.out_count_10m": WindowFeatureSpec("count", _OUT_EVENTS, "account_id", 10, False),
    "f.out_count_15m": WindowFeatureSpec("count", _OUT_EVENTS, "account_id", 15, False),
    "f.out_count_20m": WindowFeatureSpec("count", _OUT_EVENTS, "account_id", 20, False),
    "f.out_count_25m": WindowFeatureSpec("count", _OUT_EVENTS, "account_id", 25, False),
    "f.out_count_30m": WindowFeatureSpec("count", _OUT_EVENTS, "account_id", 30, False),
    "f.out_new_sum_90m": WindowFeatureSpec("sum", _TRANSFER_ONLY, "account_id", 90, False, "amount", extra_filter=_is_new_cp),
    "f.out_sum_30m_inc": WindowFeatureSpec("sum", _OUT_EVENTS, "account_id", 30, True, "amount"),
    "f.out_sum_15m": WindowFeatureSpec("sum", _OUT_EVENTS, "account_id", 15, False, "amount"),
    "f.out_sum_30m": WindowFeatureSpec("sum", _OUT_EVENTS, "account_id", 30, False, "amount"),
    "f.out_sum_60m": WindowFeatureSpec("sum", _OUT_EVENTS, "account_id", 60, False, "amount"),
    "f.out_sum_90m": WindowFeatureSpec("sum", _OUT_EVENTS, "account_id", 90, False, "amount"),
    "f.payers_60m": WindowFeatureSpec("distinct", _TRANSFER_ONLY, "counterparty.account_id", 60, False, "account_id"),
    "f.senders_15m": WindowFeatureSpec("distinct", _TRANSFER_ONLY, "counterparty.account_id", 15, True, "account_id"),
    "f.senders_to_cp_60m": WindowFeatureSpec("distinct", _TRANSFER_ONLY, "counterparty.account_id", 60, True, "account_id"),
    "f.small_card_10m": WindowFeatureSpec("count", _CARD_ONLY, "card_id", 10, False, extra_filter=_is_small_card),
    "f.tr_max_60m": WindowFeatureSpec("max", _TRANSFER_ONLY, "account_id", 60, False, "amount"),
}

LATEST_FEATURES: dict[str, LatestFeatureSpec] = {
    "f.last_memo": LatestFeatureSpec("field", _TRANSFER_ONLY, "account_id", "memo"),
    "f.last_out_memo": LatestFeatureSpec("field", frozenset({"TRANSFER", "MFS_CASHOUT"}), "account_id", "memo"),
    "f.last_reset_method": LatestFeatureSpec("field", frozenset({"PASSWORD_RESET"}), "customer.id", "method"),
    "f.new_device": LatestFeatureSpec("field", frozenset({"DEVICE_CHANGE"}), "customer.id", "new_device_id"),
    "f.mins_since_device_change": LatestFeatureSpec("mins_since", frozenset({"DEVICE_CHANGE"}), "customer.id"),
    "f.mins_since_fail": LatestFeatureSpec("mins_since", _LOGIN_ONLY, "customer.id", extra_filter=_is_failed_login),
    "f.mins_since_login": LatestFeatureSpec("mins_since", _LOGIN_ONLY, "customer.id", extra_filter=_is_success_login),
    "f.mins_since_out": LatestFeatureSpec("mins_since", _OUT_EVENTS, "account_id"),
    "f.mins_since_reset": LatestFeatureSpec("mins_since", frozenset({"PASSWORD_RESET"}), "customer.id"),
    "f.mins_since_sim_swap": LatestFeatureSpec("mins_since", frozenset({"SIM_SWAP"}), "customer.id"),
}

BUILTIN_FACTS: frozenset[str] = frozenset(
    {
        "account.balance",
        "txn.hour",
        "txn.geo_is_home",
        "txn.amount_pct_of_monthly_avg",
        "counterparty.is_new",
        "counterparty.first_seen_days",
        "counterparty.confirmed_fraud",
        "counterparty.mins_since_beneficiary_add",
    }
)


# ---------------------------------------------------------------------------
# Built-in fact & feature evaluation
# ---------------------------------------------------------------------------

def _compute_builtin(fact_name: str, event: dict[str, Any], session: SessionState) -> Any:
    ev_type = event.get("type")
    is_money_out = ev_type in MONEY_OUT_TYPES

    if fact_name == "account.balance":
        if not is_money_out:
            return None
        acc = session.accounts.get(event.get("account_id", ""))
        return acc.available_balance if acc else None

    if fact_name == "txn.hour":
        if not is_money_out:
            return None
        dt_dhaka = parse_iso_ts(event["ts"]).astimezone(DHAKA_TZ)
        return dt_dhaka.hour

    if fact_name == "txn.geo_is_home":
        if not is_money_out or "geo" not in event or event["geo"] is None:
            return None
        home_geo = _get_path(event, "customer.home_geo")
        if home_geo is None:
            return None
        return event["geo"] == home_geo

    if fact_name == "txn.amount_pct_of_monthly_avg":
        if not is_money_out:
            return None
        amt = event.get("amount")
        avg = _get_path(event, "customer.avg_monthly_out")
        if not is_strict_int(amt) or not is_strict_int(avg):
            return None
        return (amt * 100) // max(1, avg)

    if ev_type != "TRANSFER":
        return None

    if fact_name == "counterparty.is_new":
        cp = event.get("counterparty")
        if not isinstance(cp, dict) or "first_seen" not in cp:
            return None
        return cp["first_seen"] is None

    if fact_name == "counterparty.first_seen_days":
        first_seen = _get_path(event, "counterparty.first_seen")
        if not isinstance(first_seen, str):
            return None
        ev_date = parse_iso_ts(event["ts"]).astimezone(DHAKA_TZ).date()
        fs_date = date.fromisoformat(first_seen)
        return (ev_date - fs_date).days

    if fact_name == "counterparty.confirmed_fraud":
        cp_acc = _get_path(event, "counterparty.account_id")
        if cp_acc is None:
            return None
        return cp_acc in session.confirmed_fraud_payees

    if fact_name == "counterparty.mins_since_beneficiary_add":
        cust_id = _get_path(event, "customer.id")
        cp_acc = _get_path(event, "counterparty.account_id")
        if cust_id is None or cp_acc is None:
            return None
        cur_sec = int(parse_iso_ts(event["ts"]).timestamp())
        for entry in reversed(session.history):
            past = entry.event
            if (
                past.get("type") == "BENEFICIARY_ADD"
                and _get_path(past, "customer.id") == cust_id
                and _get_path(past, "beneficiary.account_id") == cp_acc
            ):
                return (cur_sec - entry.ts_sec) // 60
        return None

    return None


def _compute_window_feature(spec: WindowFeatureSpec, event: dict[str, Any], session: SessionState) -> Any:
    cur_key_val = _get_path(event, spec.key_path)
    if cur_key_val is None:
        return None
    cur_key = typed_key(cur_key_val)

    cur_sec = int(parse_iso_ts(event["ts"]).timestamp())
    min_sec = cur_sec - spec.window_minutes * 60

    matched_events: list[dict[str, Any]] = []
    # History is strictly ordered by seq (and ts is strictly increasing with seq)
    for entry in reversed(session.history):
        if entry.ts_sec < min_sec:
            break
        if entry.ts_sec > cur_sec:
            continue
        past = entry.event
        if past.get("type") not in spec.event_types:
            continue
        past_key_val = _get_path(past, spec.key_path)
        if past_key_val is None or typed_key(past_key_val) != cur_key:
            continue
        if spec.extra_filter is not None and not spec.extra_filter(past):
            continue
        matched_events.append(past)

    if spec.inclusive:
        if (
            event.get("type") in spec.event_types
            and (spec.extra_filter is None or spec.extra_filter(event))
        ):
            matched_events.append(event)

    if spec.kind == "count":
        return len(matched_events)

    if spec.kind == "sum":
        total = 0
        for ev in matched_events:
            val = _get_path(ev, spec.value_path or "amount")
            if is_strict_int(val):
                total += val
        return total

    if spec.kind == "max":
        vals = [
            _get_path(ev, spec.value_path or "amount")
            for ev in matched_events
        ]
        int_vals = [v for v in vals if is_strict_int(v)]
        return max(int_vals) if int_vals else None

    if spec.kind == "distinct":
        seen: set[tuple[str, Any]] = set()
        for ev in matched_events:
            val = _get_path(ev, spec.value_path or "")
            if val is not None:
                seen.add(typed_key(val))
        return len(seen)

    return None


def _compute_latest_feature(spec: LatestFeatureSpec, event: dict[str, Any], session: SessionState) -> Any:
    cur_key_val = _get_path(event, spec.key_path)
    if cur_key_val is None:
        return None
    cur_key = typed_key(cur_key_val)
    cur_sec = int(parse_iso_ts(event["ts"]).timestamp())

    for entry in reversed(session.history):
        past = entry.event
        if past.get("type") not in spec.event_types:
            continue
        past_key_val = _get_path(past, spec.key_path)
        if past_key_val is None or typed_key(past_key_val) != cur_key:
            continue
        if spec.extra_filter is not None and not spec.extra_filter(past):
            continue
        # Latest matching earlier event found!
        if spec.mode == "mins_since":
            return (cur_sec - entry.ts_sec) // 60
        if spec.mode == "field":
            return _get_path(past, spec.value_path or "")
    return None


def compute_fact(fact_name: str, event: dict[str, Any], session: SessionState) -> Any:
    if fact_name == "__unknown__":
        return None
    if fact_name.startswith("event."):
        return _get_path(event, fact_name[len("event.") :])
    if fact_name in BUILTIN_FACTS:
        return _compute_builtin(fact_name, event, session)
    if fact_name in WINDOW_FEATURES:
        return _compute_window_feature(WINDOW_FEATURES[fact_name], event, session)
    if fact_name in LATEST_FEATURES:
        return _compute_latest_feature(LATEST_FEATURES[fact_name], event, session)
    return None


def compute_facts_map(
    fact_names: Iterable[str], event: dict[str, Any], session: SessionState
) -> dict[str, Any]:
    """Compute non-event.*, non-unknown facts map for HTTP response."""
    result: dict[str, Any] = {}
    for name in sorted(set(fact_names)):
        if name.startswith("event.") or name == "__unknown__":
            continue
        if name in BUILTIN_FACTS or name in WINDOW_FEATURES or name in LATEST_FEATURES:
            result[name] = compute_fact(name, event, session)
    return result


# ---------------------------------------------------------------------------
# Condition AST Evaluator (Rule Language §1.3–1.4)
# ---------------------------------------------------------------------------

def _nfc_lower(s: str) -> str:
    return unicodedata.normalize("NFC", s).lower()


def _eval_leaf(
    leaf: ConditionLeaf,
    event: dict[str, Any],
    session: SessionState,
    fact_cache: dict[str, Any],
) -> bool:
    if leaf.fact not in fact_cache:
        fact_cache[leaf.fact] = compute_fact(leaf.fact, event, session)
    val = fact_cache[leaf.fact]

    op = leaf.op
    target = leaf.value

    if op == "is_missing":
        return val is None

    # For all operators except is_missing, missing/null fact is False (even neq / not_in!)
    if val is None:
        return False

    val_type = json_type_name(val)

    if op in ("eq", "neq"):
        target_type = json_type_name(target)
        if val_type != target_type:
            return False
        eq_res = val == target
        return eq_res if op == "eq" else not eq_res

    if op in ("gt", "gte", "lt", "lte"):
        if not is_strict_int(val) or not is_strict_int(target):
            return False
        if op == "gt":
            return val > target
        if op == "gte":
            return val >= target
        if op == "lt":
            return val < target
        return val <= target

    if op in ("in", "not_in"):
        if not isinstance(target, list):
            return False
        vk = typed_key(val)
        matched = any(typed_key(item) == vk for item in target)
        return matched if op == "in" else not matched

    if op == "contains_any":
        if not isinstance(val, str) or not isinstance(target, list):
            return False
        norm_val = _nfc_lower(val)
        for item in target:
            if isinstance(item, str) and _nfc_lower(item) in norm_val:
                return True
        return False

    return False


def eval_condition(
    node: ConditionNode,
    event: dict[str, Any],
    session: SessionState,
    fact_cache: dict[str, Any],
) -> bool:
    if isinstance(node, ConditionLeaf):
        return _eval_leaf(node, event, session, fact_cache)
    if isinstance(node, ConditionAll):
        return all(eval_condition(c, event, session, fact_cache) for c in node.children)
    if isinstance(node, ConditionAny):
        return any(eval_condition(c, event, session, fact_cache) for c in node.children)
    if isinstance(node, ConditionNot):
        return not eval_condition(node.child, event, session, fact_cache)
    return False
