from __future__ import annotations

import re
from datetime import date, datetime
from typing import Any

from app.models import (
    AGE_BANDS,
    ENTRY_MODES,
    EVENT_TYPES,
    RAILS,
    SEGMENTS,
    VERDICTS,
    typed_key,
)

# The spec fixes Bangladesh time: whole seconds with an explicit +06:00 offset.
_TS_RE = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}\+06:00$")
_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")

_TYPE_REQUIRED_FIELDS: dict[str, tuple[str, ...]] = {
    "ANALYST_VERDICT": ("ref_seq", "verdict"),
    "BENEFICIARY_ADD": ("customer", "beneficiary"),
    "BILL_PAY": ("customer", "account_id", "amount", "biller_category"),
    "CARD_TXN": ("customer", "account_id", "amount", "card_id", "merchant", "entry_mode"),
    "DEVICE_CHANGE": ("customer", "old_device_id", "new_device_id"),
    "LOGIN": ("customer", "device_id", "geo", "success"),
    "MFS_CASHOUT": ("customer", "account_id", "amount", "agent_id", "geo"),
    "PASSWORD_RESET": ("customer", "device_id", "method"),
    "REMITTANCE_IN": ("customer", "account_id", "amount", "source_country"),
    "RULES_UPDATE": ("rules",),
    "SALARY_CREDIT": ("customer", "account_id", "amount", "source"),
    "SESSION_END": (),
    "SESSION_START": ("config",),
    "SIM_SWAP": ("customer",),
    "TRANSFER": ("customer", "account_id", "amount", "rail", "device_id", "geo", "counterparty"),
}


def is_strict_int(val: Any) -> bool:
    return isinstance(val, int) and not isinstance(val, bool)


def parse_iso_ts(ts_str: Any) -> datetime:
    if not isinstance(ts_str, str) or not _TS_RE.match(ts_str):
        raise ValueError("Malformed timestamp")
    normalized = ts_str[:-1] + "+00:00" if ts_str.endswith("Z") else ts_str
    return datetime.fromisoformat(normalized)


def parse_iso_date(date_str: Any) -> date:
    if not isinstance(date_str, str) or not _DATE_RE.match(date_str):
        raise ValueError("Malformed date")
    return date.fromisoformat(date_str)


def canonical_equal(a: Any, b: Any) -> bool:
    """Deep JSON equality distinguishing bool from int and ignoring dict key order."""
    return typed_key(a) == typed_key(b)


def canonical_event_equal(a: Any, b: Any) -> bool:
    """Payload equality for duplicate detection.

    received_at is the network's arrival stamp: §7.2 says no rule and no pipeline
    step uses it, so a re-stamped duplicate is still the same delivery. Every other
    field, including ts, must match exactly (and bool is not int).
    """
    if isinstance(a, dict) and isinstance(b, dict):
        a = {k: v for k, v in a.items() if k != "received_at"}
        b = {k: v for k, v in b.items() if k != "received_at"}
    return canonical_equal(a, b)


def _check_required_keys(obj: dict[str, Any], keys: tuple[str, ...]) -> tuple[str, int] | None:
    for k in keys:
        if k not in obj or obj[k] is None:
            return ("MISSING_FIELD", 400)
    return None


def _check_non_empty_str(val: Any) -> bool:
    return isinstance(val, str) and len(val) > 0


def _validate_customer(cust: Any) -> tuple[str, int] | None:
    if not isinstance(cust, dict):
        return ("INVALID_FIELD", 400)
    req = ("id", "segment", "age_band", "account_age_days", "last_active_days", "avg_monthly_out", "home_geo")
    err = _check_required_keys(cust, req)
    if err:
        return err
    if not _check_non_empty_str(cust["id"]):
        return ("INVALID_FIELD", 400)
    if not isinstance(cust["segment"], str) or cust["segment"] not in SEGMENTS:
        return ("INVALID_FIELD", 400)
    if not isinstance(cust["age_band"], str) or cust["age_band"] not in AGE_BANDS:
        return ("INVALID_FIELD", 400)
    for int_field in ("account_age_days", "last_active_days", "avg_monthly_out"):
        if not is_strict_int(cust[int_field]) or cust[int_field] < 0:
            return ("INVALID_FIELD", 400)
    if not isinstance(cust["home_geo"], str):
        return ("INVALID_FIELD", 400)
    return None


