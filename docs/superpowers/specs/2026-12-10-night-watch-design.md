# Night Watch (Mission 01) — System Design Specification

**Date:** 2026-12-10  
**Stack:** Python 3.14 + FastAPI + Uvicorn (single-process `asyncio`, `--workers 1`)  
**Rule Compilation Strategy:** Option A — Deterministic Grammar/Pattern Compiler + Keyword Table Matcher  
**Target Repository:** `https://github.com/KingKarim5/NightWatch_RUET.git`

---

## 1. Intent & Why

Build and deploy **Night Watch**, a real-time banking fraud rule engine and ledger HTTP API for Byte City AI Hackathon (Mission 01), exposed at a public HTTPS URL before 22:00 BST and kept live through the 48-hour evaluation window.

Because the grader enforces a strict **8-second** per-request HTTP timeout (including up to `1500ms` out-of-order wait), runs multiple concurrent simulated nights with ~30-request rush-hour bursts, and grades rules strictly by exact effect (`Rule Language §1.7` / `Problem Statement §11`), a **purely deterministic, in-process Python/FastAPI engine** eliminates external LLM latency, API quota failures, and compilation drift while keeping Python's native arbitrary-precision integers.

---

## 2. Goals, Non-Goals, and Anti-Goals

### Goals
- Expose `GET /health` (`200 {"status":"ok"}`) and `POST /decide` matching `Problem Statement §§5–12` and `Rule Language §§1–2` byte-for-byte in semantics, status codes, JSON fields, and types.
- Compile spoken-English rulesets (`SESSION_START` and `RULES_UPDATE`) deterministically in `<5ms` with full support for `Rule Language §1.7` phrasing variations and `§2` Keyword Table (`8` built-in facts, `49` features, `34` event fields, `12` event types).
- Serialize per-`session_id` state transitions in strict `seq` order while isolating sessions from one another (`asyncio` per-session locks/waiters).
- Handle out-of-order waves, `1500ms` gap timeouts, chained gaps without breaching the `8s` timeout, duplicate deliveries (`idempotency`), `PAYLOAD_MISMATCH`, `STALE_SEQ`, and all `400` validation errors.
- Pass 100% of checks on `problem_set/Night_Watch_Night_0.json` plus comprehensive unit, concurrency, and adversarial tests.

### Non-Goals
- No frontend UI, no external database, no user auth.
- No multi-worker process scaling (`--workers > 1` is explicitly avoided because state lives in process memory; single-process `asyncio` handles I/O concurrency and ~30-request bursts comfortably).

### Anti-Goals
- **Never** rely on FastAPI/Pydantic default `422` validation errors for malformed requests (the spec requires `400` with exact `{"error": "<CODE>"}` bodies, reserving `422` solely for `COMPILATION_FAILED`).
- **Never** call an external LLM during `/decide`.
- **Never** add custom heuristic fraud checks outside the compiled ruleset text.
- **Never** use `received_at` in any rule, feature, or pipeline step.
- **Never** conflate Python `bool` with `int` (`isinstance(True, int)` is `True` in Python — strict JSON type checks must check `bool` before `int`).

---

## 3. Approaches Considered

| Approach | Summary | Trade-offs | Decision |
|---|---|---|---|
| **A. Deterministic Grammar Compiler + Single-Process FastAPI** | Parse `Rule Language §1.7` English templates directly into the §1.1 AST; run in single-process `asyncio` FastAPI. | Zero external API latency/failure, `<5ms` rule compilation, 100% reproducible, native big ints; requires thorough coverage of §1.7 wording templates. | **Selected** |
| **B. Hybrid Deterministic + LLM Fallback** | Deterministic parser first, LLM API call on unknown phrasing. | Adds API key/rate-limit/latency risk inside `8s` budget and 48h uptime window. | Rejected |
| **C. Pure LLM Compiler** | Send every rule text to an LLM API. | High latency, non-determinism, prompt drift, cost/quota risks. | Rejected |

---

## 4. Constraints & Architectural Invariants

