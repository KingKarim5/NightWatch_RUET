import asyncio
import time

from app.session import SessionManager


def _start(sid="S-1", gap=150, balance=10000):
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
            "gap_timeout_ms": gap,
            "accounts": [{"account_id": "A-1", "customer_id": "C-1", "balance": balance}],
            "rules": {
                "version": "R-1",
                "default": {"decision": "APPROVE", "reason": "NONE"},
                "rules": [],
            },
        },
    }


def _cust():
    return {
        "id": "C-1",
        "segment": "SALARIED",
        "age_band": "26-35",
        "account_age_days": 10,
        "last_active_days": 1,
        "avg_monthly_out": 0,
        "home_geo": "Dhaka",
    }


def test_ooo_wave_chained_gaps_stale_seq_and_idempotency():
    async def run():
        mgr = SessionManager()
        assert (await mgr.handle_event(_start(gap=150)))[0] == 200

        # seq 4 arrives while seq 2 & 3 missing; seq 6 arrives 30ms later -> chained gaps resolve in ~180ms total, not 300ms
        ev4 = {
            "session_id": "S-1",
            "seq": 4,
            "type": "SIM_SWAP",
            "ts": "2026-12-10T22:04:00+06:00",
            "received_at": "2026-12-10T22:04:00+06:00",
            "customer": _cust(),
        }
        ev6 = dict(ev4, seq=6, ts="2026-12-10T22:06:00+06:00", received_at="2026-12-10T22:06:00+06:00")

        t0 = time.monotonic()
        t4 = asyncio.create_task(mgr.handle_event(ev4))
        await asyncio.sleep(0.03)
        t6 = asyncio.create_task(mgr.handle_event(ev6))
        r4, r6 = await asyncio.gather(t4, t6)
        elapsed = time.monotonic() - t0

        assert r4[0] == 200 and r6[0] == 200
        assert elapsed < 0.25

        # Late seq 3 -> 409 STALE_SEQ
        ev3 = dict(ev4, seq=3, ts="2026-12-10T22:03:00+06:00", received_at="2026-12-10T22:03:00+06:00")
        assert await mgr.handle_event(ev3) == (409, {"error": "STALE_SEQ"})

        # Duplicate seq 4 -> exact cached response; mismatch seq 4 -> 409 PAYLOAD_MISMATCH
        assert await mgr.handle_event(ev4) == r4
        assert await mgr.handle_event(
            dict(
                ev4,
                ts="2026-12-10T22:04:01+06:00",
                received_at="2026-12-10T22:04:02+06:00",
            )
        ) == (
            409,
            {"error": "PAYLOAD_MISMATCH"},
        )

    asyncio.run(run())


def test_duplicate_while_pending_and_400_non_blocking():
    async def run():
        mgr = SessionManager()
        assert (await mgr.handle_event(_start(gap=200)))[0] == 200

        ev3 = {
            "session_id": "S-1",
            "seq": 3,
            "type": "SIM_SWAP",
            "ts": "2026-12-10T22:03:00+06:00",
            "received_at": "2026-12-10T22:03:00+06:00",
            "customer": _cust(),
        }
        t3a = asyncio.create_task(mgr.handle_event(ev3))
        await asyncio.sleep(0.02)
        # Duplicate while seq 3 is buffered waiting for seq 2
        t3b = asyncio.create_task(mgr.handle_event(dict(ev3)))
        # Invalid 400 on seq 2 returns immediately without consuming seq 2!
        bad2 = {"session_id": "S-1", "seq": 2, "type": "LOGIN", "ts": "2026-12-10T22:02:00+06:00", "received_at": "2026-12-10T22:02:00+06:00"}
        assert await mgr.handle_event(bad2) == (400, {"error": "MISSING_FIELD"})
        # Valid seq 2 arrives and unblocks both 3a and 3b immediately!
        ev2 = dict(ev3, seq=2, ts="2026-12-10T22:02:00+06:00", received_at="2026-12-10T22:02:00+06:00")
        assert (await mgr.handle_event(ev2))[0] == 200
        r3a, r3b = await asyncio.gather(t3a, t3b)
        assert r3a == r3b and r3a[0] == 200

    asyncio.run(run())


def test_rush_hour_30_concurrent_withdrawals_no_double_spend():
    async def run():
        mgr = SessionManager()
        # Opening balance 10000; 30 concurrent BILL_PAY requests of 1000 each -> exactly 10 APPROVE, 20 INSUFFICIENT_FUNDS
        assert (await mgr.handle_event(_start(sid="S-RUSH", gap=500, balance=10000)))[0] == 200
        tasks = []
        for i in range(2, 32):
            ev = {
                "session_id": "S-RUSH",
                "seq": i,
                "type": "BILL_PAY",
                "ts": f"2026-12-10T22:00:{i:02d}+06:00",
                "received_at": f"2026-12-10T22:00:{i:02d}+06:00",
                "customer": _cust(),
                "account_id": "A-1",
                "amount": 1000,
                "biller_category": "ELECTRICITY",
            }
            tasks.append(asyncio.create_task(mgr.handle_event(ev)))
        results = await asyncio.gather(*tasks)
        decisions = [body["decision"] for _, body in results]
        assert decisions[:10] == ["APPROVE"] * 10
        assert decisions[10:] == ["DECLINE"] * 20
        assert all(body["reason_codes"] == ["INSUFFICIENT_FUNDS"] for _, body in results[10:])

    asyncio.run(run())
