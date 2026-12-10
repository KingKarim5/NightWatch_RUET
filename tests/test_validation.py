from app.validation import canonical_equal, parse_iso_ts, validate_event_schema


def _base_customer():
    return {
        "id": "C-1",
        "segment": "SALARIED",
        "age_band": "26-35",
        "account_age_days": 10,
        "last_active_days": 0,
        "avg_monthly_out": 0,
        "home_geo": "Dhaka",
    }


def test_valid_transfer_and_optional_memo_and_extra_fields():
    ev = {
        "session_id": "S-1",
        "seq": 2,
        "type": "TRANSFER",
        "ts": "2026-12-10T23:20:00+06:00",
        "received_at": "2026-12-10T23:20:03+06:00",
        "customer": _base_customer(),
        "account_id": "A-1",
        "amount": 500,
        "rail": "NPSB",
        "device_id": "D-1",
        "geo": "Dhaka",
        "counterparty": {
            "account_id": "X-1",
            "bank": "EBL",
            "name": "Bob",
            "first_seen": None,
        },
        "extra_ignored": 123,
    }
    assert validate_event_schema(ev) is None
    ev_with_empty_memo = dict(ev, memo="")
    assert validate_event_schema(ev_with_empty_memo) is None


def test_missing_vs_invalid_fields_and_unknown_type():
    assert validate_event_schema(
        {
            "session_id": "S-1",
            "seq": 1,
            "type": "BOGUS",
            "ts": "2026-12-10T22:00:00+06:00",
            "received_at": "2026-12-10T22:00:00+06:00",
        }
    ) == ("UNKNOWN_TYPE", 400)

    # bool is NOT valid integer for seq or amount
    assert validate_event_schema(
        {
            "session_id": "S-1",
            "seq": True,
            "type": "SESSION_END",
            "ts": "2026-12-10T22:00:00+06:00",
            "received_at": "2026-12-10T22:00:00+06:00",
        }
    ) == ("INVALID_FIELD", 400)

    # SESSION_START with seq != 1 -> INVALID_FIELD
    assert validate_event_schema(
        {
            "session_id": "S-1",
            "seq": 2,
            "type": "SESSION_START",
            "ts": "2026-12-10T22:00:00+06:00",
            "received_at": "2026-12-10T22:00:00+06:00",
            "config": {
                "night_start": "2026-12-10T22:00:00+06:00",
                "night_end": "2026-12-11T04:00:00+06:00",
                "hold_capacity_per_hour": 1,
                "gap_timeout_ms": 1500,
                "accounts": [],
                "rules": {
                    "version": "R-1",
                    "default": {"decision": "APPROVE", "reason": "NONE"},
                    "rules": [],
                },
            },
        }
    ) == ("INVALID_FIELD", 400)

    # counterparty.first_seen key absent -> MISSING_FIELD
    assert validate_event_schema(
        {
            "session_id": "S-1",
            "seq": 2,
            "type": "TRANSFER",
            "ts": "2026-12-10T23:20:00+06:00",
            "received_at": "2026-12-10T23:20:03+06:00",
            "customer": _base_customer(),
            "account_id": "A-1",
            "amount": 500,
            "rail": "NPSB",
            "device_id": "D-1",
            "geo": "Dhaka",
            "counterparty": {"account_id": "X-1", "bank": "EBL", "name": "Bob"},
        }
    ) == ("MISSING_FIELD", 400)

    # Non-positive amount -> INVALID_FIELD
    assert validate_event_schema(
        {
            "session_id": "S-1",
            "seq": 2,
            "type": "BILL_PAY",
            "ts": "2026-12-10T23:20:00+06:00",
            "received_at": "2026-12-10T23:20:03+06:00",
            "customer": _base_customer(),
            "account_id": "A-1",
            "amount": 0,
            "biller_category": "ELECTRICITY",
        }
    ) == ("INVALID_FIELD", 400)

    # Missing required field -> MISSING_FIELD
    assert validate_event_schema(
        {
            "session_id": "S-1",
            "seq": 2,
            "type": "LOGIN",
            "ts": "2026-12-10T23:20:00+06:00",
            "received_at": "2026-12-10T23:20:03+06:00",
            "customer": _base_customer(),
            "device_id": "D-1",
            "geo": "Dhaka",
        }
    ) == ("MISSING_FIELD", 400)


def test_timestamp_parsing_and_received_at_order():
    dt = parse_iso_ts("2026-12-10T23:20:00+06:00")
    assert dt.hour == 23
    assert validate_event_schema(
        {
            "session_id": "S-1",
            "seq": 2,
            "type": "SESSION_END",
            "ts": "2026-12-10T23:20:05+06:00",
            "received_at": "2026-12-10T23:20:00+06:00",
        }
    ) == ("INVALID_FIELD", 400)


def test_canonical_equal_strict_bool_vs_int():
    assert canonical_equal({"a": 1, "b": [2, "x"]}, {"b": [2, "x"], "a": 1}) is True
    assert canonical_equal({"a": True}, {"a": 1}) is False
    assert canonical_equal({"a": False}, {"a": 0}) is False