1. **Single-Worker ASGI (`--workers 1`):** All session state (`SessionState`) is held in-memory per `session_id`. Deployment commands (`Dockerfile`, `Procfile`, start script) must enforce a single worker process so all requests for a `session_id` see the same state.
2. **Dhaka Time (`UTC+06:00`):** All hour boundaries (`txn.hour`, `hold_capacity_per_hour`) and calendar day differences (`counterparty.first_seen_days`) use fixed `UTC+06:00` (`datetime.timezone(timedelta(hours=6))`).
3. **Strict JSON Types:** Python treats `bool` as a subclass of `int` (`True == 1`, `False == 0`, `{1, True}` collapses to `{1}`). All type checks, equality comparisons, and distinct-value sets (`f.agents_90m`, `f.cp_senders_30m`, `f.dev_people_60m`, `f.devices_60m`, `f.payers_60m`, `f.senders_15m`, `f.senders_to_cp_60m`, and `PAYLOAD_MISMATCH` comparisons) **must** key values by `(type_tag, value)` where `bool` is distinct from `int`.
4. **Arbitrary-Precision Integers:** Python `int` handles >32-bit integers without overflow. Use integer division `//` (Python `//` floors toward $-\infty$; amounts and `max(1, avg_monthly_out)` are non-negative so `amount * 100 // max(1, avg_monthly_out)` matches `floor()`).
5. **Unicode NFC Normalization:** `contains_any` normalizes both the fact string and every pattern with `unicodedata.normalize("NFC", s).lower()`.
6. **Raw Body Parsing:** `POST /decide` reads raw request bytes, parses with `json.loads`, and verifies `isinstance(payload, dict)` before field validation so invalid JSON or non-object JSON returns `400 {"error":"MALFORMED_JSON"}`.

---

## 5. System Architecture & Module Breakdown

```
app/
  main.py          # FastAPI app, GET /health, POST /decide, JSONResponse error mapping
  models.py        # Constants, 15 event types, enum sets, AST dataclasses, SessionState
  validation.py    # 400 validation rules (precedence, types, dates, timestamps, schema)
  compiler.py      # Deterministic English -> CompiledRule AST parser & keyword linker
  features.py      # 8 built-in facts + all 49 features + history indexer
  engine.py        # Rule AST evaluator, 7-step bank pipeline, ledger, holds, verdicts, freezes
  session.py       # Per-session sequencing, OOO buffer, gap_timeout_ms scheduler, idempotency
tests/
  test_night0.py   # Replay Night_Watch_Night_0.json & assert exact status/body match
  test_compiler.py # All §1.7 templates, outcome positions, unknown facts, strict types
  test_features.py # All 8 built-in facts & 49 features, inclusive windows, empty/null edge cases
  test_engine.py   # 7-step pipeline, INTERNAL holds/verdicts, freezes, multi-rule precedence
  test_ooo.py      # OOO waves, dropped gaps, chained gaps, 409 STALE_SEQ/PAYLOAD_MISMATCH, 400 non-blocking, rush-hour concurrency
```

---

## 6. Request Lifecycle & Concurrency Model (`session.py`)

