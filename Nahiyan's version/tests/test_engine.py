"""End-to-end scenarios through the HTTP app (in-process)."""
import asyncio
import json
import os
import uuid

import httpx
import pytest

os.environ["NW_LLM"] = "0"
from nightwatch.server import app  # noqa: E402

CUST = {"id": "C-1", "segment": "SALARIED", "age_band": "26-35", "account_age_days": 900,
        "last_active_days": 1, "avg_monthly_out": 30000, "home_geo": "Rajshahi"}
CUST2 = dict(CUST, id="C-2")


def ts(minute: int, second: int = 0) -> str:
    from datetime import datetime, timedelta
    t = datetime.fromisoformat("2026-12-10T22:00:00+06:00") + timedelta(minutes=minute, seconds=second)
    return t.isoformat()


class Night:
    def __init__(self, client, rules, balance=100000, cap=5, gap=300, extra_accounts=()):
        self.c = client
        self.sid = f"T-{uuid.uuid4().hex[:8]}"
        self.seq = 0
        self.rules = rules
        self.accounts = [{"account_id": "A-1", "customer_id": "C-1", "balance": balance}] + list(extra_accounts)
        self.cap, self.gap = cap, gap

    def ev(self, typ, minute, seq=None, **kw):
        if seq is None:
            self.seq += 1
            seq = self.seq
        e = {"session_id": self.sid, "seq": seq, "type": typ, "ts": ts(minute), "received_at": ts(minute, 1)}
        e.update(kw)
        return e

    async def post(self, e):
        r = await self.c.post("/decide", content=json.dumps(e))
        return r.status_code, r.json()

    async def start(self):
        e = self.ev("SESSION_START", 0, config={
            "night_start": ts(0), "night_end": ts(300), "hold_capacity_per_hour": self.cap,
            "gap_timeout_ms": self.gap, "accounts": self.accounts,
            "rules": {"version": "T", "default": {"decision": "APPROVE", "reason": "NONE"}, "rules": self.rules}})
        return await self.post(e)

    def transfer(self, minute, amount, payee="X-1", first_seen=None, rail="NPSB", seq=None, cust=CUST, acct="A-1", **kw):
        return self.ev("TRANSFER", minute, seq=seq, customer=cust, account_id=acct, amount=amount, rail=rail,
                       device_id="D-1", geo="Dhaka",
                       counterparty={"account_id": payee, "bank": "B", "name": "N", "first_seen": first_seen}, **kw)


@pytest.fixture
def client():
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://t", timeout=10)


def run(coro):
    return asyncio.run(coro)


R_BIG_HOLD = {"id": "R1", "priority": 10, "enabled": True,
              "text": "If the amount is 50000 Taka or more, hold it for the analysts as an account takeover, and keep checking the rest."}
R_FREEZE = {"id": "R2", "priority": 5, "enabled": True,
            "text": "If the amount is 90000 Taka or more, decline it as an account takeover, freeze the account, and don't check any further rules."}


def test_validation_errors(client):
    async def go():
        async with client:
            n = Night(client, [])
            assert (await n.start())[0] == 200
            r = await client.post("/decide", content=b"{not json")
            assert (r.status_code, r.json()) == (400, {"error": "MALFORMED_JSON"})
            r = await client.post("/decide", content=b"[1,2]")
            assert r.json() == {"error": "MALFORMED_JSON"}
            bad = [
                (dict(n.transfer(1, 100, seq=2), amount=0), "INVALID_FIELD"),
                (dict(n.transfer(1, 100, seq=2), amount=10.5), "INVALID_FIELD"),
                (dict(n.transfer(1, 100, seq=2), amount=True), "INVALID_FIELD"),
                (dict(n.transfer(1, 100, seq=2), amount="100"), "INVALID_FIELD"),
                (dict(n.transfer(1, 100, seq=2), rail="SWIFT"), "INVALID_FIELD"),
                (dict(n.transfer(1, 100, seq=2), ts="2026-12-10 22:01:00"), "INVALID_FIELD"),
                (dict(n.transfer(1, 100, seq=2), amount=None), "MISSING_FIELD"),
                ({k: v for k, v in n.transfer(1, 100, seq=2).items() if k != "device_id"}, "MISSING_FIELD"),
                (dict(n.transfer(1, 100, seq=2), type="WIRE"), "UNKNOWN_TYPE"),
                (dict(n.transfer(1, 100, seq=2), session_id="nope"), "UNKNOWN_SESSION"),
                (dict(n.transfer(1, 100, seq=2), account_id="A-404"), "UNKNOWN_ACCOUNT"),
                (n.transfer(1, 100, seq=2, rail="INTERNAL", payee="A-404"), "UNKNOWN_ACCOUNT"),
            ]
            e = n.transfer(1, 100, seq=2)
            del e["counterparty"]["first_seen"]
            bad.append((e, "MISSING_FIELD"))
            for ev, code in bad:
                st, body = await n.post(ev)
                assert (st, body) == (400, {"error": code}), (ev, body)
            # an invalid event does not take its seq's turn
            st, body = await n.post(n.transfer(1, 100, seq=2))
            assert st == 200 and body["decision"] == "APPROVE" and body["balance_after"] == 99900
    run(go())


