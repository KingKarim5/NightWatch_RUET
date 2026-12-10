# Night Watch — Byte City AI Hackathon (Mission 01)

Real-time fraud rule engine and banking ledger API for **Byte City AI Hackathon (RUET CSE Fest 2K27)** — Mission 01 (Online Preliminary).

The service is a single-process, deterministic HTTP API. The grader only sees HTTP: `GET /health` and `POST /decide`.

## Tech Stack
- **Language:** Python 3.12 (Docker image) / 3.14 locally
- **Web framework:** FastAPI + Uvicorn (single process, `--workers 1`, in-memory state)
- **Rule compiler:** deterministic spoken-English-to-AST parser + Rule Language §2 keyword table. No external LLM call at runtime and no API key required.
- **Tests:** `pytest` + `httpx` — **514 tests** (unit, concurrency, adversarial, and the 52-paraphrase compiler suite)
- **Hosting:** Railway (`Dockerfile` / `Procfile`)

## Architecture
- `app/main.py` — `GET /health` → `{"status":"ok"}`; `POST /decide` reads the raw body so malformed input is `400 MALFORMED_JSON`, never FastAPI's `422`.
- `app/validation.py` — strict envelope/schema validation: required-vs-null (`MISSING_FIELD`), wrong type/impossible value (`INVALID_FIELD`), `bool` is not `int`, timestamps fixed to `YYYY-MM-DDTHH:MM:SS+06:00`, canonical payload equality (a re-stamped `received_at` is the same delivery).
- `app/compiler.py` — deterministic rule compiler. Primary parser is the cross-checked parser in `app/nw/`; the original parser remains as a fallback. A readable rule with an undefined part becomes a missing fact (never a 422); a text with no outcome at all is `422 COMPILATION_FAILED`.
- `app/nw/` — the cross-checked parser and keyword table (credited below).
- `app/features.py` — 8 built-in facts, all 49 `f.*` history features, and the strict two-valued condition evaluator.
- `app/engine.py` — 7-step pipeline: money in → frozen → funds → rules → Dhaka-hour hold capacity → freeze → apply/store; holds, analyst verdicts, confirmed-fraud payees, INTERNAL transfers.
- `app/session.py` — per-`session_id` lock, out-of-order buffer, `gap_timeout_ms` deadline, duplicate replay, `409 PAYLOAD_MISMATCH` / `409 STALE_SEQ`, session isolation.

## Setup & Run

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt

# Tests (514)
pytest -q

# Local server — must stay single-worker (state is in memory)
uvicorn app.main:app --host 0.0.0.0 --port 8000 --workers 1
```

Verify:

```bash
curl -s http://127.0.0.1:8000/health
# {"status":"ok"}
```

## Deploying on Railway
1. Create a Railway project from this GitHub repository.
2. **Root Directory:** leave empty (`/`) — this is the deployable root version. (`Nahiyan's version/` is kept as an independent cross-check implementation; do not deploy that folder.)
3. Railway builds the included `Dockerfile`. Keep **1 replica** and disable app sleeping.
4. Generate a public domain and verify `GET https://<domain>/health` → `200 {"status":"ok"}`.
5. Run the public practice replay against the live URL, then restart the service so evaluation starts with empty memory.

The container command is `uvicorn app.main:app --host 0.0.0.0 --port ${PORT:-8000} --workers 1`. `--workers 1` is required: session state is in memory.

## Practice Night
`problem_set/Night_Watch_Night_0.json` is the public companion practice night. The hidden nights use different accounts, rulesets and thresholds. The practice JSON is kept here so the replay test can run; the organizer PDFs are not committed.

## AI Tools Used
AI coding assistants were used for design, implementation, review and test generation, and are disclosed here as required:
- **Antigravity (Gemini)** — original architecture, implementation and test scaffolding.
- **Claude Code (Anthropic)** — the independent cross-check implementation in `Nahiyan's version/` and the two-version audit.
- **ZCode (agentic coding assistant)** — compliance hardening, compiler integration, adversarial test generation and final verification.

Every member of the team can explain the submitted code. No AI model is called by the deployed service at runtime.

## Credits
- **Libraries/frameworks:** FastAPI, Uvicorn, Starlette, Pydantic, pytest, HTTPX (all open source).
- **Teammate contribution:** the independent compiler and keyword table in `Nahiyan's version/` were written by teammate Nahiyan and used to cross-check this parser. The cross-checked parser is integrated in `app/nw/` with attribution; this repository keeps both implementations for review.
- **Rule language:** implemented from the organizers' *Night Watch Problem Statement* and *Night Watch Rule Language* (Rule Language §1–§2).

## Notes
- No frontend is required or graded; the grader only calls `/health` and `/decide`.
- `docs/`, `video/`, storyboards and recording assets are intentionally not part of this repository.
