"""Exhaustive request-validation and HTTP-contract probes for POST /decide.

References are to the Night Watch problem statement (PS) and rule language
(RL) specifications:

  PS 7.1-7.7  request schema, envelope, event types, blocks, session config
  PS 8.2      response bodies for money / non-money events
  PS 8.4      error responses: MALFORMED_JSON, MISSING_FIELD, INVALID_FIELD,
              UNKNOWN_TYPE, UNKNOWN_SESSION, UNKNOWN_ACCOUNT, PAYLOAD_MISMATCH,
              STALE_SEQ (400/409) and COMPILATION_FAILED (422)
  RL 1.8      a failed ruleset takes its seq's turn, is repeatable on duplicate,
              and keeps the previous ruleset (SESSION_START falls back to default)

The file is additive only: no app code or existing test is modified.
"""

from __future__ import annotations

import itertools
from typing import Any

import pytest
from fastapi.testclient import TestClient

from app.main import app
from app.validation import validate_event_schema

# ---------------------------------------------------------------------------
# Fixtures / helpers
# ---------------------------------------------------------------------------

ACK_BODY: dict[str, Any] = {
    "decision": "ACK",
    "reason_codes": ["NONE"],
    "matched_rules": [],
    "actions": [],
}

TS = "2026-12-10T22:10:00+06:00"
NIGHT_START = "2026-12-10T22:00:00+06:00"
NIGHT_END = "2026-12-11T04:00:00+06:00"

CUSTOMER: dict[str, Any] = {
    "id": "C-113",
    "segment": "SALARIED",
    "age_band": "26-35",
    "account_age_days": 1460,
    "last_active_days": 1,
    "avg_monthly_out": 30000,
    "home_geo": "Rajshahi",
}

_sids = itertools.count(1)


def fresh_sid() -> str:
    """A session id that no other test has ever started."""
    return f"AGT-{next(_sids):05d}"


@pytest.fixture(scope="session")
def client() -> Any:
    # A single TestClient portal keeps every request on one event loop, which
    # mirrors the deployed single-worker service and avoids cross-loop locks.
    with TestClient(app) as test_client:
        yield test_client


def customer(**overrides: Any) -> dict[str, Any]:
    block = dict(CUSTOMER)
    block.update(overrides)
    return block


def ruleset(**overrides: Any) -> dict[str, Any]:
    value: dict[str, Any] = {
        "version": "R-OK",
        "default": {"decision": "APPROVE", "reason": "NONE"},
        "rules": [],
    }
    value.update(overrides)
    return value


def config(**overrides: Any) -> dict[str, Any]:
    value: dict[str, Any] = {
        "night_start": NIGHT_START,
        "night_end": NIGHT_END,
        "hold_capacity_per_hour": 5,
        "gap_timeout_ms": 1500,
        "accounts": [
            {"account_id": "A-113", "customer_id": "C-113", "balance": 100000},
            {"account_id": "A-114", "customer_id": "C-114", "balance": 50000},
        ],
        "rules": ruleset(),
    }
    value.update(overrides)
    return value


def event(
    sid: str,
    seq: int,
    ev_type: str,
    *,
    ts: str = TS,
    received_at: str | None = None,
    **fields: Any,
) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "session_id": sid,
        "seq": seq,
        "type": ev_type,
        "ts": ts,
        "received_at": ts if received_at is None else received_at,
    }
    payload.update(fields)
    return payload


def valid_event(sid: str, seq: int, ev_type: str) -> dict[str, Any]:
    """A minimal-but-complete valid event of `ev_type`.

    SESSION_START must be called with seq=1.
    """
    payload = event(sid, seq, ev_type)
    if ev_type == "ANALYST_VERDICT":
        payload.update(ref_seq=1, verdict="LEGIT")
    elif ev_type == "BENEFICIARY_ADD":
        payload.update(
            customer=customer(),
            beneficiary={"account_id": "A-114", "bank": "EBL", "name": "New Payee"},
        )
    elif ev_type == "BILL_PAY":
        payload.update(
            customer=customer(),
            account_id="A-113",
            amount=500,
            biller_category="ELECTRICITY",
        )
    elif ev_type == "CARD_TXN":
        payload.update(
            customer=customer(),
            account_id="A-113",
            amount=500,
            card_id="CARD-1",
            merchant={"id": "M-1", "category": "GROCERY", "country": "BD"},
            entry_mode="POS",
        )
    elif ev_type == "DEVICE_CHANGE":
        payload.update(customer=customer(), old_device_id="D-OLD", new_device_id="D-NEW")
    elif ev_type == "LOGIN":
        payload.update(customer=customer(), device_id="D-1", geo="Dhaka", success=True)
    elif ev_type == "MFS_CASHOUT":
        payload.update(
            customer=customer(), account_id="A-113", amount=500, agent_id="AG-1", geo="Dhaka"
        )
    elif ev_type == "PASSWORD_RESET":
        payload.update(customer=customer(), device_id="D-1", method="SMS_OTP")
    elif ev_type == "REMITTANCE_IN":
        payload.update(
            customer=customer(), account_id="A-113", amount=500, source_country="UAE"
        )
    elif ev_type == "RULES_UPDATE":
        payload.update(rules=ruleset())
    elif ev_type == "SALARY_CREDIT":
        payload.update(customer=customer(), account_id="A-113", amount=500, source="ACME")
    elif ev_type == "SESSION_END":
        pass
    elif ev_type == "SESSION_START":
        payload.update(config=config())
    elif ev_type == "SIM_SWAP":
        payload.update(customer=customer())
    elif ev_type == "TRANSFER":
        payload.update(
            customer=customer(),
            account_id="A-113",
            amount=500,
            rail="NPSB",
            device_id="D-1",
            geo="Dhaka",
            counterparty={
                "account_id": "X-771",
                "bank": "Eastern Bank",
                "name": "Rakib Traders",
                "first_seen": None,
            },
        )
    else:  # pragma: no cover - guards against a typo in a parametrization
        raise AssertionError(f"unknown event type {ev_type}")
    return payload