def _validate_counterparty(cp: Any) -> tuple[str, int] | None:
    if not isinstance(cp, dict):
        return ("INVALID_FIELD", 400)
    err = _check_required_keys(cp, ("account_id", "bank", "name"))
    if err:
        return err
    # first_seen key is required, though its value may be null
    if "first_seen" not in cp:
        return ("MISSING_FIELD", 400)
    if not _check_non_empty_str(cp["account_id"]):
        return ("INVALID_FIELD", 400)
    if not isinstance(cp["bank"], str) or not isinstance(cp["name"], str):
        return ("INVALID_FIELD", 400)
    if cp["first_seen"] is not None:
        try:
            parse_iso_date(cp["first_seen"])
        except ValueError:
            return ("INVALID_FIELD", 400)
    return None


def _validate_beneficiary(ben: Any) -> tuple[str, int] | None:
    if not isinstance(ben, dict):
        return ("INVALID_FIELD", 400)
    err = _check_required_keys(ben, ("account_id", "bank", "name"))
    if err:
        return err
    if not _check_non_empty_str(ben["account_id"]):
        return ("INVALID_FIELD", 400)
    if not isinstance(ben["bank"], str) or not isinstance(ben["name"], str):
        return ("INVALID_FIELD", 400)
    return None


def _validate_merchant(merch: Any) -> tuple[str, int] | None:
    if not isinstance(merch, dict):
        return ("INVALID_FIELD", 400)
    err = _check_required_keys(merch, ("id", "category", "country"))
    if err:
        return err
    if not _check_non_empty_str(merch["id"]):
        return ("INVALID_FIELD", 400)
    if not isinstance(merch["category"], str) or not isinstance(merch["country"], str):
        return ("INVALID_FIELD", 400)
    return None


def _validate_config(cfg: Any) -> tuple[str, int] | None:
    if not isinstance(cfg, dict):
        return ("INVALID_FIELD", 400)
    err = _check_required_keys(
        cfg,
        ("night_start", "night_end", "hold_capacity_per_hour", "gap_timeout_ms", "accounts", "rules"),
    )
    if err:
        return err
    try:
        parse_iso_ts(cfg["night_start"])
        parse_iso_ts(cfg["night_end"])
    except ValueError:
        return ("INVALID_FIELD", 400)
    if not is_strict_int(cfg["hold_capacity_per_hour"]) or cfg["hold_capacity_per_hour"] < 0:
        return ("INVALID_FIELD", 400)
    if not is_strict_int(cfg["gap_timeout_ms"]) or cfg["gap_timeout_ms"] < 0:
        return ("INVALID_FIELD", 400)
    if not isinstance(cfg["accounts"], list):
        return ("INVALID_FIELD", 400)
    for acc in cfg["accounts"]:
        if not isinstance(acc, dict):
            return ("INVALID_FIELD", 400)
        acc_err = _check_required_keys(acc, ("account_id", "customer_id", "balance"))
        if acc_err:
            return acc_err
        if not _check_non_empty_str(acc["account_id"]) or not _check_non_empty_str(acc["customer_id"]):
            return ("INVALID_FIELD", 400)
        if not is_strict_int(acc["balance"]) or acc["balance"] < 0:
            return ("INVALID_FIELD", 400)
    if not isinstance(cfg["rules"], dict):
        return ("INVALID_FIELD", 400)
    return None


