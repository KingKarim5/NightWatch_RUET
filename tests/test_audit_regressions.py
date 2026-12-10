"""Regressions for the issues raised by the two-version audit.

1. A duplicate re-stamped with a different received_at is the same delivery and
   must replay the first answer (§6, §7.2: received_at is network delay only).
2. Timestamps are fixed-format Bangladesh time (+06:00); Z or another offset is
   INVALID_FIELD (§7.2, §8.4).
"""
import asyncio

from app.session import SessionManager
from app.validation import validate_event_schema


def _customer() -> dict:
    return {
        "id": "C-1",
        "segment": "SALARIED",
        "age_band": "26-35",
        "account_age_days": 10,
        "last_active_days": 0,
        "avg_monthly_out": 1000,
        "home_geo": "Dhaka",
    }


def _start(sid: str) -> dict:
    return {
        "session_id": sid,
        "seq": 1,
        "type": "SESSION_START",
        "ts": "2026-12-10T22:00:00+06:00",
        "received_at": "2026-12-10T22:00:00+06:00",
        "config": {
            "night_start": "2026-12-10T22:00:00+06:00",
            "night_end": "2026-12-11T04:00:00+06:00",
            "hold_capacity_per_hour": 5,
            "gap_timeout_ms": 150,
            "accounts": [{"account_id": "A-1", "customer_id": "C-1", "balance": 10000}],
            "rules": {
                "version": "R-1",
                "default": {"decision": "APPROVE", "reason": "NONE"},
                "rules": [],
            },
        },
    }


def _bill(sid: str, seq: int, received_at: str) -> dict:
    return {
        "session_id": sid,
        "seq": seq,
        "type": "BILL_PAY",
        "ts": "2026-12-10T22:05:00+06:00",
        "received_at": received_at,
        "customer": _customer(),
        "account_id": "A-1",
        "amount": 500,
        "biller_category": "ELECTRICITY",
    }


def test_duplicate_with_changed_received_at_replays_first_answer():
    async def run() -> None:
        mgr = SessionManager()
        assert (await mgr.handle_event(_start("S-RESTAMP")))[0] == 200
        first = await mgr.handle_event(_bill("S-RESTAMP", 2, "2026-12-10T22:05:00+06:00"))
        assert first[0] == 200
        # The network stamped the same delivery later; nothing else changed.
        again = await mgr.handle_event(_bill("S-RESTAMP", 2, "2026-12-10T22:05:09+06:00"))
        assert again == first

    asyncio.run(run())


def test_duplicate_with_any_other_change_is_still_payload_mismatch():
    async def run() -> None:
        mgr = SessionManager()
        assert (await mgr.handle_event(_start("S-RESTAMP-2")))[0] == 200
        first = await mgr.handle_event(_bill("S-RESTAMP-2", 2, "2026-12-10T22:05:00+06:00"))
        assert first[0] == 200
        changed = _bill("S-RESTAMP-2", 2, "2026-12-10T22:05:09+06:00")
        changed["amount"] = 501
        assert await mgr.handle_event(changed) == (409, {"error": "PAYLOAD_MISMATCH"})

    asyncio.run(run())


def test_zulu_and_other_offsets_are_invalid_timestamps():
    base = _bill("S-TS", 2, "2026-12-10T22:05:00+06:00")

    zulu = dict(base, ts="2026-12-10T16:05:00Z")
    assert validate_event_schema(zulu) == ("INVALID_FIELD", 400)

    other = dict(base, ts="2026-12-10T22:05:00+00:00")
    assert validate_event_schema(other) == ("INVALID_FIELD", 400)

    # The exact published format is accepted.
    assert validate_event_schema(base) is None