# PS 7.3: every field besides the envelope, per event type. memo is optional.
TYPE_REQUIRED_FIELDS: dict[str, tuple[str, ...]] = {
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

ALL_EVENT_TYPES = tuple(TYPE_REQUIRED_FIELDS)
NON_START_TYPES = tuple(t for t in ALL_EVENT_TYPES if t != "SESSION_START")
MONEY_OUT_TYPES = ("TRANSFER", "MFS_CASHOUT", "CARD_TXN", "BILL_PAY")
MONEY_IN_TYPES = ("SALARY_CREDIT", "REMITTANCE_IN")
MONEY_TYPES = MONEY_OUT_TYPES + MONEY_IN_TYPES
NON_MONEY_TYPES = tuple(t for t in ALL_EVENT_TYPES if t not in MONEY_TYPES)
ENVELOPE_FIELDS = ("session_id", "seq", "type", "ts", "received_at")


def set_path(payload: dict[str, Any], path: tuple[str, ...], value: Any) -> None:
    cursor: Any = payload
    for key in path[:-1]:
        cursor = cursor[key]
    cursor[path[-1]] = value


def remove_path(payload: dict[str, Any], path: tuple[str, ...]) -> None:
    cursor: Any = payload
    for key in path[:-1]:
        cursor = cursor[key]
    del cursor[path[-1]]


def expect_error(response: Any, status: int, code: str, context: str = "") -> None:
    prefix = f"{context}: " if context else ""
    assert response.status_code == status, (
        f"{prefix}expected HTTP {status} {code}, got {response.status_code}: "
        f"{response.text[:300]}"
    )
    body = response.json()
    assert body == {"error": code}, (
        f"{prefix}expected body {{'error': {code!r}}}, got {body!r}"
    )


def expect_ack(response: Any, context: str = "") -> None:
    prefix = f"{context}: " if context else ""
    assert response.status_code == 200, f"{prefix}expected 200 ACK, got {response.status_code}: {response.text[:300]}"
    assert response.json() == ACK_BODY, f"{prefix}expected {ACK_BODY!r}, got {response.json()!r}"


def start_session(test_client: Any, cfg: dict[str, Any] | None = None, sid: str | None = None) -> str:
    sid = sid or fresh_sid()
    response = test_client.post(
        "/decide", json=event(sid, 1, "SESSION_START", config=cfg or config())
    )
    expect_ack(response, f"starting {sid}")
    return sid


# ---------------------------------------------------------------------------
# 1. Malformed request bodies -> 400 MALFORMED_JSON (never FastAPI 422)
# ---------------------------------------------------------------------------

MALFORMED_BODIES = [
    pytest.param(b"", id="empty-body"),
    pytest.param(b"   ", id="whitespace-body"),
    pytest.param(b"\n\t \r\n", id="control-whitespace-body"),
    pytest.param(b"{bad json", id="unquoted-key"),
    pytest.param(b'{"session_id": "S",}', id="trailing-comma"),
    pytest.param(b'{"a": 1} trailing', id="trailing-garbage"),
    pytest.param(b"[]", id="json-array-empty"),
    pytest.param(b'[{"session_id": "S"}]', id="json-array-object"),
    pytest.param(b'"a string"', id="json-string"),
    pytest.param(b"42", id="json-number"),
    pytest.param(b"true", id="json-true"),
    pytest.param(b"false", id="json-false"),
    pytest.param(b"null", id="json-null"),
    pytest.param(b'{"a": NaN}', id="nan-inside-object"),
    pytest.param(b'{"a": Infinity}', id="infinity-inside-object"),
    pytest.param(b'{"a": -Infinity}', id="negative-infinity-inside-object"),
    pytest.param(b"NaN", id="nan-top-level"),
    pytest.param(b"Infinity", id="infinity-top-level"),
    pytest.param(b"nan", id="lowercase-nan"),
    pytest.param(b"\xff\xfe\x00", id="invalid-utf8"),
    pytest.param(b'{"session_id": }', id="missing-value"),
    pytest.param(b"{'a': 1}", id="single-quotes"),
    pytest.param(b'{"a": 0x10}', id="hex-number"),
]


@pytest.mark.parametrize("body", MALFORMED_BODIES)
def test_malformed_body_returns_400_malformed_json(client: Any, body: bytes) -> None:
    response = client.post(
        "/decide", content=body, headers={"content-type": "application/json"}
    )
    expect_error(response, 400, "MALFORMED_JSON", repr(body))
    assert "detail" not in response.json()


@pytest.mark.parametrize(
    "content_type",
    [None, "application/json", "text/plain", "application/octet-stream", "application/json; charset=utf-8"],
)
def test_malformed_body_with_any_content_type_is_400_not_422(
    client: Any, content_type: str | None
) -> None:
    headers = {} if content_type is None else {"content-type": content_type}
    response = client.post("/decide", content=b"{not json", headers=headers)
    expect_error(response, 400, "MALFORMED_JSON", f"content-type={content_type!r}")
    assert response.status_code != 422


# ---------------------------------------------------------------------------
# 2. Envelope required fields: absent or null -> 400 MISSING_FIELD
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("field", ENVELOPE_FIELDS)
def test_direct_envelope_missing_or_null_is_missing_field(field: str) -> None:
    payload = valid_event("S-ENV", 2, "SESSION_END")
    del payload[field]
    assert validate_event_schema(payload) == ("MISSING_FIELD", 400), field
    payload = valid_event("S-ENV", 2, "SESSION_END")
    payload[field] = None
    assert validate_event_schema(payload) == ("MISSING_FIELD", 400), field


@pytest.mark.parametrize("field", ENVELOPE_FIELDS)
def test_http_envelope_missing_or_null_is_400_missing_field(
    client: Any, field: str
) -> None:
    sid = start_session(client)
    for mutation in ("missing", "null"):
        payload = valid_event(sid, 2, "SESSION_END")
        if mutation == "missing":
            del payload[field]
        else:
            payload[field] = None
        expect_error(
            client.post("/decide", json=payload),
            400,
            "MISSING_FIELD",
            f"{field} {mutation}",
        )
    # None of the rejected deliveries may consume seq 2.
    expect_ack(client.post("/decide", json=valid_event(sid, 2, "SESSION_END")), "seq 2 after 400s")


# ---------------------------------------------------------------------------
# 3. seq and amount: strict JSON integers, seq >= 1, amount > 0
# ---------------------------------------------------------------------------

BAD_SEQ_VALUES = [0, -1, -10, 1.0, 2.0, "1", "2", True, False, 1.5, [], {}, [1]]
BAD_AMOUNT_VALUES = [0, -5, -1, 1.5, 0.0, "100", "500", True, False, [], {}, [500]]


@pytest.mark.parametrize("seq", BAD_SEQ_VALUES)
def test_direct_invalid_seq(seq: Any) -> None:
    payload = valid_event("S-SEQ", 2, "SESSION_END")
    payload["seq"] = seq
    assert validate_event_schema(payload) == ("INVALID_FIELD", 400), seq


@pytest.mark.parametrize("amount", BAD_AMOUNT_VALUES)
def test_direct_invalid_amount(amount: Any) -> None:
    payload = valid_event("S-AMT", 2, "BILL_PAY")
    payload["amount"] = amount
    assert validate_event_schema(payload) == ("INVALID_FIELD", 400), amount


def test_direct_null_seq_and_amount_are_missing_not_invalid() -> None:
    payload = valid_event("S-NULL", 2, "SESSION_END")
    payload["seq"] = None
    assert validate_event_schema(payload) == ("MISSING_FIELD", 400)
    payload = valid_event("S-NULL", 2, "BILL_PAY")
    payload["amount"] = None
    assert validate_event_schema(payload) == ("MISSING_FIELD", 400)


def test_http_invalid_seq_does_not_consume_seq(client: Any) -> None:
    sid = start_session(client)
    for seq in BAD_SEQ_VALUES:
        payload = valid_event(sid, 2, "SESSION_END")
        payload["seq"] = seq
        expect_error(client.post("/decide", json=payload), 400, "INVALID_FIELD", f"seq={seq!r}")
    expect_ack(client.post("/decide", json=valid_event(sid, 2, "SESSION_END")), "seq 2 after 400s")


def test_http_invalid_amount_does_not_change_state(client: Any) -> None:
    sid = start_session(client)
    for amount in BAD_AMOUNT_VALUES:
        payload = valid_event(sid, 2, "BILL_PAY")
        payload["amount"] = amount
        expect_error(
            client.post("/decide", json=payload), 400, "INVALID_FIELD", f"amount={amount!r}"
        )
    response = client.post("/decide", json=valid_event(sid, 2, "BILL_PAY"))
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["decision"] == "APPROVE"
    assert body["balance_after"] == 99500  # 100000 opening, exactly one 500 debit


# ---------------------------------------------------------------------------
# 4. type: unknown string -> UNKNOWN_TYPE, non-string -> INVALID_FIELD
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "ev_type", ["BOGUS", "session_end", "Session_End", "", "LOGIN ", " LOGIN", "UNKNOWN"]
)
def test_direct_unknown_type(ev_type: str) -> None:
    payload = valid_event("S-TYPE", 2, "SESSION_END")
    payload["type"] = ev_type
    assert validate_event_schema(payload) == ("UNKNOWN_TYPE", 400), ev_type


@pytest.mark.parametrize("ev_type", [123, 1.5, True, False, [], {}, ["LOGIN"]])
def test_direct_non_string_type_is_invalid_field(ev_type: Any) -> None:
    payload = valid_event("S-TYPE", 2, "SESSION_END")
    payload["type"] = ev_type
    assert validate_event_schema(payload) == ("INVALID_FIELD", 400), ev_type


def test_direct_null_type_is_missing_field() -> None:
    payload = valid_event("S-TYPE", 2, "SESSION_END")
    payload["type"] = None
    assert validate_event_schema(payload) == ("MISSING_FIELD", 400)


def test_http_unknown_and_non_string_type(client: Any) -> None:
    sid = start_session(client)
    for ev_type in ("BOGUS", "session_end", ""):
        payload = valid_event(sid, 2, "SESSION_END")
        payload["type"] = ev_type
        expect_error(
            client.post("/decide", json=payload), 400, "UNKNOWN_TYPE", f"type={ev_type!r}"
        )
    for ev_type in (123, 1.5, True, [], {}):
        payload = valid_event(sid, 2, "SESSION_END")
        payload["type"] = ev_type
        expect_error(
            client.post("/decide", json=payload), 400, "INVALID_FIELD", f"type={ev_type!r}"
        )
    expect_ack(client.post("/decide", json=valid_event(sid, 2, "SESSION_END")), "seq 2 after 400s")


# ---------------------------------------------------------------------------
# 5. Timestamps: format, calendar validity and received_at ordering
# ---------------------------------------------------------------------------

