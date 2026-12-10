"""Fact resolution (event fields, built-ins, features) and condition evaluation.

Semantics follow Rule Language sections 1.3-1.6 exactly:
  * missing / null facts make every operator false except is_missing;
  * types are strict (booleans are not numbers);
  * features see the whole night's history (valid, non-duplicate, processed events).
"""
from __future__ import annotations

import unicodedata
from datetime import date, datetime
from typing import Any

from .keywords import BUILTINS, FEATURES, FILTERS, MONEY_OUT, Feature, is_defined


class _Missing:
    __slots__ = ()

    def __repr__(self) -> str:  # pragma: no cover
        return "MISSING"

    def __bool__(self) -> bool:
        return False


MISSING = _Missing()


def parse_ts(s: str) -> datetime:
    return datetime.fromisoformat(s)


def ts_seconds(s: str) -> int:
    return int(parse_ts(s).timestamp())


def get_path(obj: Any, path: str) -> Any:
    """Dotted-path lookup. Absent or null -> MISSING. Arrays cannot be addressed."""
    cur = obj
    for part in path.split("."):
        if not isinstance(cur, dict) or part not in cur:
            return MISSING
        cur = cur[part]
        if cur is None:
            return MISSING
    return cur


def _same(a: Any, b: Any) -> bool:
    """Equality where values of different JSON types differ (True != 1)."""
    return type(a) is type(b) and a == b


def _tkey(v: Any) -> tuple:
    return (type(v).__name__, v if not isinstance(v, (dict, list)) else repr(v))


# --------------------------------------------------------------------------- features

def compute_feature(spec: Feature, ev: dict, history: list[dict]) -> Any:
    keyval = get_path(ev, spec.key)
    if keyval is MISSING:
        return MISSING
    t = ev["_t"]
    flt = FILTERS[spec.filter] if spec.filter else None

    def qualifies(e: dict) -> bool:
        if e["type"] not in spec.types:
            return False
        kv = get_path(e, spec.key)
        if kv is MISSING or not _same(kv, keyval):
            return False
        return flt(e) if flt else True

    if spec.kind in ("since", "last"):
        for e in reversed(history):
            if qualifies(e):
                if spec.kind == "since":
                    return (t - e["_t"]) // 60
                return get_path(e, spec.field)
        return MISSING

    lo = t - spec.window * 60
    pool = [e for e in history if lo <= e["_t"] <= t and qualifies(e)]
    if spec.include_current and qualifies(ev):
        pool.append(ev)

    if spec.kind == "count":
        return len(pool)
    if spec.kind == "sum":
        total = 0
        for e in pool:
            a = get_path(e, spec.field)
            if type(a) is int:
                total += a
        return total
    if spec.kind == "max":
        vals = [get_path(e, spec.field) for e in pool]
        vals = [v for v in vals if type(v) is int]
        return max(vals) if vals else MISSING
    if spec.kind == "distinct":
        seen = set()
        for e in pool:
            v = get_path(e, spec.field)
            if v is not MISSING:
                seen.add(_tkey(v))
        return len(seen)
    raise ValueError(spec.kind)


# --------------------------------------------------------------------------- context

