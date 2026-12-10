"""Compiler wiring: parser first, LLM for what the parser cannot read, outcome words always deterministic."""
import asyncio

from nightwatch import compiler, llm
from nightwatch.llm import _extract_json, validate_compiled

HARD = ("Decline it as mule activity and don't check any further rules whenever the payee's account sits in a "
        "risk tier the desk calls \"red\".")


def test_llm_used_when_parser_fails(monkeypatch):
    calls = []

    async def fake(text):
        calls.append(text)
        # deliberately wrong outcome: the deterministic outcome reading must win
        return {"when": {"fact": "undefined.risk_tier", "op": "eq", "value": "red"},
                "then": {"decision": "HOLD", "reason": "NONE", "freeze": False}, "stop": False}

    monkeypatch.setattr(llm, "enabled", lambda: True)
    monkeypatch.setattr(llm, "llm_compile", fake)
    compiler.CACHE.clear()

    async def go():
        job = compiler.RulesetJob({"version": "X", "default": {"decision": "APPROVE", "reason": "NONE"},
                                   "rules": [{"id": "H", "priority": 1, "enabled": True, "text": HARD},
                                             {"id": "D", "priority": 2, "enabled": False, "text": "gibberish"}]})
        await job.ready(5)
        return job

    job = asyncio.run(go())
    rule = job.rules[0]
    assert rule["source"] == "llm"
    assert rule["when"] == {"fact": "undefined.risk_tier", "op": "eq", "value": "red"}
    assert rule["then"] == {"decision": "DECLINE", "reason": "MULE_ACTIVITY", "freeze": False}
    assert rule["stop"] is True
    assert calls == [HARD]                 # disabled rule never compiled
    assert job.rules[1]["when"] is None
    # second night with the same text: served from cache, no new call
    asyncio.run(go())
    assert calls == [HARD]


def test_validate_and_extract():
    raw = '```json\n{"when":{"all":[{"fact":"event.amount","op":"gte","value":5}]},"then":{"decision":"HOLD","reason":"NONE"},"stop":false}\n```'
    out = validate_compiled(_extract_json(raw))
    assert out["then"]["freeze"] is False and out["stop"] is False
    assert validate_compiled({"when": {"fact": "x", "op": "bogus", "value": 1},
                              "then": {"decision": "HOLD", "reason": "NONE"}, "stop": False}) is None
    assert validate_compiled({"when": {"fact": "x", "op": "in", "value": 1},
                              "then": {"decision": "HOLD", "reason": "NONE"}, "stop": False}) is None


def test_late_llm_answer_never_changes_a_sealed_ruleset(monkeypatch):
    """A ruleset is sealed when first read: a slow LLM answer goes to the cache only."""
    gate = {}

    async def slow(text):
        await gate["ev"].wait()
        return {"when": {"fact": "event.amount", "op": "gte", "value": 1},
                "then": {"decision": "HOLD", "reason": "NONE", "freeze": False}, "stop": False}

    monkeypatch.setattr(llm, "enabled", lambda: True)
    monkeypatch.setattr(llm, "llm_compile", slow)
    monkeypatch.setattr(compiler, "LLM_WAIT_S", 0.05)
    compiler.CACHE.clear()

    async def go():
        gate["ev"] = asyncio.Event()
        job = compiler.RulesetJob({"version": "S", "default": {"decision": "APPROVE", "reason": "NONE"},
                                   "rules": [{"id": "H", "priority": 1, "enabled": True, "text": HARD}]})
        t0 = asyncio.get_running_loop().time()
        await job.ready(7)                        # bounded by LLM_WAIT_S, not by the request budget
        assert asyncio.get_running_loop().time() - t0 < 1
        before = dict(job.rules[0])
        gate["ev"].set()
        await asyncio.sleep(0.05)
        assert job.rules[0]["when"] == before["when"]     # same meaning for the rest of the night
        assert HARD in compiler.CACHE                     # but the next night gets the answer
    asyncio.run(go())
    compiler.CACHE.clear()