BAD_TIMESTAMPS = [
    pytest.param("2026-12-10T23:20:00", id="no-offset"),
    pytest.param("2026-12-10T23:20:00+0600", id="offset-without-colon"),
    pytest.param("2026-12-10T23:20:00+06", id="offset-hours-only"),
    pytest.param("2026-13-10T23:20:00+06:00", id="month-13"),
    pytest.param("2026-00-10T23:20:00+06:00", id="month-00"),
    pytest.param("2026-12-32T23:20:00+06:00", id="day-32"),
    pytest.param("2026-02-30T23:20:00+06:00", id="feb-30"),
    pytest.param("2026-12-10T25:20:00+06:00", id="hour-25"),
    pytest.param("2026-12-10T23:61:00+06:00", id="minute-61"),
    pytest.param("2026-12-10T23:20:60+06:00", id="second-60"),
    pytest.param("2026-12-10T23:20:00.500+06:00", id="fractional-seconds"),
    pytest.param("2026-12-10t23:20:00+06:00", id="lowercase-t"),
    pytest.param("2026-12-10T23:20:00z", id="lowercase-z"),
    pytest.param("2026-12-10", id="date-only"),
    pytest.param("2026-12-10 23:20:00+06:00", id="space-separator"),
    pytest.param("2026-12-10T23:20:00+06:00 ", id="trailing-space"),
    pytest.param(" 2026-12-10T23:20:00+06:00", id="leading-space"),
    pytest.param("not-a-date", id="garbage"),
    pytest.param("", id="empty-string"),
    pytest.param(123, id="integer"),
    pytest.param(1.5, id="float"),
    pytest.param([], id="list"),
    pytest.param({}, id="object"),
]


@pytest.mark.parametrize("bad_ts", BAD_TIMESTAMPS)
def test_direct_malformed_ts(bad_ts: Any) -> None:
    payload = valid_event("S-TS", 2, "SESSION_END")
    payload["ts"] = bad_ts
    payload["received_at"] = TS
    assert validate_event_schema(payload) == ("INVALID_FIELD", 400), bad_ts


@pytest.mark.parametrize("bad_ts", BAD_TIMESTAMPS)
def test_direct_malformed_received_at(bad_ts: Any) -> None:
    payload = valid_event("S-TS", 2, "SESSION_END")
    payload["ts"] = TS
    payload["received_at"] = bad_ts
    assert validate_event_schema(payload) == ("INVALID_FIELD", 400), bad_ts


def test_direct_null_timestamps_are_missing_field() -> None:
    payload = valid_event("S-TS", 2, "SESSION_END")
    payload["ts"] = None
    assert validate_event_schema(payload) == ("MISSING_FIELD", 400)
    payload = valid_event("S-TS", 2, "SESSION_END")
    payload["received_at"] = None
    assert validate_event_schema(payload) == ("MISSING_FIELD", 400)


def test_direct_received_at_ordering() -> None:
    # PS 7.2: received_at is never earlier than ts.
    payload = valid_event("S-TS", 2, "SESSION_END")
    payload["ts"] = "2026-12-10T23:20:05+06:00"
    payload["received_at"] = "2026-12-10T23:20:00+06:00"
    assert validate_event_schema(payload) == ("INVALID_FIELD", 400)
    payload["ts"] = "2026-12-10T23:20:00+06:00"
    payload["received_at"] = "2026-12-10T23:19:59+06:00"
    assert validate_event_schema(payload) == ("INVALID_FIELD", 400)
    # Equal or later is fine.
    payload = valid_event("S-TS", 2, "SESSION_END")
    payload["received_at"] = payload["ts"]
    assert validate_event_schema(payload) is None
    payload = valid_event("S-TS", 2, "SESSION_END")
    payload["received_at"] = "2026-12-10T22:10:03+06:00"
    assert validate_event_schema(payload) is None


def test_http_malformed_timestamps(client: Any) -> None:
    sid = start_session(client)
    for bad_ts in ("2026-12-10T23:20:00", "2026-02-30T23:20:00+06:00", "2026-12-10T25:20:00+06:00", "not-a-date", 123):
        payload = valid_event(sid, 2, "SESSION_END")
        payload["ts"] = bad_ts
        payload["received_at"] = TS
        expect_error(client.post("/decide", json=payload), 400, "INVALID_FIELD", f"ts={bad_ts!r}")
        payload = valid_event(sid, 2, "SESSION_END")
        payload["received_at"] = bad_ts
        payload["ts"] = TS
        expect_error(
            client.post("/decide", json=payload), 400, "INVALID_FIELD", f"received_at={bad_ts!r}"
        )
    payload = valid_event(sid, 2, "SESSION_END")
    payload["ts"] = "2026-12-10T23:20:05+06:00"
    payload["received_at"] = "2026-12-10T23:20:00+06:00"
    expect_error(client.post("/decide", json=payload), 400, "INVALID_FIELD", "received_at<ts")
    expect_ack(client.post("/decide", json=valid_event(sid, 2, "SESSION_END")), "seq 2 after 400s")


# ---------------------------------------------------------------------------
# 6a. Every event type: a minimal valid event returns 200 with the right body
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("ev_type", ALL_EVENT_TYPES)
def test_minimal_valid_event_per_type_returns_200(client: Any, ev_type: str) -> None:
    sid = fresh_sid()
    if ev_type == "SESSION_START":
        response = client.post("/decide", json=valid_event(sid, 1, ev_type))
    else:
        start_session(client, sid=sid)
        response = client.post("/decide", json=valid_event(sid, 2, ev_type))
    assert response.status_code == 200, f"{ev_type}: {response.status_code} {response.text}"
    body = response.json()

    if ev_type in NON_MONEY_TYPES:
        # PS 8.2: "For every non-money event, the correct response is: ..."
        assert body == ACK_BODY, f"{ev_type}: {body!r}"
        return

    # Money events: PS 8.1/8.2 shape and the pipeline outcome for default APPROVE.
    assert body["decision"] in {"APPROVE", "HOLD", "DECLINE"}, ev_type
    assert isinstance(body["reason_codes"], list) and body["reason_codes"], ev_type
    assert body["matched_rules"] == [], ev_type
    assert body["actions"] == [], ev_type
    assert isinstance(body["balance_after"], int), ev_type
    assert isinstance(body.get("explanation"), str) and body["explanation"], ev_type
    if ev_type in MONEY_IN_TYPES:
        assert body["decision"] == "APPROVE", ev_type
        assert body["balance_after"] == 100500, ev_type
    else:
        assert body["decision"] == "APPROVE", ev_type
        assert body["balance_after"] == 99500, ev_type


def test_valid_boundary_values(client: Any) -> None:
    # PS 7.5: avg_monthly_out "Can be 0"; PS 7.4: amount is a positive whole
    # number, so 1 is the smallest valid value; success is a boolean, so false
    # is valid.
    payload = valid_event("S-BOUND", 2, "LOGIN")
    payload["success"] = False
    payload["customer"].update(account_age_days=0, last_active_days=0, avg_monthly_out=0)
    assert validate_event_schema(payload) is None
    payload = valid_event("S-BOUND", 2, "BILL_PAY")
    payload["amount"] = 1
    assert validate_event_schema(payload) is None

    sid = start_session(client)
    payload = valid_event(sid, 2, "LOGIN")
    payload["success"] = False
    payload["customer"].update(account_age_days=0, last_active_days=0, avg_monthly_out=0)
    expect_ack(client.post("/decide", json=payload), "LOGIN boundary values")

    payload = valid_event(sid, 3, "BILL_PAY")
    payload["amount"] = 1
    response = client.post("/decide", json=payload)
    assert response.status_code == 200, response.text
    assert response.json()["decision"] == "APPROVE"
    assert response.json()["balance_after"] == 99999


# ---------------------------------------------------------------------------
# 6b. Every event type: removing / nulling each required type field
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("ev_type", ALL_EVENT_TYPES)
def test_direct_missing_or_null_type_specific_fields(ev_type: str) -> None:
    seq = 1 if ev_type == "SESSION_START" else 2
    for field in TYPE_REQUIRED_FIELDS[ev_type]:
        payload = valid_event("S-REQ", seq, ev_type)
        del payload[field]
        assert validate_event_schema(payload) == ("MISSING_FIELD", 400), (ev_type, field, "absent")
        payload = valid_event("S-REQ", seq, ev_type)
        payload[field] = None
        assert validate_event_schema(payload) == ("MISSING_FIELD", 400), (ev_type, field, "null")


@pytest.mark.parametrize("ev_type", ALL_EVENT_TYPES)
def test_http_missing_or_null_type_specific_fields(client: Any, ev_type: str) -> None:
    if ev_type == "SESSION_START":
        sid = fresh_sid()
        for field in TYPE_REQUIRED_FIELDS[ev_type]:
            for mutation in ("absent", "null"):
                payload = valid_event(sid, 1, ev_type)
                if mutation == "absent":
                    del payload[field]
                else:
                    payload[field] = None
                expect_error(
                    client.post("/decide", json=payload),
                    400,
                    "MISSING_FIELD",
                    f"SESSION_START {field} {mutation}",
                )
        # A rejected SESSION_START creates no night, so a valid one still works.
        expect_ack(client.post("/decide", json=valid_event(sid, 1, ev_type)), "valid start after 400s")
        return

    sid = start_session(client)
    for field in TYPE_REQUIRED_FIELDS[ev_type]:
        for mutation in ("absent", "null"):
            payload = valid_event(sid, 2, ev_type)
            if mutation == "absent":
                del payload[field]
            else:
                payload[field] = None
            expect_error(
                client.post("/decide", json=payload),
                400,
                "MISSING_FIELD",
                f"{ev_type} {field} {mutation}",
            )
    response = client.post("/decide", json=valid_event(sid, 2, ev_type))
    assert response.status_code == 200, f"{ev_type} seq 2 after 400s: {response.text}"