def test_duplicates_and_mismatch(client):
    async def go():
        async with client:
            n = Night(client, [R_BIG_HOLD])
            await n.start()
            e = n.transfer(1, 60000)
            first = await n.post(e)
            assert first[1]["decision"] == "HOLD"
            dup = dict(e, received_at=ts(5))           # re-delivery, later network time
            assert await n.post(dup) == first
            assert await n.post(dict(e, amount=1)) == (409, {"error": "PAYLOAD_MISMATCH"})
            # rules change: the duplicate still repeats the first answer
            await n.post(n.ev("RULES_UPDATE", 2, rules={"version": "T2", "default": {"decision": "APPROVE", "reason": "NONE"}, "rules": []}))
            assert await n.post(e) == first
    run(go())


def test_out_of_order_wave_is_reordered(client):
    async def go():
        async with client:
            rule = {"id": "R", "priority": 1, "enabled": True,
                    "text": "If the account has already sent 2 or more outgoing payments (transfers, MFS cash-outs, card payments or bill payments) in the 10 minutes before this one, decline it as mule activity and keep checking the rest."}
            n = Night(client, [rule])
            await n.start()
            a, b, c = n.transfer(1, 100), n.transfer(2, 100), n.transfer(3, 100)
            res = await asyncio.gather(n.post(c), n.post(b), n.post(a))
            rc, rb, ra = res
            assert ra[1]["facts"]["f.out_count_10m"] == 0
            assert rb[1]["facts"]["f.out_count_10m"] == 1
            assert rc[1]["decision"] == "DECLINE" and rc[1]["facts"]["f.out_count_10m"] == 2
    run(go())


def test_lost_event_gap_timeout_then_stale(client):
    async def go():
        async with client:
            n = Night(client, [], gap=300)
            await n.start()
            lost = n.transfer(1, 500)          # seq 2, never delivered in time
            after = n.transfer(2, 700)         # seq 3
            loop = asyncio.get_running_loop()
            t0 = loop.time()
            st, body = await n.post(after)
            assert st == 200 and body["balance_after"] == 100000 - 700
            assert loop.time() - t0 >= 0.25
            assert await n.post(lost) == (409, {"error": "STALE_SEQ"})
    run(go())


