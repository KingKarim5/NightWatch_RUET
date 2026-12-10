# Night Watch — Byte City AI Hackathon (Mission 01)

Real-time fraud rule engine and banking ledger API for **Byte City AI Hackathon (RUET CSE Fest 2K27)** — Mission 01 (Online Preliminary).

## Tech Stack
- **Language:** Python 3.12+ / 3.14
- **Web Framework:** FastAPI + Uvicorn (single-process `asyncio`, `--workers 1`)
- **Rule Compiler:** Deterministic English-to-AST grammar & Keyword Table matcher (zero external LLM calls at runtime)
- **Testing:** `pytest` + `httpx`
- **Hosting:** Railway (`Dockerfile` / `Procfile`)

## Architecture Overview
- `app/main.py`: `GET /health` (`{"status":"ok"}`) and `POST /decide` (raw JSON body parsing so validation errors always return `400` rather than FastAPI's `422`).
- `app/validation.py`: Strict envelope, schema, type (`bool` vs `int`), ISO-8601 timestamp, and canonical equality validation (`400`, `409`).
- `app/compiler.py`: Deterministic English rule compiler implementing `Night_Watch_Rule_Language.pdf` §1.7 conventions and §2 Keyword Table (`8` built-in facts, `49` features, `36` event fields, `12` event types), routing undefined concepts/unsupported windows to `__unknown__` (`missing`).
- `app/features.py`: Built-in facts, windowed/latest/minutes-since feature computation over full session history, and 2-valued strict condition evaluator.
- `app/engine.py`: 7-step decision pipeline (`MONEY_IN`, `ACCOUNT_FROZEN`, `INSUFFICIENT_FUNDS`, rule engine, Dhaka-hour `hold_capacity_per_hour`, permanent `FREEZE`, ledger + `INTERNAL` transfers + `ANALYST_VERDICT`).
- `app/session.py`: Per-`session_id` `asyncio.Lock` serialization, out-of-order buffering, `gap_timeout_ms` deadline scheduler, `STALE_SEQ`, `PAYLOAD_MISMATCH`, and idempotency response cache.

## Local Setup & Run Instructions

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt

# Run tests
pytest -v

# Start server (must use --workers 1 for shared in-memory session state)
uvicorn app.main:app --host 0.0.0.0 --port 8000 --workers 1
```

## Deploying to Railway
1. Connect the GitHub repository (`KingKarim5/NightWatch_RUET`) to a new Railway project.
2. Railway uses the included `Dockerfile` (or `Procfile`), which launches:
   `uvicorn app.main:app --host 0.0.0.0 --port ${PORT:-8000} --workers 1`
3. Verify the public HTTPS URL:
   - `GET https://<your-service>.up.railway.app/health` -> `200 {"status":"ok"}`

## AI Tools & Credits
- **Libraries:** FastAPI, Uvicorn, Starlette, Pytest, HTTPX.
- **AI Coding Assistants Used:** Antigravity (Gemini) for architecture design, planning, implementation, and test verification.