# ---------------------------------------------------------------------------
# 6c. Every event type: wrong enum / wrong type -> INVALID_FIELD
# ---------------------------------------------------------------------------

InvalidCase = tuple[tuple[str, ...], Any, str]

INVALID_CASES: dict[str, list[InvalidCase]] = {
    "ANALYST_VERDICT": [
        (("ref_seq",), 0, "INVALID_FIELD"),
        (("ref_seq",), -1, "INVALID_FIELD"),
        (("ref_seq",), 1.0, "INVALID_FIELD"),
        (("ref_seq",), "1", "INVALID_FIELD"),
        (("ref_seq",), True, "INVALID_FIELD"),
        (("ref_seq",), None, "MISSING_FIELD"),
        (("verdict",), "BOGUS", "INVALID_FIELD"),
        (("verdict",), "fraud", "INVALID_FIELD"),
        (("verdict",), "", "INVALID_FIELD"),
        (("verdict",), 123, "INVALID_FIELD"),
        (("verdict",), None, "MISSING_FIELD"),
    ],
    "BENEFICIARY_ADD": [
        (("beneficiary",), None, "MISSING_FIELD"),
        (("beneficiary",), [], "INVALID_FIELD"),
        (("beneficiary",), "acct", "INVALID_FIELD"),
        (("beneficiary", "account_id"), "", "INVALID_FIELD"),
        (("beneficiary", "account_id"), 123, "INVALID_FIELD"),
        (("beneficiary", "account_id"), None, "MISSING_FIELD"),
        (("beneficiary", "bank"), 123, "INVALID_FIELD"),
        (("beneficiary", "bank"), None, "MISSING_FIELD"),
        (("beneficiary", "name"), [], "INVALID_FIELD"),
        (("beneficiary", "name"), None, "MISSING_FIELD"),
    ],
    "BILL_PAY": [
        (("customer",), None, "MISSING_FIELD"),
        (("customer",), [], "INVALID_FIELD"),
        (("customer",), "customer", "INVALID_FIELD"),
        (("account_id",), "", "INVALID_FIELD"),
        (("account_id",), 123, "INVALID_FIELD"),
        (("account_id",), None, "MISSING_FIELD"),
        (("amount",), 0, "INVALID_FIELD"),
        (("amount",), -5, "INVALID_FIELD"),
        (("amount",), 1.5, "INVALID_FIELD"),
        (("amount",), "100", "INVALID_FIELD"),
        (("amount",), True, "INVALID_FIELD"),
        (("amount",), None, "MISSING_FIELD"),
        (("biller_category",), 123, "INVALID_FIELD"),
        (("biller_category",), [], "INVALID_FIELD"),
        (("biller_category",), None, "MISSING_FIELD"),
    ],
    "CARD_TXN": [
        (("account_id",), "", "INVALID_FIELD"),
        (("account_id",), 123, "INVALID_FIELD"),
        (("amount",), 0, "INVALID_FIELD"),
        (("amount",), -5, "INVALID_FIELD"),
        (("amount",), 1.5, "INVALID_FIELD"),
        (("amount",), True, "INVALID_FIELD"),
        (("card_id",), "", "INVALID_FIELD"),
        (("card_id",), 123, "INVALID_FIELD"),
        (("card_id",), None, "MISSING_FIELD"),
        (("merchant",), None, "MISSING_FIELD"),
        (("merchant",), [], "INVALID_FIELD"),
        (("merchant", "id"), "", "INVALID_FIELD"),
        (("merchant", "id"), 123, "INVALID_FIELD"),
        (("merchant", "id"), None, "MISSING_FIELD"),
        (("merchant", "category"), 123, "INVALID_FIELD"),
        (("merchant", "category"), None, "MISSING_FIELD"),
        (("merchant", "country"), 123, "INVALID_FIELD"),
        (("merchant", "country"), None, "MISSING_FIELD"),
        (("entry_mode",), "CHIP", "INVALID_FIELD"),
        (("entry_mode",), "online", "INVALID_FIELD"),
        (("entry_mode",), "", "INVALID_FIELD"),
        (("entry_mode",), 123, "INVALID_FIELD"),
        (("entry_mode",), None, "MISSING_FIELD"),
    ],
    "DEVICE_CHANGE": [
        (("old_device_id",), "", "INVALID_FIELD"),
        (("old_device_id",), 123, "INVALID_FIELD"),
        (("old_device_id",), None, "MISSING_FIELD"),
        (("new_device_id",), "", "INVALID_FIELD"),
        (("new_device_id",), 123, "INVALID_FIELD"),
        (("new_device_id",), None, "MISSING_FIELD"),
    ],
    "LOGIN": [
        (("device_id",), "", "INVALID_FIELD"),
        (("device_id",), 123, "INVALID_FIELD"),
        (("device_id",), None, "MISSING_FIELD"),
        (("geo",), 123, "INVALID_FIELD"),
        (("geo",), [], "INVALID_FIELD"),
        (("geo",), None, "MISSING_FIELD"),
        (("success",), 1, "INVALID_FIELD"),
        (("success",), 0, "INVALID_FIELD"),
        (("success",), "true", "INVALID_FIELD"),
        (("success",), [], "INVALID_FIELD"),
        (("success",), None, "MISSING_FIELD"),
    ],
    "MFS_CASHOUT": [
        (("account_id",), "", "INVALID_FIELD"),
        (("account_id",), 123, "INVALID_FIELD"),
        (("amount",), 0, "INVALID_FIELD"),
        (("amount",), -5, "INVALID_FIELD"),
        (("amount",), 1.5, "INVALID_FIELD"),
        (("amount",), "100", "INVALID_FIELD"),
        (("amount",), True, "INVALID_FIELD"),
        (("agent_id",), "", "INVALID_FIELD"),
        (("agent_id",), 123, "INVALID_FIELD"),
        (("agent_id",), None, "MISSING_FIELD"),
        (("geo",), 123, "INVALID_FIELD"),
        (("geo",), None, "MISSING_FIELD"),
        (("memo",), 123, "INVALID_FIELD"),
        (("memo",), True, "INVALID_FIELD"),
        (("memo",), False, "INVALID_FIELD"),
        (("memo",), 0, "INVALID_FIELD"),
        (("memo",), 1.5, "INVALID_FIELD"),
        (("memo",), [], "INVALID_FIELD"),
        (("memo",), {}, "INVALID_FIELD"),
    ],
    "PASSWORD_RESET": [
        (("device_id",), "", "INVALID_FIELD"),
        (("device_id",), 123, "INVALID_FIELD"),
        (("device_id",), None, "MISSING_FIELD"),
        (("method",), 123, "INVALID_FIELD"),
        (("method",), [], "INVALID_FIELD"),
        (("method",), None, "MISSING_FIELD"),
    ],
    "REMITTANCE_IN": [
        (("account_id",), "", "INVALID_FIELD"),
        (("account_id",), 123, "INVALID_FIELD"),
        (("amount",), 0, "INVALID_FIELD"),
        (("amount",), -5, "INVALID_FIELD"),
        (("amount",), 1.5, "INVALID_FIELD"),
        (("amount",), True, "INVALID_FIELD"),
        (("source_country",), 123, "INVALID_FIELD"),
        (("source_country",), [], "INVALID_FIELD"),
        (("source_country",), None, "MISSING_FIELD"),
    ],
    "RULES_UPDATE": [
        (("rules",), None, "MISSING_FIELD"),
        (("rules",), [], "INVALID_FIELD"),
        (("rules",), "rules", "INVALID_FIELD"),
        (("rules",), 123, "INVALID_FIELD"),
    ],
    "SALARY_CREDIT": [
        (("account_id",), "", "INVALID_FIELD"),
        (("account_id",), 123, "INVALID_FIELD"),
        (("amount",), 0, "INVALID_FIELD"),
        (("amount",), -5, "INVALID_FIELD"),
        (("amount",), "5", "INVALID_FIELD"),
        (("amount",), True, "INVALID_FIELD"),
        (("source",), 123, "INVALID_FIELD"),
        (("source",), [], "INVALID_FIELD"),
        (("source",), None, "MISSING_FIELD"),
    ],
    "SIM_SWAP": [
        (("customer",), None, "MISSING_FIELD"),
        (("customer",), [], "INVALID_FIELD"),
        (("customer",), "customer", "INVALID_FIELD"),
        (("customer", "id"), "", "INVALID_FIELD"),
        (("customer", "id"), 123, "INVALID_FIELD"),
        (("customer", "id"), None, "MISSING_FIELD"),
        (("customer", "segment"), "BOGUS", "INVALID_FIELD"),
        (("customer", "segment"), "salaried", "INVALID_FIELD"),
        (("customer", "segment"), "", "INVALID_FIELD"),
        (("customer", "segment"), None, "MISSING_FIELD"),
        (("customer", "age_band"), "30-40", "INVALID_FIELD"),
        (("customer", "age_band"), "26-35 ", "INVALID_FIELD"),
        (("customer", "age_band"), 26, "INVALID_FIELD"),
        (("customer", "age_band"), None, "MISSING_FIELD"),
        (("customer", "account_age_days"), -1, "INVALID_FIELD"),
        (("customer", "account_age_days"), 1.5, "INVALID_FIELD"),
        (("customer", "account_age_days"), "10", "INVALID_FIELD"),
        (("customer", "account_age_days"), True, "INVALID_FIELD"),
        (("customer", "account_age_days"), None, "MISSING_FIELD"),
        (("customer", "last_active_days"), -1, "INVALID_FIELD"),
        (("customer", "last_active_days"), 1.5, "INVALID_FIELD"),
        (("customer", "last_active_days"), "1", "INVALID_FIELD"),
        (("customer", "last_active_days"), None, "MISSING_FIELD"),
        (("customer", "avg_monthly_out"), -1, "INVALID_FIELD"),
        (("customer", "avg_monthly_out"), 1.5, "INVALID_FIELD"),
        (("customer", "avg_monthly_out"), "0", "INVALID_FIELD"),
        (("customer", "avg_monthly_out"), True, "INVALID_FIELD"),
        (("customer", "avg_monthly_out"), None, "MISSING_FIELD"),
        (("customer", "home_geo"), 123, "INVALID_FIELD"),
        (("customer", "home_geo"), [], "INVALID_FIELD"),
        (("customer", "home_geo"), None, "MISSING_FIELD"),
    ],
    "TRANSFER": [
        (("customer",), None, "MISSING_FIELD"),
        (("customer",), [], "INVALID_FIELD"),
        (("account_id",), "", "INVALID_FIELD"),
        (("account_id",), 123, "INVALID_FIELD"),
        (("account_id",), None, "MISSING_FIELD"),
        (("amount",), 0, "INVALID_FIELD"),
        (("amount",), -5, "INVALID_FIELD"),
        (("amount",), 1.5, "INVALID_FIELD"),
        (("amount",), "100", "INVALID_FIELD"),
        (("amount",), True, "INVALID_FIELD"),
        (("amount",), None, "MISSING_FIELD"),
        (("rail",), "SWIFT", "INVALID_FIELD"),
        (("rail",), "internal", "INVALID_FIELD"),
        (("rail",), "", "INVALID_FIELD"),
        (("rail",), 123, "INVALID_FIELD"),
        (("rail",), None, "MISSING_FIELD"),
        (("device_id",), "", "INVALID_FIELD"),
        (("device_id",), 123, "INVALID_FIELD"),
        (("device_id",), None, "MISSING_FIELD"),
        (("geo",), 123, "INVALID_FIELD"),
        (("geo",), None, "MISSING_FIELD"),
        (("counterparty",), None, "MISSING_FIELD"),
        (("counterparty",), [], "INVALID_FIELD"),
        (("counterparty",), "payee", "INVALID_FIELD"),
        (("counterparty", "account_id"), "", "INVALID_FIELD"),
        (("counterparty", "account_id"), 123, "INVALID_FIELD"),
        (("counterparty", "account_id"), None, "MISSING_FIELD"),
        (("counterparty", "bank"), 123, "INVALID_FIELD"),
        (("counterparty", "bank"), None, "MISSING_FIELD"),
        (("counterparty", "name"), 123, "INVALID_FIELD"),
        (("counterparty", "name"), None, "MISSING_FIELD"),
        (("counterparty", "first_seen"), "2026-13-01", "INVALID_FIELD"),
        (("counterparty", "first_seen"), "", "INVALID_FIELD"),
        (("counterparty", "first_seen"), 123, "INVALID_FIELD"),
        (("counterparty", "first_seen"), True, "INVALID_FIELD"),
        (("memo",), 123, "INVALID_FIELD"),
        (("memo",), True, "INVALID_FIELD"),
        (("memo",), False, "INVALID_FIELD"),
        (("memo",), 0, "INVALID_FIELD"),
        (("memo",), [], "INVALID_FIELD"),
        (("memo",), {}, "INVALID_FIELD"),
    ],
}