### Step-by-Step `POST /decide` Flow
1. **Parse JSON:** Invalid JSON or non-dict → `400 MALFORMED_JSON`.
2. **Envelope & Static Schema Validation (`validation.py`):**
   - Validate `session_id` (non-empty string), `seq` (strict positive `int >= 1`, not `bool`), `type` (string in 15 known types → else `400 UNKNOWN_TYPE`), `ts` & `received_at` (must parse as ISO-8601 datetime with whole seconds and explicit timezone offset per `PS §7.2` `YYYY-MM-DDTHH:MM:SS+06:00`, accepting valid ISO timestamps rather than rejecting valid offsets/formats unnecessarily, and rejecting malformed strings or missing offsets as `400 INVALID_FIELD`; note `received_at < ts` is rejected as `400 INVALID_FIELD` only if clearly invalid? Design call: accept valid ISO-8601 datetimes matching `YYYY-MM-DDTHH:MM:SS±HH:MM` and enforce `received_at >= ts` per `PS §7.2` "Never earlier than ts").
   - Validate `SESSION_START` sequencing rule (`PS §6`): `seq = 1` is always `SESSION_START`; a `SESSION_START` with `seq != 1` returns `400 INVALID_FIELD`.
   - Validate all required type-specific fields and nested blocks (`customer`, `counterparty`, `beneficiary`, `merchant`, `config`, `rules`). Remember:
     - `memo` on `TRANSFER` / `MFS_CASHOUT` is optional and nullable; `""` is explicitly valid (`Rule Language §1.5`: `"An empty string \"\" is present"`).
     - Required string fields (`account_id`, `customer.id`, `device_id`, etc.) must be `isinstance(v, str)` (and non-empty for IDs/required fields; allow `""` for free-text `memo` / `name` only if non-ID, or check `len(v) > 0` for `session_id`, `account_id`, `customer.id`, `card_id`, `device_id`, `agent_id`).
     - Integer bounds: `amount > 0` (`PS §7.4` "Positive whole Taka"), `seq >= 1`, `ref_seq >= 1`, `account_age_days >= 0`, `last_active_days >= 0`, `avg_monthly_out >= 0` (`PS §7.5` "Can be 0"), `hold_capacity_per_hour >= 0`, `gap_timeout_ms >= 0`, opening `balance >= 0` (non-negative integers; reject negative/bool/float as `400 INVALID_FIELD`).
     - `counterparty.first_seen` key is **required** on `TRANSFER`, value is `"YYYY-MM-DD"` (valid calendar date) or `null`.
     - Unlisted extra fields on any event are ignored.
   - Any missing/null required field → `400 MISSING_FIELD`.
   - Any wrong type / impossible value (`amount <= 0`, non-int `amount`, invalid enum, malformed timestamp/date, `ref_seq < 1`, etc.) → `400 INVALID_FIELD`.
   - **Important:** `400` errors happen **before** acquiring/advancing `seq` state, change nothing, and are not stored.
3. **Session & Account Checks:**
   - Look up `session_id`. If `type == "SESSION_START"` (`seq == 1`): create session atomically if not yet started (or if `seq == 1` already exists, proceed to duplicate/mismatch check!). If `type != "SESSION_START"` and session doesn't exist → `400 UNKNOWN_SESSION`.
   - For money events (`SALARY_CREDIT`, `REMITTANCE_IN`, `TRANSFER`, `MFS_CASHOUT`, `CARD_TXN`, `BILL_PAY`), check `account_id in session.accounts`, and for `TRANSFER` with `rail == "INTERNAL"`, also check `counterparty.account_id in session.accounts` → else `400 UNKNOWN_ACCOUNT`. (Note: validate `UNKNOWN_SESSION` before `UNKNOWN_ACCOUNT`; `400` errors return immediately without waiting or touching `seq`.)
