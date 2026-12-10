"""Request validation -> (status, error code) per Problem Statement section 8.4.

Each invalid test event has exactly one problem, so the order of checks only
matters for being deterministic. Stateless checks live here; the session-aware
ones (UNKNOWN_SESSION, UNKNOWN_ACCOUNT) live in the engine.
"""
from __future__ import annotations

import re
from datetime import date, datetime
from typing import Any

from .keywords import ENUMS, EVENT_TYPES

TS_RE = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}\+06:00$")
DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")


class Invalid(Exception):
    def __init__(self, code: str, status: int = 400):
        super().__init__(code)
        self.code = code
        self.status = status


def _ts_ok(v: Any) -> bool:
    if not isinstance(v, str) or not TS_RE.match(v):
        return False
    try:
        datetime.fromisoformat(v)
        return True
    except ValueError:
        return False


def _date_ok(v: Any) -> bool:
    if not isinstance(v, str) or not DATE_RE.match(v):
        return False
    try:
        date.fromisoformat(v)
        return True
    except ValueError:
        return False


# Field kinds
STR, INT, NNINT, POSINT, BOOL, TS, OBJ, ARR = "str", "int", "nnint", "posint", "bool", "ts", "obj", "arr"


def _check(obj: dict, name: str, kind: Any, *, nullable: bool = False, optional: bool = False) -> Any:
    if name not in obj:
        if optional:
            return None
        raise Invalid("MISSING_FIELD")
    v = obj[name]
    if v is None:
        if nullable or optional:
            return None
        raise Invalid("MISSING_FIELD")
    if isinstance(kind, tuple):  # enum
        if not isinstance(v, str) or v not in kind:
            raise Invalid("INVALID_FIELD")
        return v
    ok = {
        STR: lambda x: isinstance(x, str),
        INT: lambda x: type(x) is int,
        NNINT: lambda x: type(x) is int and x >= 0,
        POSINT: lambda x: type(x) is int and x > 0,
        BOOL: lambda x: type(x) is bool,
        TS: _ts_ok,
        OBJ: lambda x: isinstance(x, dict),
        ARR: lambda x: isinstance(x, list),
        "date": _date_ok,
    }[kind](v)
    if not ok:
        raise Invalid("INVALID_FIELD")
    return v


def _customer(ev: dict) -> None:
    c = _check(ev, "customer", OBJ)
    _check(c, "id", STR)
    _check(c, "segment", ENUMS["segment"])
    _check(c, "age_band", ENUMS["age_band"])
    _check(c, "account_age_days", NNINT)
    _check(c, "last_active_days", NNINT)
    _check(c, "avg_monthly_out", NNINT)
    _check(c, "home_geo", STR)


def _money(ev: dict) -> None:
    _customer(ev)
    _check(ev, "account_id", STR)
    _check(ev, "amount", POSINT)


def _ruleset(rs: Any) -> None:
    if not isinstance(rs, dict):
        raise Invalid("INVALID_FIELD")
    if "rules" not in rs or rs["rules"] is None:
        raise Invalid("MISSING_FIELD")
    if not isinstance(rs["rules"], list):
        raise Invalid("INVALID_FIELD")


def validate_event(ev: Any) -> None:
    """Raise Invalid for any stateless problem. ev is the parsed JSON body."""
    if not isinstance(ev, dict):
        raise Invalid("MALFORMED_JSON")
    _check(ev, "session_id", STR)
    seq = _check(ev, "seq", INT)
    if seq < 1:
        raise Invalid("INVALID_FIELD")
    typ = _check(ev, "type", STR)
    if typ not in EVENT_TYPES:
        raise Invalid("UNKNOWN_TYPE")
    _check(ev, "ts", TS)
    _check(ev, "received_at", TS)
    if ev["received_at"] < ev["ts"]:  # same fixed offset -> lexical order is time order
        raise Invalid("INVALID_FIELD")

    if typ == "SESSION_START":
        cfg = _check(ev, "config", OBJ)
        _check(cfg, "night_start", TS)
        _check(cfg, "night_end", TS)
        _check(cfg, "hold_capacity_per_hour", NNINT)
        _check(cfg, "gap_timeout_ms", NNINT)
        accts = _check(cfg, "accounts", ARR)
        for a in accts:
            if not isinstance(a, dict):
                raise Invalid("INVALID_FIELD")
            _check(a, "account_id", STR)
            _check(a, "customer_id", STR)
            _check(a, "balance", INT)
        rs = _check(cfg, "rules", OBJ)
        _ruleset(rs)
    elif typ == "RULES_UPDATE":
        _ruleset(_check(ev, "rules", OBJ))
    elif typ == "SESSION_END":
        pass
    elif typ == "ANALYST_VERDICT":
        r = _check(ev, "ref_seq", INT)
        if r < 1:
            raise Invalid("INVALID_FIELD")
        _check(ev, "verdict", ENUMS["verdict"])
    elif typ == "BENEFICIARY_ADD":
        _customer(ev)
        b = _check(ev, "beneficiary", OBJ)
        _check(b, "account_id", STR)
        _check(b, "bank", STR)
        _check(b, "name", STR)
    elif typ == "BILL_PAY":
        _money(ev)
        _check(ev, "biller_category", STR)
    elif typ == "CARD_TXN":
        _money(ev)
        _check(ev, "card_id", STR)
        m = _check(ev, "merchant", OBJ)
        _check(m, "id", STR)
        _check(m, "category", STR)
        _check(m, "country", STR)
        _check(ev, "entry_mode", ENUMS["entry_mode"])
    elif typ == "DEVICE_CHANGE":
        _customer(ev)
        _check(ev, "old_device_id", STR)
        _check(ev, "new_device_id", STR)
    elif typ == "LOGIN":
        _customer(ev)
        _check(ev, "device_id", STR)
        _check(ev, "geo", STR)
        _check(ev, "success", BOOL)
    elif typ == "MFS_CASHOUT":
        _money(ev)
        _check(ev, "agent_id", STR)
        _check(ev, "geo", STR)
        _check(ev, "memo", STR, optional=True)
    elif typ == "PASSWORD_RESET":
        _customer(ev)
        _check(ev, "device_id", STR)
        _check(ev, "method", STR)
    elif typ == "REMITTANCE_IN":
        _money(ev)
        _check(ev, "source_country", STR)
    elif typ == "SALARY_CREDIT":
        _money(ev)
        _check(ev, "source", STR)
    elif typ == "SIM_SWAP":
        _customer(ev)
    elif typ == "TRANSFER":
        _money(ev)
        _check(ev, "rail", ENUMS["rail"])
        _check(ev, "device_id", STR)
        _check(ev, "geo", STR)
        cp = _check(ev, "counterparty", OBJ)
        _check(cp, "account_id", STR)
        _check(cp, "bank", STR)
        _check(cp, "name", STR)
        if "first_seen" not in cp:
            raise Invalid("MISSING_FIELD")
        if cp["first_seen"] is not None and not _date_ok(cp["first_seen"]):
            raise Invalid("INVALID_FIELD")
        _check(ev, "memo", STR, optional=True)
