"""Optional Claude fallback for rule texts the deterministic parser is unsure about.

Enabled when ANTHROPIC_API_KEY (or another SDK credential) is set and NW_LLM != "0".
The answer is validated structurally before use; on any failure we return None
and the caller keeps its best deterministic result.
"""
from __future__ import annotations

import json
import logging
import os
import re
from typing import Any, Optional

from .keywords import DECISIONS, FRAUD_REASONS, OPERATORS
from .prompt import SYSTEM_PROMPT

log = logging.getLogger("nightwatch.llm")

MODEL = os.getenv("NW_LLM_MODEL", "claude-opus-5-5")
EFFORT = os.getenv("NW_LLM_EFFORT", "low")
_client = None


def enabled() -> bool:
    if os.getenv("NW_LLM", "1") == "0":
        return False
    return bool(os.getenv("ANTHROPIC_API_KEY") or os.getenv("ANTHROPIC_AUTH_TOKEN"))


def _get_client():
    global _client
    if _client is None:
        import anthropic
        _client = anthropic.AsyncAnthropic(max_retries=1, timeout=12.0)
    return _client


def _extract_json(text: str) -> Optional[dict]:
    text = text.strip()
    text = re.sub(r"^```(?:json)?\s*|\s*```$", "", text)
    a, b = text.find("{"), text.rfind("}")
    if a < 0 or b <= a:
        return None
    try:
        obj = json.loads(text[a:b + 1])
    except json.JSONDecodeError:
        return None
    return obj if isinstance(obj, dict) else None


def _valid_cond(c: Any, depth: int = 0) -> bool:
    if depth > 8 or not isinstance(c, dict):
        return False
    if "all" in c or "any" in c:
        k = "all" if "all" in c else "any"
        return isinstance(c[k], list) and all(_valid_cond(x, depth + 1) for x in c[k])
    if "not" in c:
        return _valid_cond(c["not"], depth + 1)
    if not isinstance(c.get("fact"), str) or c.get("op") not in OPERATORS:
        return False
    op, v = c["op"], c.get("value")
    if op in ("in", "not_in") and not isinstance(v, list):
        return False
    if op == "contains_any" and not (isinstance(v, list) and all(isinstance(x, str) for x in v)):
        return False
    return True


def validate_compiled(obj: Any) -> Optional[dict]:
    if not isinstance(obj, dict) or not _valid_cond(obj.get("when")):
        return None
    then = obj.get("then")
    if not isinstance(then, dict) or then.get("decision") not in DECISIONS:
        return None
    reason = then.get("reason", "NONE")
    if reason not in FRAUD_REASONS:
        return None
    freeze = bool(then.get("freeze", False)) and then["decision"] == "DECLINE"
    stop = obj.get("stop")
    if not isinstance(stop, bool):
        return None
    return {"when": obj["when"], "then": {"decision": then["decision"], "reason": reason, "freeze": freeze}, "stop": stop}


async def llm_compile(text: str) -> Optional[dict]:
    if not enabled():
        return None
    import anthropic
    client = _get_client()
    kwargs = dict(
        model=MODEL,
        max_tokens=8000,
        system=[{"type": "text", "text": SYSTEM_PROMPT, "cache_control": {"type": "ephemeral"}}],
        messages=[{"role": "user", "content": f"Text: {json.dumps(text, ensure_ascii=False)}"}],
        output_config={"effort": EFFORT},
    )
    for attempt in range(2):
        try:
            try:
                resp = await client.beta.messages.create(
                    betas=["server-side-fallback-2026-07-01"], fallbacks="default", **kwargs)
            except (TypeError, anthropic.BadRequestError):
                resp = await client.messages.create(**kwargs)
        except anthropic.RateLimitError:
            log.warning("LLM rate limited")
            continue
        except anthropic.APIStatusError as e:
            log.warning("LLM API error %s", e.status_code)
            return None
        except anthropic.APIConnectionError:
            log.warning("LLM connection error")
            return None
        if resp.stop_reason == "refusal":
            return None
        txt = "".join(getattr(b, "text", "") for b in resp.content if getattr(b, "type", "") == "text")
        out = validate_compiled(_extract_json(txt))
        if out is not None:
            return out
        log.warning("LLM returned an invalid rule (attempt %d): %s", attempt + 1, txt[:300])
    return None