4. **Per-Session Serialization, Idempotency & OOO Ordering (`session.lock`):**
   - Acquire `session.lock` (`asyncio.Lock` per `session_id`):
   - **Already stored `seq`:**
     - Compare canonical payload (`_canonical_equal(stored_payload, payload)` respecting strict `bool` vs `int`!).
     - Equal → return stored `(status, body)` immediately (even if rules changed or original was `422`).
     - Different → return `409 {"error": "PAYLOAD_MISMATCH"}`.
   - **Already given up (`seq < session.next_seq` and not in `stored`):**
     - Return `409 {"error": "STALE_SEQ"}`.
   - **Already buffered (`seq` waiting in `session.pending`):**
     - Compare canonical payload with buffered entry's payload. Different → `409 PAYLOAD_MISMATCH`. Same → share and await the buffered entry's `asyncio.Future` (so duplicate while waiting returns identical first response).
   - **In-order (`seq == session.next_seq`):**
     - Execute `_process_in_order(seq, payload)` synchronously under `session.lock`, store `(status, body)`, advance `session.next_seq += 1`, and drain any contiguous subsequent buffered `seq`s (`next_seq`, `next_seq+1`, ...) resolving their `Future`s!
   - **Out-of-order (`seq > session.next_seq`):**
     - Insert `(payload, future)` into `session.pending[seq]`, schedule/ensure a gap-timeout task using `arrival_time + gap_timeout_ms`, and `await future` outside `session.lock`.
     - **Gap timeout behavior (chained-gap safe):** Track `arrival_time` for each pending `seq`. Whenever `session.next_seq` is missing and `now >= earliest_pending_arrival + gap_timeout_ms`, mark all missing `seq`s up to the earliest pending `seq` as **skipped/given up** (without storing anything for them), advance `session.next_seq` to that pending `seq`, execute all now-contiguous pending events in `seq` order, and resolve their futures. If further gaps remain, schedule the next wakeup at `next_pending.arrival_time + gap_timeout_ms`. This guarantees:
       - Any single gap waits the full `1500ms` (`gap_timeout_ms`).
       - An OOO wave (stagger `<= 100ms`) always resolves in `<100ms` when all events arrive.
       - Chained gaps never stack `1500ms + 1500ms + ...` past the `8s` HTTP timeout.
       - Late copies of dropped events (arriving `>= 4s` later) hit `seq < session.next_seq` and get `409 STALE_SEQ`.

---

## 7. Deterministic English Rule Compiler (`compiler.py`)

Each rule arrives as `{"id": str, "priority": int, "enabled": bool, "text": str}`.

### Compilation Strategy
1. **Outcome Extraction (Position-Independent):**
   - `Rule Language §1.7` states the outcome may appear **at the start** (`"Decline it as an account takeover and freeze the account when ... Once that matches, don't check any further rules."`) or **at the end** (`"If ..., then decline it as an account takeover, freeze the account, and don't check any further rules."`), and the stop clause may sit with the outcome or as a trailing sentence (`"Once that matches, don't check any further rules."`).
   - Extract:
     - `decision`: `"approve it"` → `APPROVE`, `"hold it"` (with optional `"(for the analysts)"`) → `HOLD`, `"decline it"` → `DECLINE`.
     - `reason`: `"as an account takeover"` → `ACCOUNT_TAKEOVER`, `"as mule activity"` → `MULE_ACTIVITY`, `"as a social engineering scam"` → `SOCIAL_ENGINEERING_SCAM`, `"as card testing"` → `CARD_TESTING`, `"as a dormant reactivation"` → `DORMANT_REACTIVATION`, `"with no fraud reason"` → `NONE`.
     - `freeze`: presence of `"freeze the account"` → `True` (only on `DECLINE`), else `False`.
     - `stop`: `"don't check any further rules"` / `"do not check any further rules"` → `True`; `"keep checking the rest"` → `False`.