INVALID_TYPES = tuple(t for t in ALL_EVENT_TYPES if INVALID_CASES.get(t))


@pytest.mark.parametrize("ev_type", INVALID_TYPES)
def test_direct_invalid_type_specific_values(ev_type: str) -> None:
    for path, value, expected in INVALID_CASES[ev_type]:
        payload = valid_event("S-INV", 2, ev_type)
        set_path(payload, path, value)
        assert validate_event_schema(payload) == (expected, 400), (ev_type, path, value)


@pytest.mark.parametrize("ev_type", INVALID_TYPES)
def test_http_invalid_type_specific_values(client: Any, ev_type: str) -> None:
    sid = start_session(client)
    for path, value, expected in INVALID_CASES[ev_type]:
        payload = valid_event(sid, 2, ev_type)
        set_path(payload, path, value)
        expect_error(
            client.post("/decide", json=payload),
            400,
            expected,
            f"{ev_type} {'.'.join(path)}={value!r}",
        )
    # No rejected event may consume seq 2.
    response = client.post("/decide", json=valid_event(sid, 2, ev_type))
    assert response.status_code == 200, f"{ev_type} seq 2 after 400s: {response.text}"


# ---------------------------------------------------------------------------
# 6d. Customer block: required fields, enums and integer types
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("ev_type", ("SIM_SWAP", "LOGIN", "BILL_PAY", "TRANSFER"))
def test_http_customer_block_validation(client: Any, ev_type: str) -> None:
    sid = start_session(client)
    cases: list[tuple[dict[str, Any], str, str]] = [
        ({}, "MISSING_FIELD", "empty block"),
        ({"id": "C-113"}, "MISSING_FIELD", "only id"),
        (customer(segment="BOGUS"), "INVALID_FIELD", "segment enum"),
        (customer(age_band="30-40"), "INVALID_FIELD", "age_band enum"),
        (customer(account_age_days=-1), "INVALID_FIELD", "negative account_age_days"),
        (customer(avg_monthly_out="30000"), "INVALID_FIELD", "string avg_monthly_out"),
    ]
    for block, expected, label in cases:
        payload = valid_event(sid, 2, ev_type)
        payload["customer"] = block
        expect_error(
            client.post("/decide", json=payload), 400, expected, f"{ev_type} customer {label}"
        )
    response = client.post("/decide", json=valid_event(sid, 2, ev_type))
    assert response.status_code == 200, f"{ev_type} seq 2 after 400s: {response.text}"


def test_direct_customer_block_required_and_invalid_values() -> None:
    required = (
        "id",
        "segment",
        "age_band",
        "account_age_days",
        "last_active_days",
        "avg_monthly_out",
        "home_geo",
    )
    for field in required:
        payload = valid_event("S-CUST", 2, "SIM_SWAP")
        del payload["customer"][field]
        assert validate_event_schema(payload) == ("MISSING_FIELD", 400), (field, "absent")
        payload = valid_event("S-CUST", 2, "SIM_SWAP")
        payload["customer"][field] = None
        assert validate_event_schema(payload) == ("MISSING_FIELD", 400), (field, "null")

    bad_values: dict[str, list[Any]] = {
        "id": ["", 123, []],
        "segment": ["BOGUS", "salaried", "", 123],
        "age_band": ["30-40", "26-35 ", 26, ""],
        "account_age_days": [-1, 1.5, "10", True],
        "last_active_days": [-1, 1.5, "1", False],
        "avg_monthly_out": [-1, 1.5, "0", True],
        "home_geo": [123, [], {}],
    }
    for field, values in bad_values.items():
        for value in values:
            payload = valid_event("S-CUST", 2, "SIM_SWAP")
            payload["customer"][field] = value
            assert validate_event_schema(payload) == ("INVALID_FIELD", 400), (field, value)


# ---------------------------------------------------------------------------
# 6e. counterparty.first_seen / memo optionality (PS 7.3, 7.6)
# ---------------------------------------------------------------------------