def test_rush_hour_never_overdraws(client):
    async def go():
        async with client:
            n = Night(client, [], balance=10000)
            await n.start()
            evs = [n.transfer(1 + i // 10, 1000) for i in range(30)]
            res = await asyncio.gather(*(n.post(e) for e in reversed(evs)))
            res = list(reversed(res))
            decisions = [r[1]["decision"] for r in res]
            assert decisions[:10] == ["APPROVE"] * 10
            assert all(r[1]["reason_codes"] == ["INSUFFICIENT_FUNDS"] for r in res[10:])
            assert [r[1]["balance_after"] for r in res[:10]] == [10000 - 1000 * (i + 1) for i in range(10)]
    run(go())


def test_hold_capacity_per_hour(client):
    async def go():
        async with client:
            n = Night(client, [R_BIG_HOLD], balance=1000000, cap=1)
            await n.start()
            a = await n.post(n.transfer(1, 60000))
            b = await n.post(n.transfer(2, 60000))
            c = await n.post(n.transfer(61, 60000))   # next Dhaka hour
            assert a[1]["decision"] == "HOLD"
            assert b[1]["decision"] == "APPROVE" and b[1]["reason_codes"] == ["HOLD_CAPACITY_EXCEEDED"]
            assert b[1]["matched_rules"] == ["R1"]
            assert c[1]["decision"] == "HOLD"
            assert c[1]["balance_after"] == 1000000 - 180000
    run(go())


def test_freeze_and_money_in(client):
    async def go():
        async with client:
            n = Night(client, [R_FREEZE, R_BIG_HOLD], balance=200000)
            await n.start()
            st, d = await n.post(n.transfer(1, 95000))
            assert d["decision"] == "DECLINE" and d["actions"] == [{"type": "FREEZE", "account_id": "A-1"}]
            assert d["matched_rules"] == ["R2"]  # stop: R1 never evaluated
            st, d = await n.post(n.transfer(2, 10))
            assert d["reason_codes"] == ["ACCOUNT_FROZEN"] and d["balance_after"] == 200000
            st, d = await n.post(n.ev("SALARY_CREDIT", 3, customer=CUST, account_id="A-1", amount=5000, source="ACME"))
            assert d["decision"] == "APPROVE" and d["balance_after"] == 205000
    run(go())


def test_verdicts_and_internal_credit(client):
    async def go():
        async with client:
            other = {"account_id": "A-2", "customer_id": "C-2", "balance": 0}
            n = Night(client, [R_BIG_HOLD], balance=200000, extra_accounts=[other])
            await n.start()
            _, h1 = await n.post(n.transfer(1, 60000, rail="INTERNAL", payee="A-2"))   # seq 2 HOLD
            _, h2 = await n.post(n.transfer(2, 70000, payee="X-9"))                     # seq 3 HOLD
            assert h1["decision"] == h2["decision"] == "HOLD" and h2["balance_after"] == 70000
            await n.post(n.ev("ANALYST_VERDICT", 3, ref_seq=2, verdict="LEGIT"))
            await n.post(n.ev("ANALYST_VERDICT", 4, ref_seq=3, verdict="FRAUD"))
            await n.post(n.ev("ANALYST_VERDICT", 5, ref_seq=3, verdict="LEGIT"))      # already resolved
            _, d = await n.post(n.transfer(6, 10, cust=CUST2, acct="A-2", payee="X-5"))
            assert d["balance_after"] == 60000 - 10                                     # receiver credited on LEGIT
            _, d = await n.post(n.transfer(7, 10))
            assert d["balance_after"] == 200000 - 60000 + 0 - 10                        # FRAUD released 70000
    run(go())


def test_confirmed_fraud_fact(client):
    async def go():
        async with client:
            rule = {"id": "RF", "priority": 1, "enabled": True,
                    "text": "If the payee has been confirmed as a fraudster by the analysts, decline it as mule activity and don't check any further rules."}
            n = Night(client, [rule], balance=100000)
            await n.start()
            _, d = await n.post(n.transfer(1, 100, payee="X-7"))
            assert d["facts"] == {"counterparty.confirmed_fraud": False}
            await n.post(n.ev("ANALYST_VERDICT", 2, ref_seq=2, verdict="FRAUD"))
            _, d = await n.post(n.transfer(3, 100, payee="X-7"))
            assert d["decision"] == "DECLINE" and d["facts"] == {"counterparty.confirmed_fraud": True}
            _, d = await n.post(n.ev("BILL_PAY", 4, customer=CUST, account_id="A-1", amount=10, biller_category="GAS"))
            assert d["decision"] == "APPROVE" and d["facts"] == {"counterparty.confirmed_fraud": None}
    run(go())


def test_combination_severity_and_reasons(client):
    async def go():
        async with client:
            rules = [
                {"id": "B", "priority": 20, "enabled": True,
                 "text": "If the amount is 1000 Taka or more, decline it as mule activity and keep checking the rest."},
                {"id": "A", "priority": 20, "enabled": True,
                 "text": "If the amount is 500 Taka or more, hold it as an account takeover and keep checking the rest."},
                {"id": "C", "priority": 30, "enabled": False,
                 "text": "If the customer has failed to log in 1 or more times in the 20 minutes before this event, approve it with no fraud reason and keep checking the rest."},
            ]
            n = Night(client, rules)
            await n.start()
            _, d = await n.post(n.transfer(1, 2000))
            assert d["matched_rules"] == ["A", "B"]                  # priority tie -> id order
            assert d["decision"] == "DECLINE"
            assert d["reason_codes"] == ["MULE_ACTIVITY"]            # only the winning DECLINE rule's reason
            assert d["facts"] == {}                                    # event.* not echoed, disabled rule ignored
    run(go())


def test_isolation_between_nights(client):
    async def go():
        async with client:
            n1 = Night(client, [], balance=1000)
            n2 = Night(client, [], balance=1000)
            await n1.start()
            await n2.start()
            _, a = await n1.post(n1.transfer(1, 900))
            _, b = await n2.post(n2.transfer(1, 900))
            assert a["balance_after"] == b["balance_after"] == 100
    run(go())


def test_nan_is_malformed_and_compile_endpoint(client):
    async def go():
        async with client:
            r = await client.post("/decide", content=b'{"seq": NaN}')
            assert (r.status_code, r.json()) == (400, {"error": "MALFORMED_JSON"})
            r = await client.post("/compile", content=json.dumps({"text": R_FREEZE["text"]}))
            item = r.json()["rules"][0]
            assert item["confidence"] == "exact"
            assert item["then"] == {"decision": "DECLINE", "reason": "ACCOUNT_TAKEOVER", "freeze": True}
            assert item["rendered"] == "event.amount >= 90000" and item["reads"] == ["event.amount"]
    run(go())


def test_explanation_shows_evidence(client):
    async def go():
        async with client:
            n = Night(client, [R_FREEZE, R_BIG_HOLD], balance=200000)
            await n.start()
            _, d = await n.post(n.transfer(1, 95000))
            assert "R2 matched: [event.amount=95000 >= 90000: yes]" in d["explanation"]
            assert "R2 stops evaluation" in d["explanation"]
    run(go())