2. **Condition Clause Extraction & Recursive-Descent Parser:**
   - Strip leading `"if "` / `"when "` and split out the condition span cleanly while preserving quoted strings intact (so `"Cash"` or `"and"` inside quotes is never tokenized as a combinator!).
   - **Tokenizer/Lexer:** Splits outside double-quoted strings (`"..."`, supporting escaped quotes if any, preserving exact case, spacing, and Bangla inside quotes).
   - **Combinators (`<= 5` nesting levels):**
     - `"it is not the case that <cond>"` → `{"not": cond}` (scoping over the group it governs, including parent/list delimiters).
     - `"both <A> and <B>"` → `{"all": [A, B]}`
     - `"either <A> or <B>"` → `{"any": [A, B]}`
     - `"all of these: <list>"` / `"<N> things come together: <list>"` / `"when <N> things ...: <list>"` → `{"all": [...]}`
     - `"any one of these: <list>"` / `"at least one of these: <list>"` → `{"any": [...]}`
     - `"all of an empty list of conditions are met..."` → `{"all": []}` (`True`)
     - `"any of an empty list of conditions..."` → `{"any": []}` (`False`)
     - Flat `"A, B, and C"` / `"A and on top of both of those B"` / `"A or B"` within one level → `all` / `any`.
   - **Leaf Parser (`fact`, `op`, `value`):**
     - **Operators (mapped strictly per `§1.7`):**
       - `"is missing or null"` → `is_missing`
       - `"contains any of these, ignoring case: ..."` → `contains_any`
       - `"is one of ..."` / `"is one of an empty list of values..."` → `in`
       - `"is none of ..."` / `"is none of these: ..."` → `not_in`
       - `"is not equal to"` / `"is something other than"` → `neq`
       - `"X or more"` / `"at least X"` → `gte`
       - `"X or less"` / `"no more than X"` → `lte`
       - `"more than X"` → `gt`
       - `"less than X"` → `lt`
       - `"equals"` / `"is"` (or verbal shorthand like `"was 60 minutes ago or less"`, `"has failed to log in 2 or more times in the 45 minutes before this event"`, `"is a transfer to a payee they have never paid before"`, `"has already sent 1 or more outgoing payments ... in the 10 minutes before this one"`) → exact operator + fact keyword.
     - **Fact Matcher (Two-Stage Curated + Guarded Meaning Matcher over `§2`):**
       - **Stage 1 (Exact & Parameterized Phrase Rules):** Explicit patterns covering all `8` built-in facts, `49` features (with `{N}` window extraction), `34` `event.*` fields, `12` event types, and compound idiomatic clauses from `§1.7` / `Night 0` (e.g., `"transfer to a payee [they/this customer] [has/have] never paid before"` → `counterparty.is_new eq true`; `"SIM [card] was swapped N minutes ago or less"` → `f.mins_since_sim_swap lte N`; `"failed to log in X or more times in the N minutes before"` → `f.failed_logins_{N}m gte X`; `"outgoing payments (transfers, MFS cash-outs, card payments or bill payments)"` → `f.out_count_{N}m` / `f.out_sum_{N}m` / `f.out_sum_30m_inc` / `f.mins_since_out`).
       - **Stage 2 (Guarded Meaning Scorer for Unseen Paraphrases):** If Stage 1 does not match, match against a structured descriptor table built directly from `Rule Language §2` (`entity`: `account|customer|card|device|payee|event`, `aggregation`: `count|sum|max|distinct|mins_since|latest|field`, `event_filter`: event type(s) + sub-filter, `window_minutes`: exact int or `None`, `inclusive`: `bool`), requiring **hard equality** on `(window_minutes, inclusive, aggregation, entity, sub-filter)` before selecting a `§2` keyword.
       - **Strict `__unknown__` vs `422` Boundary (Design Call):** Because `Rule Language §1.6 #5` requires undefined concepts or unsupported windows (e.g., `"risk score"`, `"5 minutes"` for `out_count`, which only defines `10,15,20,25,30`) to evaluate as missing, any valid operator/value leaf whose subject fails the hard guards (unsupported window `N`, unknown metric like `"risk score"`, or ambiguous mismatch) compiles to `{"fact": "__unknown__", "op": op, "value": val}` (always missing, never raises `422`). `422 COMPILATION_FAILED` is reserved strictly for structurally unparseable rule text (e.g., missing outcome decision).
     - **Strict Typed Value Parsing:**
       - `"the number X"` → `int(X)`
       - `"the string \"X\""` → `str("X")`
       - `"\"..."` → `str` (exact content inside quotes)
       - Bare digits (`-5`, `50000`) → `int` (with optional trailing `"Taka"` / `"minutes"` / `"times"` / `"days"`)
       - `true` / `false` → `bool`
       - `null` → `None`
       - Plain enum phrases (`"RTGS"`, `"elderly customers"` → `"ELDERLY"`, `"aged 60 or more"` → `"60+"`, `"transfer"` → `"TRANSFER"`, etc.) → exact enum string.
   - **Rule Compilation Failure (`422`):** Only returned if a rule text is genuinely unparseable despite following all above patterns. On `SESSION_START` `422`: keep `session` with `config`, `accounts`, and empty rules (`[]` + `ruleset.default`); on `RULES_UPDATE` `422`: keep previous ruleset. Store `422` under `seq` for idempotency.

