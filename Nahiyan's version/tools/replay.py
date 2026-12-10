"""Replay a Night Watch night file against a service and grade it like the grader does.

    python tools/replay.py problem_set/Night_Watch_Night_0.json              # in-process
    python tools/replay.py problem_set/Night_Watch_Night_0.json --url https://your.app

Deliveries with wave "seq" are sent one at a time; consecutive deliveries of an
"ooo" wave block are sent concurrently in the wave's order with a small stagger.
"""
from __future__ import annotations

import argparse
import asyncio
import json
import sys
import uuid
from pathlib import Path

import httpx

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

GRADED = ("decision", "reason_codes", "matched_rules", "actions", "balance_after")


def compare(exp_status: int, exp: dict, got_status: int, got: dict) -> list[str]:
    errs = []
    if exp_status != got_status:
        errs.append(f"status {got_status} != {exp_status}")
    if "error" in exp:
        if got.get("error") != exp["error"]:
            errs.append(f"error {got.get('error')} != {exp['error']}")
        return errs
    for k in GRADED:
        if k in exp and exp.get(k) != got.get(k):
            errs.append(f"{k}: {got.get(k)!r} != {exp.get(k)!r}")
    for k, v in (exp.get("facts") or {}).items():
        gv = (got.get("facts") or {}).get(k, None)
        if gv != v or type(gv) is not type(v):
            errs.append(f"facts[{k}]: {gv!r} != {v!r}")
    return errs


async def replay(night: dict, client: httpx.AsyncClient, fresh_session: bool = True, verbose: bool = True) -> tuple[int, int]:
    sid = None
    if fresh_session:
        sid = f"R-{uuid.uuid4().hex[:8]}"
    dels = night["deliveries"]
    waves = night.get("waves", [])
    checks = passed = 0

    async def send(d: dict, delay: float = 0.0):
        if delay:
            await asyncio.sleep(delay)
        ev = dict(d["event"])
        if sid and "session_id" in ev:
            ev["session_id"] = sid
        r = await client.post("/decide", content=json.dumps(ev))
        try:
            body = r.json()
        except ValueError:
            body = {"_raw": r.text}
        return d, r.status_code, body

    i = 0
    while i < len(dels):
        d = dels[i]
        if d.get("wave") == "ooo":
            block = d.get("block", 0)
            group = []
            while i < len(dels) and dels[i].get("wave") == "ooo" and dels[i].get("block", 0) == block:
                group.append(dels[i])
                i += 1
            order = waves[block]["order"] if block < len(waves) else [g["event"]["seq"] for g in group]
            by_seq = {g["event"]["seq"]: g for g in group}
            ordered = [by_seq[s] for s in order if s in by_seq] + [g for g in group if g["event"]["seq"] not in order]
            results = await asyncio.gather(*(send(g, 0.03 * k) for k, g in enumerate(ordered)))
        else:
            results = [await send(d)]
            i += 1
        for d, st, body in results:
            errs = compare(d["status"], d["body"], st, body)
            n = 1 + sum(1 for k in GRADED if k in d["body"]) + len(d["body"].get("facts") or {})
            checks += n
            passed += n - min(n, len(errs))
            if verbose:
                tag = "OK " if not errs else "BAD"
                print(f"{tag} seq={d['event'].get('seq')} {d['event'].get('type')}: {st} {json.dumps(body)[:160]}")
                for e in errs:
                    print("     ", e)
    return passed, checks


async def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("files", nargs="+")
    ap.add_argument("--url", default=None)
    ap.add_argument("--quiet", action="store_true")
    a = ap.parse_args()
    if a.url:
        client = httpx.AsyncClient(base_url=a.url, timeout=10)
    else:
        from nightwatch.server import app
        client = httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://local", timeout=10)
    tot_p = tot_c = 0
    async with client:
        for f in a.files:
            night = json.loads(Path(f).read_text(encoding="utf-8"))
            p, c = await replay(night, client, verbose=not a.quiet)
            print(f"== {f}: {p}/{c} checks passed")
            tot_p += p
            tot_c += c
    print(f"TOTAL {tot_p}/{tot_c}")
    sys.exit(0 if tot_p == tot_c else 1)


if __name__ == "__main__":
    asyncio.run(main())