class FactContext:
    """Resolves any fact keyword for one event that reached the rule engine."""

    def __init__(self, ev: dict, history: list[dict], balance_before: int | None,
                 confirmed_payees: set, ):
        self.ev = ev
        self.history = history
        self.balance_before = balance_before
        self.confirmed_payees = confirmed_payees
        self._cache: dict[str, Any] = {}

    def get(self, fact: str) -> Any:
        if fact in self._cache:
            return self._cache[fact]
        v = self._resolve(fact)
        self._cache[fact] = v
        return v

    def _resolve(self, fact: str) -> Any:
        if not isinstance(fact, str) or not is_defined(fact):
            return MISSING
        ev = self.ev
        if fact.startswith("event."):
            return get_path(ev, fact[6:])
        if fact in FEATURES:
            return compute_feature(FEATURES[fact], ev, self.history)
        typ = ev.get("type")
        out = typ in MONEY_OUT
        is_tr = typ == "TRANSFER"
        if fact == "account.balance":
            return self.balance_before if out and self.balance_before is not None else MISSING
        if fact == "txn.hour":
            return parse_ts(ev["ts"]).hour if out else MISSING
        if fact == "txn.geo_is_home":
            geo = get_path(ev, "geo")
            home = get_path(ev, "customer.home_geo")
            if not out or geo is MISSING or home is MISSING:
                return MISSING
            return geo == home
        if fact == "txn.amount_pct_of_monthly_avg":
            amt = ev.get("amount")
            avg = get_path(ev, "customer.avg_monthly_out")
            if not out or type(amt) is not int or type(avg) is not int:
                return MISSING
            return (amt * 100) // max(1, avg)
        if not is_tr:
            return MISSING
        cp = ev.get("counterparty") or {}
        if fact == "counterparty.is_new":
            return cp.get("first_seen") is None
        if fact == "counterparty.first_seen_days":
            fs = cp.get("first_seen")
            if fs is None:
                return MISSING
            return (parse_ts(ev["ts"]).date() - date.fromisoformat(fs)).days
        if fact == "counterparty.confirmed_fraud":
            return cp.get("account_id") in self.confirmed_payees
        if fact == "counterparty.mins_since_beneficiary_add":
            payee = cp.get("account_id")
            cust = get_path(ev, "customer.id")
            for e in reversed(self.history):
                if (e["type"] == "BENEFICIARY_ADD"
                        and _same(get_path(e, "customer.id"), cust)
                        and _same(get_path(e, "beneficiary.account_id"), payee)):
                    return (ev["_t"] - e["_t"]) // 60
            return MISSING
        return MISSING


# --------------------------------------------------------------------------- evaluation

def _nfc_lower(s: str) -> str:
    return unicodedata.normalize("NFC", s).lower()


def _is_num(v: Any) -> bool:
    return type(v) is int


def eval_leaf(fact_val: Any, op: str, value: Any) -> bool:
    if op == "is_missing":
        return fact_val is MISSING or fact_val is None
    if fact_val is MISSING or fact_val is None:
        return False
    if op == "eq":
        return _same(fact_val, value)
    if op == "neq":
        return type(fact_val) is type(value) and fact_val != value
    if op in ("gt", "gte", "lt", "lte"):
        if not (_is_num(fact_val) and _is_num(value)):
            return False
        if op == "gt":
            return fact_val > value
        if op == "gte":
            return fact_val >= value
        if op == "lt":
            return fact_val < value
        return fact_val <= value
    if op in ("in", "not_in"):
        if not isinstance(value, list):
            return False
        hit = any(_same(fact_val, x) for x in value)
        return hit if op == "in" else not hit
    if op == "contains_any":
        if not isinstance(fact_val, str) or not isinstance(value, list):
            return False
        hay = _nfc_lower(fact_val)
        for x in value:
            if isinstance(x, str) and _nfc_lower(x) in hay:
                return True
        return False
    return False


def eval_cond(cond: Any, ctx: FactContext) -> bool:
    if not isinstance(cond, dict):
        return False
    if "all" in cond:
        return all(eval_cond(c, ctx) for c in cond["all"])
    if "any" in cond:
        return any(eval_cond(c, ctx) for c in cond["any"])
    if "not" in cond:
        return not eval_cond(cond["not"], ctx)
    if "fact" in cond:
        return eval_leaf(ctx.get(cond["fact"]), cond.get("op"), cond.get("value"))
    if cond.get("const") is True:
        return True
    return False


def cond_facts(cond: Any, out: list[str]) -> None:
    """Collect fact keywords read by a condition, in reading order."""
    if not isinstance(cond, dict):
        return
    for k in ("all", "any"):
        if k in cond:
            for c in cond[k]:
                cond_facts(c, out)
            return
    if "not" in cond:
        cond_facts(cond["not"], out)
        return
    f = cond.get("fact")
    if isinstance(f, str) and f not in out:
        out.append(f)


__all__ = ["MISSING", "FactContext", "eval_cond", "cond_facts", "get_path", "ts_seconds", "BUILTINS"]
