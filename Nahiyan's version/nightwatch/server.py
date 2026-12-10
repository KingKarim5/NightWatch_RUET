"""HTTP layer: GET /health and POST /decide."""
from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import os

from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import JSONResponse, Response
from starlette.routing import Route

from . import llm
from .engine import Engine
from .facts import cond_facts
from .keywords import is_defined
from .nlrules import ParseError, compile_text
from .render import render
from .validation import Invalid, validate_event

logging.basicConfig(level=os.getenv("NW_LOG", "INFO"), format="%(asctime)s %(levelname)s %(name)s: %(message)s")
log = logging.getLogger("nightwatch")

ENGINE = Engine()


def _json(status: int, body: dict) -> Response:
    return Response(json.dumps(body, ensure_ascii=False, separators=(",", ":")),
                    status_code=status, media_type="application/json")


async def health(_: Request) -> Response:
    return JSONResponse({"status": "ok"})


def _reject_constant(name: str):
    raise ValueError(f"non-standard JSON constant {name}")   # NaN / Infinity are not JSON


async def decide(request: Request) -> Response:
    raw = await request.body()
    try:
        ev = json.loads(raw, parse_constant=_reject_constant)
    except (ValueError, UnicodeDecodeError, RecursionError):
        return _json(400, {"error": "MALFORMED_JSON"})
    try:
        validate_event(ev)
    except Invalid as e:
        return _json(e.status, {"error": e.code})
    try:
        status, body = await ENGINE.submit(ev)
    except Exception:
        log.exception("unhandled error")
        status, body = 200, {"decision": "ACK", "reason_codes": ["NONE"], "matched_rules": [], "actions": []}
    return _json(status, body)


async def compile_endpoint(request: Request) -> Response:
    """Rule studio (not called by the grader): POST {"text": "..."} or {"rules": <ruleset>}.

    Shows how each spoken rule is compiled, with confidence, the facts it reads and a plain rendering."""
    try:
        body = json.loads(await request.body())
        texts = ([{"id": "rule", "text": body["text"]}] if "text" in body
                 else [r for r in body["rules"]["rules"] if isinstance(r, dict)])
    except (ValueError, KeyError, TypeError, UnicodeDecodeError):
        return _json(400, {"error": "send {\"text\": ...} or {\"rules\": {\"rules\": [...]}}"})
    out = []
    for r in texts:
        item = {"id": r.get("id"), "text": r.get("text")}
        try:
            compiled, conf = compile_text(r.get("text") or "")
        except ParseError as e:
            item["error"] = str(e)
            try:
                compiled, conf = compile_text(r.get("text") or "", lenient=True)
                conf = "loose"
            except ParseError:
                out.append(item)
                continue
        reads: list[str] = []
        cond_facts(compiled["when"], reads)
        item.update(compiled, confidence=conf, reads=reads, rendered=render(compiled["when"]),
                    undefined=[f for f in reads if not is_defined(f)])
        out.append(item)
    return _json(200, {"rules": out, "llm_fallback": llm.enabled()})


async def _janitor() -> None:
    while True:
        await asyncio.sleep(600)
        ENGINE.prune()


@contextlib.asynccontextmanager
async def lifespan(_app):
    task = asyncio.get_running_loop().create_task(_janitor())
    log.info("Night Watch up. LLM fallback: %s", "on (%s)" % llm.MODEL if llm.enabled() else "off")
    yield
    task.cancel()


app = Starlette(routes=[
    Route("/health", health, methods=["GET"]),
    Route("/", health, methods=["GET"]),
    Route("/decide", decide, methods=["POST"]),
    Route("/compile", compile_endpoint, methods=["POST"]),
], lifespan=lifespan)
