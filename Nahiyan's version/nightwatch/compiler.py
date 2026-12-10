"""Ruleset compilation: deterministic parser first, Claude for the hard cases.

* exact parse            -> used immediately (no network, fully deterministic)
* loose parse            -> used at once, replaced by a validated LLM answer if one arrives
* parse failure          -> LLM; if that fails too, the rule is skipped (never matches)

Compiled texts are cached process-wide and in-flight LLM calls are shared, so the
many concurrent nights that reuse a ruleset pay for each text once. Compilation
runs in the background: the ACK goes out at once and only a money event that
needs the rules waits for them (bounded by its own time budget).
"""
from __future__ import annotations

import asyncio
import logging
from typing import Any, Optional

from . import llm
from .nlrules import ParseError, compile_text, outcome_of

log = logging.getLogger("nightwatch.compiler")

CACHE: dict[str, dict] = {}                 # text -> compiled (final)
INFLIGHT: dict[str, asyncio.Task] = {}      # text -> LLM task


def _final(text: str) -> Optional[dict]:
    return CACHE.get(text)


async def _llm_for(text: str, parsed: Optional[dict]) -> Optional[dict]:
    task = INFLIGHT.get(text)
    if task is None:
        task = asyncio.ensure_future(llm.llm_compile(text))
        INFLIGHT[text] = task
    try:
        out = await asyncio.shield(task)
    finally:
        if task.done():
            INFLIGHT.pop(text, None)
    if out is None:
        return None
    # the outcome words are fixed vocabulary: trust the deterministic reading of them
    oc = outcome_of(text)
    if oc is not None:
        out = dict(out, then=oc[0], stop=oc[1])
    if parsed is not None and parsed["when"] != out["when"]:
        log.info("LLM overrides loose parse for %r\n  parser: %s\n  llm:    %s", text[:80], parsed["when"], out["when"])
    return out


class RulesetJob:
    def __init__(self, ruleset: dict, previous: Optional["RulesetJob"] = None):
        self.version = ruleset.get("version")
        d = ruleset.get("default") or {}
        self.default = {"decision": d.get("decision") or "APPROVE", "reason": d.get("reason") or "NONE"}
        self.rules: list[dict[str, Any]] = []
        waits = []
        for raw in ruleset.get("rules") or []:
            if not isinstance(raw, dict):
                continue
            entry = {"id": raw.get("id"), "priority": raw.get("priority", 0),
                     "enabled": raw.get("enabled", True) is not False,
                     "when": None, "then": None, "stop": False, "source": None}
            self.rules.append(entry)
            if not entry["enabled"]:
                continue
            text = raw.get("text") or ""
            hit = _final(text)
            if hit:
                self._apply(entry, hit, "cache")
                continue
            parsed, conf = None, None
            try:
                parsed, conf = compile_text(text)
            except ParseError as e:
                log.warning("parser could not compile %s: %s | %r", entry["id"], e, text)
                try:
                    parsed, conf = compile_text(text, lenient=True)
                    conf = "loose"
                except ParseError:
                    parsed, conf = None, None
            except Exception:  # defensive: a parser bug must not break the night
                log.exception("parser crashed on %r", text)
            if parsed is not None and conf == "exact":
                CACHE[text] = parsed
                self._apply(entry, parsed, "parser")
                continue
            if parsed is not None:
                self._apply(entry, parsed, "parser-loose")
            if llm.enabled():
                waits.append(self._resolve(entry, text, parsed))
            elif parsed is not None:
                CACHE[text] = parsed
            else:
                log.error("rule %s skipped: no compilation available", entry["id"])
        self._task: Optional[asyncio.Future] = asyncio.ensure_future(asyncio.gather(*waits)) if waits else None

    @staticmethod
    def _apply(entry: dict, compiled: dict, source: str) -> None:
        entry["when"], entry["then"], entry["stop"], entry["source"] = (
            compiled["when"], compiled["then"], compiled["stop"], source)

    async def _resolve(self, entry: dict, text: str, parsed: Optional[dict]) -> None:
        try:
            out = await _llm_for(text, parsed)
        except Exception:
            log.exception("LLM compile crashed")
            out = None
        if out is not None:
            CACHE[text] = out
            self._apply(entry, out, "llm")
        elif parsed is not None:
            CACHE[text] = parsed
        else:
            log.error("rule %s skipped: parser and LLM both failed", entry["id"])

    async def ready(self, timeout: float) -> "RulesetJob":
        if self._task is not None and not self._task.done():
            try:
                await asyncio.wait_for(asyncio.shield(self._task), timeout=timeout)
            except asyncio.TimeoutError:
                log.warning("ruleset %s not fully compiled in time; using what is ready", self.version)
        return self
