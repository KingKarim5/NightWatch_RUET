# Night Watch — Nahiyan's version

Real-time rule engine for Byte City Bank.

RUET CSE Fest 2K27 · BYTE CITY AI Hackathon · Mission 01

[![CI](https://github.com/KingKarim5/NightWatch_RUET/actions/workflows/ci.yml/badge.svg)](https://github.com/KingKarim5/NightWatch_RUET/actions/workflows/ci.yml)

> **This folder is a complete, self-contained project.** The repository holds two versions of the solution:
> this one (`Nahiyan's version/`, Starlette) and Shafin's FastAPI version at the repository root
> ([../README.md](../README.md)). Run every command below **from inside this folder**.

One HTTP service (`GET /health`, `POST /decide`) that orders each night's messy event stream,
keeps an exact ledger, compiles the risk desk's **spoken English rules** into exact rules on the fly,
and returns the single correct response for every event, synchronously.

```
            POST /decide
                 │
        ┌────────▼─────────┐   400 MALFORMED_JSON / MISSING_FIELD / INVALID_FIELD /
        │  validation.py   │── UNKNOWN_TYPE  (stateless, before ordering)
        └────────┬─────────┘
        ┌────────▼─────────┐   UNKNOWN_SESSION / UNKNOWN_ACCOUNT
        │ engine.Session   │── duplicate → stored answer · different payload → 409 PAYLOAD_MISMATCH
        │  pending[seq]    │── seq already given up → 409 STALE_SEQ
        │  drain in order  │── hole → gap timer (gap_timeout_ms) → give up → continue
        └────────┬─────────┘
                 │ strictly seq order, one lock per night
   money in ─────┤ credit, APPROVE
   money out ────┤ 1 frozen? 2 funds? 3 rules (compiler.RulesetJob) 4 analyst capacity 5 freeze 6 ledger
   verdict ──────┤ release / capture / INTERNAL credit / confirmed fraudster
   rules update ─┘ ACK at once, compile in the background
```

## What makes it robust

| Dimension | How |
|---|---|
| **Rule engine & facts** (32 marks) | `nlrules.py`: a deterministic compiler built on the desk's published conventions. Quoted values, parentheticals, type lists, value lists, comparators ("X or more", "no more than X", "the number 1", "the string \"7000\"") and grouping words ("both/either/all of these/three things/it is not the case that") are masked; the fixed outcome vocabulary is read separately; each leaf is matched against a **declarative feature catalog** (`keywords.py`) by *measure × event types × key × window × filter × includes-current*. Windows the table does not define become missing facts, never a nearby keyword. Every parse reports `exact` or `loose`; anything unsure escalates. |
| LLM fallback | `llm.py` + `prompt.py`: Claude compiles only the texts the parser is unsure of, with the whole keyword table in a cached system prompt. Its JSON is validated; the outcome words are always taken from the deterministic reader. Results are cached process-wide and in-flight calls are shared across concurrent nights. Without an API key the service is fully deterministic. |
| One generic feature engine | `facts.py` computes all ~45 features from one description each: count / sum / max / distinct / minutes-since / last-value, inclusive windows `[t−W, t]`, key equality with strict types, current event counted only where the table says so. History = every valid processed event, whatever its decision. |
| **Out-of-order** | Events park in `pending[seq]` and drain in order. A hole's deadline runs from when the first event behind it arrived, so several holes in one burst never stack their timeouts (bounded ≈ one `gap_timeout_ms`). |
| **Concurrency** | One asyncio lock per night; nights never block each other. Balance checks happen in seq order, so a 30-request rush can never overdraw. |
| **Idempotency** | Responses stored per seq; a duplicate replays the first answer even after a rules update (`received_at` is ignored in payload comparison). |
| **Ledger** | Available balance = opening + credits − approved debits − open holds. HOLD reserves, FRAUD releases, LEGIT captures (and credits the INTERNAL receiver), money in always credits even froze## Run

```bash
git clone https://github.com/KingKarim5/NightWatch_RUET.git
cd "NightWatch_RUET/Nahiyan's version"
python -m venv .venv && source .venv/bin/activate      # Windows: .venv\Scripts\activate
pip install -r requirements-dev.txt
uvicorn nightwatch.server:app --host 0.0.0.0 --port 8000 --workers 1
# optional LLM fallback
export ANTHROPIC_API_KEY=...        # NW_LLM_MODEL (default claude-opus-5-5), NW_LLM_EFFORT (default low)
```

**Run exactly one process and one instance.** Night state lives in memory; two workers would split a night.

## Test

```bash
pytest -q                                                    # 265 tests: rule wordings, spec corner cases, engine scenarios
python tools/replay.py problem_set/Night_Watch_Night_0.json  # graded replay, in-process (40/40)
python tools/replay.py problem_set/Night_Watch_Night_0.json --url https://<your-service>
python tools/loadtest.py --url https://<your-service> --nights 6
```

CI (`../.github/workflows/ci.yml`) runs these tests and the Night 0 replay, in-process and over real HTTP,
on every push; a second job runs Shafin's tests at the root.

## Deploy

Any host that runs a Docker image or a Procfile works (`Dockerfile`, `Procfile`, `render.yaml` in this folder).
Use an always-on instance: a free tier that sleeps when idle misses the 8-second limit on wake-up,
and the service must stay up for the whole 48-hour evaluation window.

**Railway** (the team's host): New Project → Deploy from GitHub repo → `KingKarim5/NightWatch_RUET`.
Then, in the service settings:

1. Settings → Source → **Root Directory: `Nahiyan's version`**. Without this, Railway builds the root
   `Dockerfile`, which is Shafin's version. Railway then builds this folder's `Dockerfile` and sets `$PORT`.
2. Networking → Generate Domain (gives the public HTTPS URL to submit).
3. Keep **1 replica** and leave **Serverless / app sleeping off**.
4. Variables → optionally `ANTHROPIC_API_KEY` (turns on the LLM fallback).
5. Check: `curl https://<domain>/health` → `{"status":"ok"}`, then run the replay above with `--url`.

etworking → Generate Domain (gives the public HTTPS URL to submit).
2. Keep **1 replica** and leave **Serverless / app sleeping off**.
3. Variables → optionally `ANTHROPIC_API_KEY` (turns on the LLM fallback).
4. Check: `curl https://<domain>/health` → `{"status":"ok"}`, then run the replay above with `--url`.

## Interpretation switches

| Env | Default | Meaning |
|---|---|---|
| `NW_COMBINE` | `severity` | Several matched rules: the strictest decision wins (DECLINE > HOLD > APPROVE), as the organisers confirmed. `first` = first matched rule decides. |
| `NW_REASON_DEDUPE` | `1` | Reason codes come only from the matched rules whose decision is the winning one (organisers' clarification), in evaluation order, `NONE` dropped, duplicates removed. |
| `NW_LLM` | `1` | `0` disables the LLM fallback entirely. |

Rule studio: `POST /compile {"text": "..."}` shows how a spoken rule compiles (confidence, facts read, rendering). Not used by the grader.

Work log, spec-compliance matrix and hand-over notes: see [WORKING.md](WORKING.md).

## Layout

```
Nahiyan's version/      (this folder: everything needed to run, test and deploy)
  nightwatch/
    server.py      HTTP endpoints
    validation.py  400-class errors
    engine.py      sessions, ordering, gap timeout, idempotency, pipeline, ledger
    compiler.py    ruleset jobs: parser → LLM fallback, cache, background compile
    nlrules.py     deterministic English → rule compiler
    keywords.py    keyword table as data (features, built-ins, enums)
    facts.py       fact resolution, feature engine, condition evaluation
    llm.py, prompt.py   Claude fallback
    render.py      condition rendering for explanations and the rule studio
  tests/           pytest suites
  tools/           replay.py (grader-style replay), loadtest.py
  problem_set/     Night_Watch_Night_0.json (sample night used by tests and replay)
  WORKING.md       work log, spec-compliance matrix, hand-over notes
  Dockerfile, Procfile, render.yaml, requirements*.txt, pyproject.toml
```

## The two versions

Shafin's FastAPI version lives at the repository root (`app/`, `tests/`, its own README and Dockerfile).
Its latest push (10 Dec, 9 PM) uses an earlier copy of this folder's rule parser; the current comparison is in
[WORKING.md](WORKING.md) §5c. Both pass Night 0 (40/40). Before the push, the two were run side by side (same events,
every graded field compared). On 9,852 fuzzed deliveries they gave identical answers, except duplicates
with a changed `received_at` (this version replays the first answer; the root version answers 409).
On rule wordings, this compiler read 52 of 52 paraphrases in our suite, against 32 of 52, and never
answers 422: what it cannot read becomes a missing fact. The root version answered 422 on wordings it could
not read. Running the root version's 74 test wordings through this compiler found 8 it got wrong; those
are fixed and tested in `tests/test_parser_crosscheck.py`. Details: [WORKING.md](WORKING.md) §5b.

## AI tools and credits

- **Claude Code (Claude Opus 5.5)**: design, implementation, tests and documentation of this engine.
- **Antigravity (Gemini)**: used for Shafin's FastAPI version at the repository root.
- **At runtime**, Claude (`claude-opus-5-5`) is an optional fallback that compiles only the rule texts
  the deterministic parser is unsure of. Without `ANTHROPIC_API_KEY` the service makes no AI calls.
- Libraries: Starlette, Uvicorn, httpx, Anthropic Python SDK, pytest.