def validate_event_schema(event: dict[str, Any]) -> tuple[str, int] | None:
    """Validate envelope and type-specific schema. Returns (error_code, 400) or None."""
    env_err = _check_required_keys(event, ("session_id", "seq", "type", "ts", "received_at"))
    if env_err:
        return env_err

    if not isinstance(event["type"], str):
        return ("INVALID_FIELD", 400)
    ev_type = event["type"]
    if ev_type not in EVENT_TYPES:
        return ("UNKNOWN_TYPE", 400)

    if not _check_non_empty_str(event["session_id"]):
        return ("INVALID_FIELD", 400)
    if not is_strict_int(event["seq"]) or event["seq"] < 1:
        return ("INVALID_FIELD", 400)

    try:
        ts_dt = parse_iso_ts(event["ts"])
        rec_dt = parse_iso_ts(event["received_at"])
    except ValueError:
        return ("INVALID_FIELD", 400)
    if rec_dt < ts_dt:
        return ("INVALID_FIELD", 400)

    req_fields = _TYPE_REQUIRED_FIELDS[ev_type]
    req_err = _check_required_keys(event, req_fields)
    if req_err:
        return req_err

    if "customer" in req_fields:
        cust_err = _validate_customer(event["customer"])
        if cust_err:
            return cust_err

    if "account_id" in req_fields and not _check_non_empty_str(event["account_id"]):
        return ("INVALID_FIELD", 400)

    if "amount" in req_fields:
        if not is_strict_int(event["amount"]) or event["amount"] <= 0:
            return ("INVALID_FIELD", 400)

    if ev_type == "SESSION_START":
        if event["seq"] != 1:
            return ("INVALID_FIELD", 400)
        return _validate_config(event["config"])

    if ev_type == "RULES_UPDATE":
        if not isinstance(event["rules"], dict):
            return ("INVALID_FIELD", 400)
        return None

    if ev_type == "ANALYST_VERDICT":
        if not is_strict_int(event["ref_seq"]) or event["ref_seq"] < 1:
            return ("INVALID_FIELD", 400)
        if not isinstance(event["verdict"], str) or event["verdict"] not in VERDICTS:
            return ("INVALID_FIELD", 400)
        return None

    if ev_type == "LOGIN":
        if not _check_non_empty_str(event["device_id"]) or not isinstance(event["geo"], str):
            return ("INVALID_FIELD", 400)
        if not isinstance(event["success"], bool):
            return ("INVALID_FIELD", 400)
        return None

    if ev_type == "DEVICE_CHANGE":
        if not _check_non_empty_str(event["old_device_id"]) or not _check_non_empty_str(event["new_device_id"]):
            return ("INVALID_FIELD", 400)
        return None

    if ev_type == "PASSWORD_RESET":
        if not _check_non_empty_str(event["device_id"]) or not isinstance(event["method"], str):
            return ("INVALID_FIELD", 400)
        return None

    if ev_type == "BENEFICIARY_ADD":
        return _validate_beneficiary(event["beneficiary"])

    if ev_type == "SALARY_CREDIT":
        if not isinstance(event["source"], str):
            return ("INVALID_FIELD", 400)
        return None

    if ev_type == "REMITTANCE_IN":
        if not isinstance(event["source_country"], str):
            return ("INVALID_FIELD", 400)
        return None

    if ev_type == "BILL_PAY":
        if not isinstance(event["biller_category"], str):
            return ("INVALID_FIELD", 400)
        return None

    if ev_type == "CARD_TXN":
        if not _check_non_empty_str(event["card_id"]):
            return ("INVALID_FIELD", 400)
        if not isinstance(event["entry_mode"], str) or event["entry_mode"] not in ENTRY_MODES:
            return ("INVALID_FIELD", 400)
        return _validate_merchant(event["merchant"])

    if ev_type == "MFS_CASHOUT":
        if not _check_non_empty_str(event["agent_id"]) or not isinstance(event["geo"], str):
            return ("INVALID_FIELD", 400)
        if "memo" in event and event["memo"] is not None and not isinstance(event["memo"], str):
            return ("INVALID_FIELD", 400)
        return None

    if ev_type == "TRANSFER":
        if not isinstance(event["rail"], str) or event["rail"] not in RAILS:
            return ("INVALID_FIELD", 400)
        if not _check_non_empty_str(event["device_id"]) or not isinstance(event["geo"], str):
            return ("INVALID_FIELD", 400)
        if "memo" in event and event["memo"] is not None and not isinstance(event["memo"], str):
            return ("INVALID_FIELD", 400)
        return _validate_counterparty(event["counterparty"])

    return None