def test_direct_counterparty_first_seen_key_vs_null() -> None:
    payload = valid_event("S-FS", 2, "TRANSFER")
    del payload["counterparty"]["first_seen"]
    # PS 7.6: "The key itself is required."
    assert validate_event_schema(payload) == ("MISSING_FIELD", 400)

    payload = valid_event("S-FS", 2, "TRANSFER")
    payload["counterparty"]["first_seen"] = None
    assert validate_event_schema(payload) is None

    payload = valid_event("S-FS", 2, "TRANSFER")
    payload["counterparty"]["first_seen"] = "2026-12-01"
    assert validate_event_schema(payload) is None

    for bad in ("2026-13-01", "2026-02-30", "not-a-date", "", 123, True, [], {}):
        payload = valid_event("S-FS", 2, "TRANSFER")
        payload["counterparty"]["first_seen"] = bad
        assert validate_event_schema(payload) == ("INVALID_FIELD", 400), bad


def test_http_counterparty_first_seen_key_vs_null(client: Any) -> None:
    sid = start_session(client)
    payload = valid_event(sid, 2, "TRANSFER")
    del payload["counterparty"]["first_seen"]
    expect_error(client.post("/decide", json=payload), 400, "MISSING_FIELD", "first_seen absent")
    for bad in ("2026-13-01", "", 123):
        payload = valid_event(sid, 2, "TRANSFER")
        payload["counterparty"]["first_seen"] = bad
        expect_error(
            client.post("/decide", json=payload), 400, "INVALID_FIELD", f"first_seen={bad!r}"
        )
    payload = valid_event(sid, 2, "TRANSFER")
    payload["counterparty"]["first_seen"] = None
    assert client.post("/decide", json=payload).status_code == 200
    payload = valid_event(sid, 3, "TRANSFER")
    payload["counterparty"]["first_seen"] = "2026-12-01"
    assert client.post("/decide", json=payload).status_code == 200


@pytest.mark.parametrize("ev_type", ("TRANSFER", "MFS_CASHOUT"))
def test_direct_memo_absent_null_empty_and_wrong_type(ev_type: str) -> None:
    # Absent, null and "" are all valid.
    for memo in ("__absent__", None, "", "bKash theke pathano"):
        payload = valid_event("S-MEMO", 2, ev_type)
        if memo != "__absent__":
            payload["memo"] = memo
        else:
            payload.pop("memo", None)
        assert validate_event_schema(payload) is None, memo
    for bad in (123, True, 1.5, [], {}, ["x"]):
        payload = valid_event("S-MEMO", 2, ev_type)
        payload["memo"] = bad
        assert validate_event_schema(payload) == ("INVALID_FIELD", 400), bad


@pytest.mark.parametrize("ev_type", ("TRANSFER", "MFS_CASHOUT"))
def test_http_memo_absent_null_empty_and_wrong_type(client: Any, ev_type: str) -> None:
    sid = start_session(client)
    seq = 2
    for memo in ("__absent__", None, "", "invest bonus"):
        payload = valid_event(sid, seq, ev_type)
        if memo == "__absent__":
            payload.pop("memo", None)
        else:
            payload["memo"] = memo
        response = client.post("/decide", json=payload)
        assert response.status_code == 200, f"{memo!r}: {response.text}"
        seq += 1
    for bad in (123, True, [], {}):
        payload = valid_event(sid, seq, ev_type)
        payload["memo"] = bad
        expect_error(client.post("/decide", json=payload), 400, "INVALID_FIELD", f"memo={bad!r}")
    payload = valid_event(sid, seq, ev_type)
    payload["memo"] = "still fine"
    assert client.post("/decide", json=payload).status_code == 200


def test_direct_beneficiary_and_merchant_blocks() -> None:
    for field in ("account_id", "bank", "name"):
        payload = valid_event("S-BEN", 2, "BENEFICIARY_ADD")
        del payload["beneficiary"][field]
        assert validate_event_schema(payload) == ("MISSING_FIELD", 400), (field, "absent")
        payload = valid_event("S-BEN", 2, "BENEFICIARY_ADD")
        payload["beneficiary"][field] = None
        assert validate_event_schema(payload) == ("MISSING_FIELD", 400), (field, "null")
    for field, bad in (("account_id", ""), ("account_id", 123), ("bank", 123), ("name", [])):
        payload = valid_event("S-BEN", 2, "BENEFICIARY_ADD")
        payload["beneficiary"][field] = bad
        assert validate_event_schema(payload) == ("INVALID_FIELD", 400), (field, bad)

    for field in ("id", "category", "country"):
        payload = valid_event("S-MER", 2, "CARD_TXN")
        del payload["merchant"][field]
        assert validate_event_schema(payload) == ("MISSING_FIELD", 400), (field, "absent")
        payload = valid_event("S-MER", 2, "CARD_TXN")
        payload["merchant"][field] = None
        assert validate_event_schema(payload) == ("MISSING_FIELD", 400), (field, "null")
    for field, bad in (("id", ""), ("id", 123), ("category", 123), ("country", [])):
        payload = valid_event("S-MER", 2, "CARD_TXN")
        payload["merchant"][field] = bad
        assert validate_event_schema(payload) == ("INVALID_FIELD", 400), (field, bad)


# ---------------------------------------------------------------------------
# 7. UNKNOWN_SESSION / UNKNOWN_ACCOUNT
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("ev_type", NON_START_TYPES)
def test_unknown_session_for_non_start_events(client: Any, ev_type: str) -> None:
    sid = fresh_sid()  # never started
    response = client.post("/decide", json=valid_event(sid, 2, ev_type))
    expect_error(response, 400, "UNKNOWN_SESSION", ev_type)


def test_unknown_session_beats_unknown_account(client: Any) -> None:
    sid = fresh_sid()
    payload = valid_event(sid, 2, "BILL_PAY")
    payload["account_id"] = "A-999"
    expect_error(client.post("/decide", json=payload), 400, "UNKNOWN_SESSION")


def test_unknown_session_then_valid_start_and_event(client: Any) -> None:
    # PS 8.4: a 400 changes no state and does not take its seq's turn.
    sid = fresh_sid()
    expect_error(
        client.post("/decide", json=valid_event(sid, 2, "LOGIN")), 400, "UNKNOWN_SESSION"
    )
    start_session(client, sid=sid)
    expect_ack(client.post("/decide", json=valid_event(sid, 2, "LOGIN")), "seq 2 after UNKNOWN_SESSION")


@pytest.mark.parametrize("ev_type", MONEY_TYPES)
def test_unknown_account_for_money_events(client: Any, ev_type: str) -> None:
    sid = start_session(client)
    for account in ("A-999", "A-000", "X-771", ""):
        payload = valid_event(sid, 2, ev_type)
        payload["account_id"] = account
        expect_error(
            client.post("/decide", json=payload),
            400,
            "UNKNOWN_ACCOUNT" if account else "INVALID_FIELD",
            f"{ev_type} account={account!r}",
        )
    response = client.post("/decide", json=valid_event(sid, 2, ev_type))
    assert response.status_code == 200, f"{ev_type} seq 2 after 400s: {response.text}"


def test_internal_transfer_counterparty_account(client: Any) -> None:
    sid = start_session(client)

    payload = valid_event(sid, 2, "TRANSFER")
    payload["rail"] = "INTERNAL"
    payload["counterparty"]["account_id"] = "A-999"
    expect_error(client.post("/decide", json=payload), 400, "UNKNOWN_ACCOUNT", "INTERNAL A-999")

    payload = valid_event(sid, 2, "TRANSFER")
    payload["rail"] = "INTERNAL"
    payload["counterparty"]["account_id"] = "X-999"
    expect_error(client.post("/decide", json=payload), 400, "UNKNOWN_ACCOUNT", "INTERNAL X-999")

    # A real A- account of the night is accepted.
    payload = valid_event(sid, 2, "TRANSFER")
    payload["rail"] = "INTERNAL"
    payload["counterparty"]["account_id"] = "A-114"
    response = client.post("/decide", json=payload)
    assert response.status_code == 200, response.text
    assert response.json()["decision"] == "APPROVE"
    assert response.json()["balance_after"] == 99500

    # Non-INTERNAL rails are not checked against config.accounts (PS 8.4 only
    # names the counterparty of an INTERNAL transfer).
    payload = valid_event(sid, 3, "TRANSFER")
    payload["counterparty"]["account_id"] = "X-999"
    response = client.post("/decide", json=payload)
    assert response.status_code == 200, response.text
    payload = valid_event(sid, 4, "TRANSFER")
    payload["counterparty"]["account_id"] = "A-999"
    response = client.post("/decide", json=payload)
    assert response.status_code == 200, response.text


# ---------------------------------------------------------------------------
# 8. SESSION_START specific validation (PS 7.7, 8.4)
# ---------------------------------------------------------------------------

