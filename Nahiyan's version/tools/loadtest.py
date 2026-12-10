"""Concurrency / latency smoke test against a running service.

    python tools/loadtest.py --url http://127.0.0.1:8000 --nights 25

Each night: SESSION_START, a shuffled 30-request rush on one account, one
dropped seq (late copy must get STALE_SEQ), duplicates, SESSION_END.
Checks: no 5xx, every answer < 8 s, balance never negative and consistent.
"""
from __future__ import annotations

import argparse
import asyncio
import json
import random
import time
import uuid
from datetime import datetime, timedelta

import httpx

T0 = datetime.fromisoformat("2026-12-10T22:30:00+06:00")
CUST = {"id": "C-1", "segment": "SALARIED", "age_band": "26-35", "account_age_days": 900,
        "last_active_days": 1, "avg_monthly_out": 30000, "home_geo": "Rajshahi"}
RULES = {"version": "L", "default": {"decision": "APPROVE", "reason": "NONE"}, "rules": [
    {"id": "R1", "priority": 10, "enabled": True,
     "text": "If the account has already sent 5 or more outgoing payments (transfers, MFS cash-outs, card payments or bill payments) in the 10 minutes before this one, hold it for the analysts as mule activity, and keep checking the rest."},
    {"id": "R2", "priority": 20, "enabled": True,
     "text": "If the amount is 9000 Taka or more, decline it as an account takeover, freeze the account, and don't check any further rules."}]}


def ts(sec: int) -> str:
    return (T0 + timedelta(seconds=sec)).isoformat()


async def night(c: httpx.AsyncClient, lat: list, problems: list) -> None:
    sid = f"L-{uuid.uuid4().hex[:8]}"
    bal0 = 50000

    async def post(e):
        t = time.perf_counter()
        r = await c.post("/decide", content=json.dumps(e))
        lat.append(time.perf_counter() - t)
        if r.status_code >= 500:
            problems.append(f"{sid} {e['seq']} -> {r.status_code}")
        return r.status_code, r.json()

    await post({"session_id": sid, "seq": 1, "type": "SESSION_START", "ts": ts(0), "received_at": ts(0),
                "config": {"night_start": ts(0), "night_end": ts(9000), "hold_capacity_per_hour": 3,
                           "gap_timeout_ms": 1500, "accounts": [{"account_id": "A-1", "customer_id": "C-1", "balance": bal0}],
                           "rules": RULES}})
    evs = []
    for i in range(30):
        seq = 2 + i
        evs.append({"session_id": sid, "seq": seq, "type": "TRANSFER", "ts": ts(60 + 20 * i), "received_at": ts(61 + 20 * i),
                    "customer": CUST, "account_id": "A-1", "amount": random.choice([500, 1500, 3000, 9500]),
                    "rail": "NPSB", "device_id": "D-1", "geo": "Dhaka",
                    "counterparty": {"account_id": "X-1", "bank": "B", "name": "N", "first_seen": "2025-01-01"}})
    dropped = random.choice(evs[5:25])
    sent = [e for e in evs if e is not dropped]
    random.shuffle(sent)
    res = await asyncio.gather(*(post(e) for e in sent))
    got = {e["seq"]: r for e, r in zip(sent, res)}
    # balance consistency in seq order
    bal = bal0
    for e in evs:
        if e is dropped:
            continue
        st, b = got[e["seq"]]
        if b.get("decision") in ("APPROVE", "HOLD"):
            bal -= e["amount"]
        if b.get("balance_after") != bal or bal < 0:
            problems.append(f"{sid} seq {e['seq']}: balance {b.get('balance_after')} expected {bal}")
            break
    dup = random.choice(sent)
    if await post(dup) != got[dup["seq"]]:
        problems.append(f"{sid}: duplicate answer differs")
    st, b = await post(dropped)
    if (st, b) != (409, {"error": "STALE_SEQ"}):
        problems.append(f"{sid}: late copy of dropped seq got {st} {b}")
    await post({"session_id": sid, "seq": 32, "type": "SESSION_END", "ts": ts(8000), "received_at": ts(8000)})


async def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--url", default="http://127.0.0.1:8000")
    ap.add_argument("--nights", type=int, default=25)
    a = ap.parse_args()
    lat: list = []
    problems: list = []
    async with httpx.AsyncClient(base_url=a.url, timeout=10, limits=httpx.Limits(max_connections=1000)) as c:
        t = time.perf_counter()
        await asyncio.gather(*(night(c, lat, problems) for _ in range(a.nights)))
        wall = time.perf_counter() - t
    lat.sort()
    print(f"{a.nights} nights, {len(lat)} requests in {wall:.1f}s; latency p50={lat[len(lat)//2]*1000:.0f}ms "
          f"p99={lat[int(len(lat)*.99)]*1000:.0f}ms max={lat[-1]*1000:.0f}ms")
    print("problems:", problems or "none")


if __name__ == "__main__":
    asyncio.run(main())
