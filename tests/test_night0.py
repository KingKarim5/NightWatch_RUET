import asyncio
import json
from pathlib import Path

import httpx
from fastapi.testclient import TestClient

from app.main import app


def _assert_delivery_matches(resp_status: int, body: dict, expected: dict, expected_status: int) -> None:
    assert resp_status == expected_status
    for key in ("decision", "reason_codes", "matched_rules", "actions", "balance_after", "facts"):
        if key in expected:
            assert body.get(key) == expected[key]
    if "balance_after" in expected:
        assert isinstance(body.get("explanation"), str) and len(body["explanation"]) > 0


def test_night_0_exact_replay_async_with_real_ooo_wave():
    data = json.loads(Path("problem_set/Night_Watch_Night_0.json").read_text())
    deliveries = data["deliveries"]

    async def run():
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            health = await client.get("/health")
            assert health.status_code == 200
            assert health.json() == {"status": "ok"}

            # Replay deliveries faithfully: seq=1 alone first, then seq=2, then OOO wave [4, 3] concurrently, then seq=5..7!
            i = 0
            while i < len(deliveries):
                d = deliveries[i]
                if d["wave"] == "ooo":
                    block_id = d["block"]
                    wave_items = []
                    while i < len(deliveries) and deliveries[i].get("wave") == "ooo" and deliveries[i].get("block") == block_id:
                        wave_items.append(deliveries[i])
                        i += 1
                    tasks = [
                        asyncio.create_task(client.post("/decide", json=item["event"]))
                        for item in wave_items
                    ]
                    responses = await asyncio.gather(*tasks)
                    for item, resp in zip(wave_items, responses):
                        _assert_delivery_matches(resp.status_code, resp.json(), item["body"], item["status"])
                else:
                    resp = await client.post("/decide", json=d["event"])
                    _assert_delivery_matches(resp.status_code, resp.json(), d["body"], d["status"])
                    i += 1

    asyncio.run(run())


def test_night_0_sync_testclient_health():
    with TestClient(app) as client:
        r = client.get("/health")
        assert r.status_code == 200
        assert r.json() == {"status": "ok"}