SESSION_START_INVALID_CASES: list[tuple[tuple[str, ...], Any, str]] = [
    # SESSION_START is always seq 1 (PS 6).
    (("seq",), 0, "INVALID_FIELD"),
    (("seq",), -1, "INVALID_FIELD"),
    (("seq",), 2, "INVALID_FIELD"),
    (("seq",), 5, "INVALID_FIELD"),
    (("seq",), "1", "INVALID_FIELD"),
    (("seq",), 1.0, "INVALID_FIELD"),
    (("seq",), True, "INVALID_FIELD"),
    # config object itself.
    (("config",), None, "MISSING_FIELD"),
    (("config",), [], "INVALID_FIELD"),
    (("config",), "config", "INVALID_FIELD"),
    # night_start / night_end timestamps.
    (("config", "night_start"), None, "MISSING_FIELD"),
    (("config", "night_start"), "2026-12-10T22:00:00", "INVALID_FIELD"),
    (("config", "night_start"), "2026-12-10", "INVALID_FIELD"),
    (("config", "night_start"), "2026-12-10T25:00:00+06:00", "INVALID_FIELD"),
    (("config", "night_start"), 123, "INVALID_FIELD"),
    (("config", "night_end"), None, "MISSING_FIELD"),
    (("config", "night_end"), "2026-12-11T04:00:00", "INVALID_FIELD"),
    (("config", "night_end"), "2026-13-11T04:00:00+06:00", "INVALID_FIELD"),
    (("config", "night_end"), "not-a-date", "INVALID_FIELD"),
    # hold_capacity_per_hour: integer, not negative.
    (("config", "hold_capacity_per_hour"), -1, "INVALID_FIELD"),
    (("config", "hold_capacity_per_hour"), -5, "INVALID_FIELD"),
    (("config", "hold_capacity_per_hour"), 1.5, "INVALID_FIELD"),
    (("config", "hold_capacity_per_hour"), 5.0, "INVALID_FIELD"),
    (("config", "hold_capacity_per_hour"), "5", "INVALID_FIELD"),
    (("config", "hold_capacity_per_hour"), True, "INVALID_FIELD"),
    (("config", "hold_capacity_per_hour"), None, "MISSING_FIELD"),
    # gap_timeout_ms: integer, not negative.
    (("config", "gap_timeout_ms"), -1, "INVALID_FIELD"),
    (("config", "gap_timeout_ms"), -1500, "INVALID_FIELD"),
    (("config", "gap_timeout_ms"), 1500.0, "INVALID_FIELD"),
    (("config", "gap_timeout_ms"), "1500", "INVALID_FIELD"),
    (("config", "gap_timeout_ms"), True, "INVALID_FIELD"),
    (("config", "gap_timeout_ms"), None, "MISSING_FIELD"),
    # accounts: list of complete objects with integer, non-negative balance.
    (("config", "accounts"), None, "MISSING_FIELD"),
    (("config", "accounts"), {}, "INVALID_FIELD"),
    (("config", "accounts"), "accounts", "INVALID_FIELD"),
    (("config", "accounts"), [None], "INVALID_FIELD"),
    (("config", "accounts"), [{}], "MISSING_FIELD"),
    (("config", "accounts"), [{"account_id": "A-1", "customer_id": "C-1"}], "MISSING_FIELD"),
    (
        ("config", "accounts"),
        [{"account_id": "A-1", "customer_id": "C-1", "balance": -1}],
        "INVALID_FIELD",
    ),
    (
        ("config", "accounts"),
        [{"account_id": "A-1", "customer_id": "C-1", "balance": True}],
        "INVALID_FIELD",
    ),
    (
        ("config", "accounts"),
        [{"account_id": "A-1", "customer_id": "C-1", "balance": 1.5}],
        "INVALID_FIELD",
    ),
    (
        ("config", "accounts"),
        [{"account_id": "", "customer_id": "C-1", "balance": 1}],
        "INVALID_FIELD",
    ),
    (
        ("config", "accounts"),
        [{"account_id": 123, "customer_id": "C-1", "balance": 1}],
        "INVALID_FIELD",
    ),
    (
        ("config", "accounts"),
        [{"account_id": "A-1", "customer_id": "", "balance": 1}],
        "INVALID_FIELD",
    ),
    (
        ("config", "accounts"),
        [{"account_id": "A-1", "customer_id": 123, "balance": 1}],
        "INVALID_FIELD",
    ),
    # rules: an object (compilation happens later; see the 422 tests).
    (("config", "rules"), None, "MISSING_FIELD"),
    (("config", "rules"), [], "INVALID_FIELD"),
    (("config", "rules"), "rules", "INVALID_FIELD"),
]


@pytest.mark.parametrize("path,value,expected", SESSION_START_INVALID_CASES)
def test_direct_session_start_invalid_values(
    path: tuple[str, ...], value: Any, expected: str
) -> None:
    payload = valid_event("S-START", 1, "SESSION_START")
    set_path(payload, path, value)
    assert validate_event_schema(payload) == (expected, 400), (path, value)


def test_http_session_start_invalid_values_never_create_a_session(client: Any) -> None:
    sid = fresh_sid()
    for path, value, expected in SESSION_START_INVALID_CASES:
        payload = valid_event(sid, 1, "SESSION_START")
        set_path(payload, path, value)
        expect_error(
            client.post("/decide", json=payload),
            400,
            expected,
            f"SESSION_START {'.'.join(path)}={value!r}",
        )
    # None of the rejected starts created the night; a valid start still works.
    expect_ack(client.post("/decide", json=valid_event(sid, 1, "SESSION_START")), "valid start")


@pytest.mark.parametrize(
    "overrides",
    [
        pytest.param({"hold_capacity_per_hour": 0}, id="zero-hold-capacity"),
        pytest.param({"gap_timeout_ms": 0}, id="zero-gap-timeout"),
        pytest.param({"accounts": []}, id="empty-accounts"),
    ],
)
def test_session_start_boundary_integers_are_accepted(client: Any, overrides: dict[str, Any]) -> None:
    sid = fresh_sid()
    response = client.post(
        "/decide", json=event(sid, 1, "SESSION_START", config=config(**overrides))
    )
    expect_ack(response, str(overrides))


# ---------------------------------------------------------------------------
# 9. Extra unknown fields anywhere are ignored (PS 7.2)
# ---------------------------------------------------------------------------


def test_extra_fields_ignored_everywhere(client: Any) -> None:
    sid = fresh_sid()
    start_payload = valid_event(sid, 1, "SESSION_START")
    start_payload["extra_top"] = {"nested": [1, 2, 3]}
    start_payload["extra_null"] = None
    start_payload["config"]["extra_cfg"] = "ignored"
    start_payload["config"]["accounts"][0]["extra_acc"] = {"x": 1}
    start_payload["config"]["rules"]["extra_rules"] = [1, 2]
    expect_ack(client.post("/decide", json=start_payload), "start with extras")

    payload = valid_event(sid, 2, "TRANSFER")
    payload["extra_top"] = [1, 2, 3]
    payload["customer"]["extra_customer"] = "ignored"
    payload["counterparty"]["extra_counterparty"] = None
    response = client.post("/decide", json=payload)
    assert response.status_code == 200, response.text

    payload = valid_event(sid, 3, "CARD_TXN")
    payload["merchant"]["extra_merchant"] = {"a": 1}
    assert client.post("/decide", json=payload).status_code == 200

    payload = valid_event(sid, 4, "BENEFICIARY_ADD")
    payload["beneficiary"]["extra_beneficiary"] = [1]
    assert client.post("/decide", json=payload).status_code == 200

    payload = valid_event(sid, 5, "LOGIN")
    payload["extra_unknown"] = "ignored"
    expect_ack(client.post("/decide", json=payload), "LOGIN with extras")


# ---------------------------------------------------------------------------
# 10. A 400 changes no state and does not take its seq's turn
# ---------------------------------------------------------------------------


