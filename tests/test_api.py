import asyncio

import httpx

from app.main import app


def test_http_errors_400_409_422_and_session_isolation():
    async def run():
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            # Malformed JSON -> 400 MALFORMED_JSON (never FastAPI 422!)
            r = await client.post("/decide", content=b"{bad json", headers={"Content-Type": "application/json"})
            assert r.status_code == 400 and r.json() == {"error": "MALFORMED_JSON"}

            r = await client.post("/decide", content=b"[]", headers={"Content-Type": "application/json"})
            assert r.status_code == 400 and r.json() == {"error": "MALFORMED_JSON"}

            r = await client.post("/decide", content=b'{"a": NaN}', headers={"Content-Type": "application/json"})
            assert r.status_code == 400 and r.json() == {"error": "MALFORMED_JSON"}

            # Unknown session
            r = await client.post(
                "/decide",
                json={
                    "session_id": "NOPE",
                    "seq": 2,
                    "type": "SESSION_END",
                    "ts": "2026-12-10T22:00:00+06:00",
                    "received_at": "2026-12-10T22:00:00+06:00",
                },
            )
            assert r.status_code == 400 and r.json() == {"error": "UNKNOWN_SESSION"}

            # Session with uncompilable SESSION_START -> 422 takes seq 1 turn, duplicate returns 422, fallback default runs
            bad_start = {
                "session_id": "S-BAD-RULES",
                "seq": 1,
                "type": "SESSION_START",
                "ts": "2026-12-10T22:00:00+06:00",
                "received_at": "2026-12-10T22:00:00+06:00",
                "config": {
                    "night_start": "2026-12-10T22:00:00+06:00",
                    "night_end": "2026-12-11T04:00:00+06:00",
                    "hold_capacity_per_hour": 2,
                    "gap_timeout_ms": 1500,
                    "accounts": [{"account_id": "A-1", "customer_id": "C-1", "balance": 5000}],
                    "rules": {
                        "version": "R-BAD",
                        "default": {"decision": "HOLD", "reason": "MULE_ACTIVITY"},
                        "rules": [{"id": "R-0", "priority": 1, "enabled": True, "text": "gibberish without outcome"}],
                    },
                },
            }
            # A text with no outcome at all is genuinely uncompilable -> 422 takes
            # seq 1's turn; a duplicate repeats the 422.
            r1 = await client.post("/decide", json=bad_start)
            assert r1.status_code == 422 and r1.json() == {"error": "COMPILATION_FAILED"}
            r1_dup = await client.post("/decide", json=bad_start)
            assert r1_dup.status_code == 422 and r1_dup.json() == {"error": "COMPILATION_FAILED"}

            # Unknown account on INTERNAL transfer counterparty -> 400 UNKNOWN_ACCOUNT
            r_unk_acc = await client.post(
                "/decide",
                json={
                    "session_id": "S-BAD-RULES",
                    "seq": 2,
                    "type": "TRANSFER",
                    "ts": "2026-12-10T22:05:00+06:00",
                    "received_at": "2026-12-10T22:05:00+06:00",
                    "customer": {
                        "id": "C-1",
                        "segment": "SALARIED",
                        "age_band": "26-35",
                        "account_age_days": 100,
                        "last_active_days": 1,
                        "avg_monthly_out": 1000,
                        "home_geo": "Dhaka",
                    },
                    "account_id": "A-1",
                    "amount": 500,
                    "rail": "INTERNAL",
                    "device_id": "D-1",
                    "geo": "Dhaka",
                    "counterparty": {"account_id": "A-999", "bank": "Byte", "name": "X", "first_seen": None},
                },
            )
            assert r_unk_acc.status_code == 400 and r_unk_acc.json() == {"error": "UNKNOWN_ACCOUNT"}

            # Valid seq 2 still uses seq 2 (400 did not consume seq 2!) and hits default HOLD
            r_ok2 = await client.post(
                "/decide",
                json={
                    "session_id": "S-BAD-RULES",
                    "seq": 2,
                    "type": "BILL_PAY",
                    "ts": "2026-12-10T22:06:00+06:00",
                    "received_at": "2026-12-10T22:06:00+06:00",
                    "customer": {
                        "id": "C-1",
                        "segment": "SALARIED",
                        "age_band": "26-35",
                        "account_age_days": 100,
                        "last_active_days": 1,
                        "avg_monthly_out": 1000,
                        "home_geo": "Dhaka",
                    },
                    "account_id": "A-1",
                    "amount": 500,
                    "biller_category": "ELECTRICITY",
                },
            )
            assert r_ok2.status_code == 200
            assert r_ok2.json()["decision"] == "HOLD"
            assert r_ok2.json()["reason_codes"] == ["MULE_ACTIVITY"]
            assert r_ok2.json()["balance_after"] == 4500

    asyncio.run(run())