---

## 8. Facts, Features & Evaluation Engine (`features.py`, `engine.py`)

### History & Feature Calculation
- Every valid, non-duplicate processed event is appended to `session.history` in `seq` order, regardless of decision (`APPROVE`, `HOLD`, `DECLINE`, `ACK`). Invalid (`400`), dropped (`STALE_SEQ`), and duplicate events are NOT in `session.history`.
- Only money-out events reaching Step 4 compute `facts` and evaluate rules.
- `facts` contains the exact union of all **non-`event.*`** facts (`built-in` + `f.*`) referenced by **enabled** rules in the live ruleset (`None` → JSON `null` when missing). Undefined `__unknown__` facts are omitted (or `null`).
- All `8` built-in facts and `49` features implement the exact definitions in `Rule Language §2`, paying careful attention to:
  - `6` current-event-inclusive features (`f.agents_90m`, `f.card_max_120m`, `f.cp_senders_30m`, `f.out_sum_30m_inc`, `f.senders_15m`, `f.senders_to_cp_60m`).
  - `4` max features returning `null` when empty (`f.card_max_120m`, `f.card_max_30m`, `f.cash_max_45m`, `f.tr_max_60m`), vs `0` for empty count/sum/distinct features (when the current event has a non-null key; `null` if the current event lacks the key).
  - Latest-event selection before checking optional field (`f.last_memo`, `f.last_out_memo`, `f.last_reset_method`, `f.new_device`).

### Rule Evaluation & Builder Calls on Multi-Rule Combination
- Sort enabled rules by `(rule.priority, rule.id)` (Python string sort compares by Unicode code point).
- Evaluate in order; collect matching rules in `matched_rules`. Stop immediately if a matching rule has `stop == True`.
- If no rule matches: `decision = ruleset.default.decision`, `reason_codes = [ruleset.default.reason]`, `matched_rules = []`, `actions = []`.
- **Multi-rule combination (Design Call — explicit per `Problem Statement §8.2` & `§10.2`):**
  - `decision`: Severity precedence **`DECLINE > HOLD > APPROVE`** across all matched rules (directly consistent with Step 6: *"The final decision is DECLINE and any matched DECLINE rule has 'freeze': true"*).
  - `reason_codes`: Collect `then.reason` from matched rules in evaluation order, deduplicated preserving first-seen order; drop `"NONE"` if any non-`NONE` fraud family code matched, else `["NONE"]`.

### Ledger, Holds, Verdicts, and Freezes
- Maintain per-account `available_balance`, `frozen` flag, per-Dhaka-hour hold counters `holds_used[(year, month, day, hour)]`, `open_holds[seq]`, and `confirmed_fraud_payees: set[str]`.
- Implement Steps 1–7 of `§10.2`, `ANALYST_VERDICT` (`§10.4` — including `confirmed_fraud` side effect on `TRANSFER` regardless of earlier decision), and permanent `FREEZE` (`§10.5`).
- Set `explanation` on every money event faithfully summarizing the decision, matched rules (or pipeline step), and computed facts.

---

## 9. Deployment & Submission Readiness

- Include `requirements.txt` (`fastapi`, `uvicorn[standard]`, `pytest`, `httpx`), `Dockerfile`, and `Procfile` (`uvicorn app.main:app --host 0.0.0.0 --port ${PORT:-8000} --workers 1`).
- Deploy to a stable HTTPS host (e.g., Render / Railway / Fly.io / VPS) with no sleeping/expiring tunnel, verify `GET /health` and live `Night_Watch_Night_0.json` replay against the deployed HTTPS URL.
- Update `README.md` with setup, run instructions, tech stack, AI tools used (Claude / Antigravity / Gemini), and credits.
- Keep `problem_set/` out of the public repo if needed or ensure clean commits before 22:00 BST, then make repo public by 22:05 BST.