def test_400_does_not_change_state_or_consume_seq(client: Any) -> None:
    sid = start_session(client)

    # 10a. Wrong field value, then the same seq with a valid event.
    payload = valid_event(sid, 2, "BILL_PAY")
    payload["amount"] = 0
    expect_error(client.post("/decide", json=payload), 400, "INVALID_FIELD", "amount=0")
    response = client.post("/decide", json=valid_event(sid, 2, "BILL_PAY"))
    assert response.status_code == 200, response.text
    assert response.json()["decision"] == "APPROVE"
    assert response.json()["balance_after"] == 99500

    # 10b. Missing required field, then the same seq with a valid event.
    payload = valid_event(sid, 3, "LOGIN")
    del payload["device_id"]
    expect_error(client.post("/decide", json=payload), 400, "MISSING_FIELD", "LOGIN no device")
    expect_ack(client.post("/decide", json=valid_event(sid, 3, "LOGIN")), "LOGIN seq 3")

    # 10c. UNKNOWN_ACCOUNT, then the same seq with a valid event.
    payload = valid_event(sid, 4, "BILL_PAY")
    payload["account_id"] = "A-999"
    expect_error(client.post("/decide", json=payload), 400, "UNKNOWN_ACCOUNT", "account A-999")
    response = client.post("/decide", json=valid_event(sid, 4, "BILL_PAY"))
    assert response.status_code == 200
    assert response.json()["balance_after"] == 99000  # 100000 - 500 - 500

    # 10d. A 400 on a later seq must not skip earlier money effects either.
    payload = valid_event(sid, 5, "BILL_PAY")
    payload["amount"] = 1.5
    expect_error(client.post("/decide", json=payload), 400, "INVALID_FIELD", "amount=1.5")
    response = client.post("/decide", json=valid_event(sid, 5, "BILL_PAY"))
    assert response.status_code == 200
    assert response.json()["balance_after"] == 98500  # 100000 - 500 - 500 - 500


# ---------------------------------------------------------------------------
# 11. Compilation failures: 422 COMPILATION_FAILED (RL 1.8)
# ---------------------------------------------------------------------------

# A text with no outcome words cannot be compiled into a rule.
UNCOMPILABLE_TEXT = "the amount is greater than one hundred Taka"


def uncompilable_ruleset(**overrides: Any) -> dict[str, Any]:
    value = ruleset(
        version="R-BAD",
        default={"decision": "HOLD", "reason": "MULE_ACTIVITY"},
        rules=[
            {
                "id": "R-BAD-1",
                "priority": 10,
                "enabled": True,
                "text": UNCOMPILABLE_TEXT,
            }
        ],
    )
    value.update(overrides)
    return value


def test_failed_session_start_returns_422_and_night_continues(client: Any) -> None:
    sid = fresh_sid()
    cfg = config(rules=uncompilable_ruleset())
    start_payload = event(sid, 1, "SESSION_START", config=cfg)

    expect_error(client.post("/decide", json=start_payload), 422, "COMPILATION_FAILED", "start")
    # RL 1.8: a duplicate of the failed seq gets the same 422.
    expect_error(client.post("/decide", json=start_payload), 422, "COMPILATION_FAILED", "dup")
    # RL 1.8: the event still takes its seq's turn.
    expect_error(
        client.post("/decide", json=valid_event(sid, 1, "SESSION_END")),
        409,
        "PAYLOAD_MISMATCH",
        "seq 1 already taken",
    )

    # RL 1.8: the night exists with config/accounts but no rules; every rule
    # engine event gets the ruleset's default.
    response = client.post("/decide", json=valid_event(sid, 2, "BILL_PAY"))
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["decision"] == "HOLD", body
    assert body["reason_codes"] == ["MULE_ACTIVITY"], body
    assert body["matched_rules"] == [], body
    assert body["actions"] == [], body
    assert body.get("balance_after") == 99500, body

    # The night goes on.
    expect_ack(client.post("/decide", json=valid_event(sid, 3, "SESSION_END")), "SESSION_END")


def test_failed_rules_update_returns_422_and_previous_ruleset_stays(client: Any) -> None:
    sid = fresh_sid()
    previous = ruleset(
        version="R-PREV",
        default={"decision": "DECLINE", "reason": "CARD_TESTING"},
        rules=[],
    )
    start_session(client, cfg=config(rules=previous), sid=sid)

    update_payload = event(sid, 2, "RULES_UPDATE", rules=uncompilable_ruleset(
        version="R-NEW", default={"decision": "APPROVE", "reason": "NONE"}
    ))
    expect_error(client.post("/decide", json=update_payload), 422, "COMPILATION_FAILED", "update")
    # Duplicate of the 422 seq -> same 422.
    expect_error(client.post("/decide", json=update_payload), 422, "COMPILATION_FAILED", "dup")
    # RL 1.8: the failed update takes its seq's turn.
    expect_error(
        client.post("/decide", json=valid_event(sid, 2, "BILL_PAY")),
        409,
        "PAYLOAD_MISMATCH",
        "seq 2 already taken",
    )

    # RL 1.8: "After a failed RULES_UPDATE the previous ruleset stays in force."
    response = client.post("/decide", json=valid_event(sid, 3, "BILL_PAY"))
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["decision"] == "DECLINE", body
    assert body["reason_codes"] == ["CARD_TESTING"], body
    assert body["matched_rules"] == [], body
    assert body["balance_after"] == 100000, body

    expect_ack(client.post("/decide", json=valid_event(sid, 4, "SESSION_END")), "SESSION_END")


def test_compilation_failure_body_is_exactly_compilation_failed(client: Any) -> None:
    sid = fresh_sid()
    response = client.post(
        "/decide",
        json=event(sid, 1, "SESSION_START", config=config(rules=uncompilable_ruleset())),
    )
    assert response.status_code == 422
    assert response.json() == {"error": "COMPILATION_FAILED"}
    assert set(response.json()) == {"error"}


# ---------------------------------------------------------------------------
# 12. FastAPI must never answer malformed input with its own 422
# ---------------------------------------------------------------------------


def test_no_fastapi_422_for_bad_requests(client: Any) -> None:
    for body in MALFORMED_BODIES:
        raw = body.values[0]
        response = client.post(
            "/decide", content=raw, headers={"content-type": "application/json"}
        )
        assert response.status_code == 400, (body.id, response.status_code, response.text)
        assert "detail" not in response.json(), body.id

    sid = start_session(client)
    invalid_payloads: list[dict[str, Any]] = [
        {},
        {"session_id": "S"},
        {"session_id": "S", "seq": "one", "type": "LOGIN"},
        {"session_id": "S", "seq": 2, "type": "NOPE", "ts": TS, "received_at": TS},
        {"session_id": sid, "seq": 0, "type": "SESSION_END", "ts": TS, "received_at": TS},
        {"session_id": sid, "seq": 2, "type": "LOGIN", "ts": "bad", "received_at": TS},
        {"session_id": sid, "seq": 2, "type": "TRANSFER", "ts": TS, "received_at": TS},
    ]
    for payload in invalid_payloads:
        response = client.post("/decide", json=payload)
        assert response.status_code in (400, 409), (payload, response.status_code, response.text)
        body = response.json()
        assert "detail" not in body, payload
        assert set(body) == {"error"}, payload


# ---------------------------------------------------------------------------
# Extra HTTP contract checks: health, idempotency, 409s (PS 5, 6, 8.4)
# ---------------------------------------------------------------------------


def test_health(client: Any) -> None:
    response = client.get("/health")
    assert response.status_code == 200
    assert response.json() == {"status": "ok"}


def test_duplicate_delivery_repeats_first_response(client: Any) -> None:
    sid = fresh_sid()
    start_payload = valid_event(sid, 1, "SESSION_START")
    first = client.post("/decide", json=start_payload)
    expect_ack(first, "first start")
    duplicate = client.post("/decide", json=start_payload)
    assert duplicate.status_code == first.status_code
    assert duplicate.json() == first.json()

    money = valid_event(sid, 2, "BILL_PAY")
    first_money = client.post("/decide", json=money)
    assert first_money.status_code == 200
    duplicate_money = client.post("/decide", json=money)
    assert duplicate_money.status_code == first_money.status_code
    assert duplicate_money.json() == first_money.json()

    # A different payload for an already-stored seq -> 409 PAYLOAD_MISMATCH.
    different = valid_event(sid, 2, "BILL_PAY")
    different["amount"] = 600
    expect_error(client.post("/decide", json=different), 409, "PAYLOAD_MISMATCH")


def test_payload_mismatch_on_session_start(client: Any) -> None:
    sid = fresh_sid()
    start_payload = valid_event(sid, 1, "SESSION_START")
    expect_ack(client.post("/decide", json=start_payload))
    different = valid_event(sid, 1, "SESSION_START")
    different["ts"] = "2026-12-10T22:00:01+06:00"
    different["received_at"] = "2026-12-10T22:00:01+06:00"
    expect_error(client.post("/decide", json=different), 409, "PAYLOAD_MISMATCH")


def test_stale_seq_after_gap_timeout(client: Any) -> None:
    sid = fresh_sid()
    start_session(client, cfg=config(gap_timeout_ms=50), sid=sid)
    # seq 3 arrives while seq 2 is missing; after the gap the night moves past 2.
    response = client.post("/decide", json=valid_event(sid, 3, "SESSION_END"))
    assert response.status_code == 200, response.text
    expect_error(
        client.post("/decide", json=valid_event(sid, 2, "SESSION_END")),
        409,
        "STALE_SEQ",
        "late seq 2",
    )
