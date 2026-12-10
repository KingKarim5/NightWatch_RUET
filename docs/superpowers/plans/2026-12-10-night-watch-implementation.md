# Night Watch (Mission 01) Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Build and deploy Night Watch, a deterministic, stateful Python/FastAPI fraud rule engine and banking ledger API matching the Mission 01 specification, passing `Night_Watch_Night_0.json` and comprehensive hidden-scenario tests, ready for Railway deployment before 22:00 BST.

**Architecture:** A single-process `asyncio` FastAPI service (`uvicorn --workers 1`) keeping isolated per-`session_id` state in memory (`SessionManager`). Each request undergoes raw JSON parsing and strict `400` validation before entering a per-session `asyncio.Lock` that enforces idempotency, `409` mismatch/stale checks, `gap_timeout_ms` (`1500ms`) out-of-order reordering, deterministic English-to-AST rule compilation (`compiler.py`), `8` built-in facts + `49` history features (`features.py`), and the 7-step banking pipeline (`engine.py`).

**Tech Stack:** Python 3.14, FastAPI, Uvicorn (`--workers 1`), `pytest`, `httpx` (ASGI test client), Docker / Railway (`Procfile`).

**Spec:** `docs/superpowers/specs/2026-12-10-night-watch-design.md`

## Global Constraints
- Expose `GET /health` returning `{"status":"ok"}` (`200`) and `POST /decide` answering within `8` seconds (including `1500ms` OOO waits).
- Deploy as a single-worker ASGI process (`--workers 1`) so in-memory `SessionState` is shared across concurrent requests.
- Never use FastAPI/Pydantic default `422` validation; return exact `400 {"error":"<CODE>"}` bodies and reserve `422` solely for `COMPILATION_FAILED`.
- Strict JSON types: check `isinstance(x, bool)` before `isinstance(x, int)`; handle arbitrary-precision integers (>32-bit); use Unicode NFC + lowercase for `contains_any`.
- Use Dhaka time (`UTC+06:00`) for `txn.hour`, `hold_capacity_per_hour`, and `counterparty.first_seen_days`; never use `received_at` in rules, features, or pipeline logic.
- Never add custom heuristic fraud checks beyond compiled ruleset text; treat undefined concepts/windows as missing (`__unknown__`).

## Review Focus
- Python `bool` vs `int` conflation (`True == 1`): operators, `PAYLOAD_MISMATCH`, and distinct-value sets must distinguish `bool` from `int`.
- Undefined concepts or unsupported feature windows (e.g., `"risk score"`, `"5 minutes"` for `out_count`) must compile to `__unknown__` (`missing`, `200 ACK`), never `422` and never bind to the wrong window.
- `ANALYST_VERDICT` (`FRAUD`) on a `TRANSFER` that was `APPROVE`d or `DECLINE`d must have no money effect yet still mark `counterparty.confirmed_fraud = True`.
- `f.last_memo` / `f.last_out_memo` when the latest earlier transfer lacks a memo must return `null` rather than falling back to an older transfer's memo.
- Chained dropped `seq`s (`seq=3` and `seq=5` dropped with `seq=4` and `seq=6` arriving `50ms` apart) must resolve via per-arrival `gap_timeout_ms` deadlines well under `8s`, and `400` errors must never alter `seq` state.

---

### Task 1: Project Scaffolding & Core Data Models

**Files:**
- Create: `.gitignore`
- Create: `requirements.txt`
- Create: `Dockerfile`
- Create: `Procfile`
- Create: `app/__init__.py`
- Create: `app/models.py`
- Test: `tests/test_models.py`

**Interfaces:**
- Produces:
  - `app/models.py`: `DHAKA_TZ`, `EVENT_TYPES`, `MONEY_IN_TYPES`, `MONEY_OUT_TYPES`, `NON_MONEY_TYPES`, `RAILS`, `SEGMENTS`, `AGE_BANDS`, `ENTRY_MODES`, `VERDICTS`, `DECISIONS`, `FRAUD_REASONS`, `typed_key(val: Any) -> tuple[str, Any]`, `json_type_name(val: Any) -> str`, `ConditionNode` (`ConditionLeaf`, `ConditionAll`, `ConditionAny`, `ConditionNot`), `CompiledRule`, `CompiledRuleset`, `AccountState`, `OpenHold`, `SessionState`, `CompilationError`.

- [ ] **Step 1: Write the failing test**

```python
# tests/test_models.py
from datetime import timezone, timedelta
from app.models import DHAKA_TZ, EVENT_TYPES, MONEY_IN_TYPES, MONEY_OUT_TYPES, typed_key, json_type_name

def test_constants_and_typed_key():
    assert DHAKA_TZ == timezone(timedelta(hours=6))
    assert len(EVENT_TYPES) == 15
    assert MONEY_IN_TYPES == {"SALARY_CREDIT", "REMITTANCE_IN"}
    assert MONEY_OUT_TYPES == {"TRANSFER", "MFS_CASHOUT", "CARD_TXN", "BILL_PAY"}
    assert typed_key(True) != typed_key(1)
    assert typed_key(False) != typed_key(0)
    assert typed_key("1") != typed_key(1)
    assert len({typed_key(True), typed_key(1), typed_key("1")}) == 3
    assert json_type_name(True) == "bool"
    assert json_type_name(1) == "int"
```

- [ ] **Step 2: Run test to verify it fails**

Run: `pytest tests/test_models.py -v`
Expected: FAIL with `ModuleNotFoundError: No module named 'app'`

- [ ] **Step 3: Create scaffolding (`requirements.txt`, `.gitignore`, `Dockerfile`, `Procfile`) and `app/models.py`**

- `.gitignore`: ignore `.venv/`, `__pycache__/`, `.pytest_cache/`, `*.pyc`, `.DS_Store`. (Keep `problem_set/` untracked or excluded if desired; do not ignore `docs/`).
- `requirements.txt`: `fastapi>=0.115.0`, `uvicorn[standard]>=0.32.0`, `pytest>=8.0.0`, `httpx>=0.27.0`.
- `Procfile`: `web: uvicorn app.main:app --host 0.0.0.0 --port ${PORT:-8000} --workers 1`.
- `Dockerfile`: `python:3.12-slim`, install `requirements.txt`, `CMD ["sh", "-c", "uvicorn app.main:app --host 0.0.0.0 --port ${PORT:-8000} --workers 1"]`.
- `app/models.py`: define all exact enum sets from `PS §7–8`, `typed_key`, `json_type_name`, `CompilationError`, AST dataclasses, and `SessionState` (storing `accounts`, `rules`, `history`, `stored_responses`, `skipped_seqs`, `next_seq`, `pending`, `open_holds`, `holds_used_by_hour`, `confirmed_fraud_payees`, `lock`).

- [ ] **Step 4: Install dependencies (in `.venv` or system) and run test to verify it passes**

Run: `python3 -m venv .venv && .venv/bin/pip install -r requirements.txt && .venv/bin/pytest tests/test_models.py -v`
Expected: PASS

- [ ] **Step 5: Commit**

```bash
git init
git add .gitignore requirements.txt Dockerfile Procfile app/__init__.py app/models.py tests/test_models.py
git commit -m "chore: scaffold project and core models"
```

---

### Task 2: Request Validation (`400`) & Canonical Payload Equality (`409`)

**Files:**
- Create: `app/validation.py`
- Test: `tests/test_validation.py`

**Interfaces:**
- Consumes: `app/models.py` (`EVENT_TYPES`, `RAILS`, `SEGMENTS`, `AGE_BANDS`, `ENTRY_MODES`, `VERDICTS`, `DECISIONS`, `FRAUD_REASONS`, `typed_key`).
- Produces:
  - `validate_event_schema(event: dict[str, Any]) -> tuple[str, int] | None` (returns `(error_code, 400)` or `None` if valid).
  - `parse_iso_ts(ts_str: str) -> datetime` (raises `ValueError` on malformed string).
  - `canonical_equal(a: Any, b: Any) -> bool` (deep equality distinguishing `bool` from `int`, independent of dict key order).

- [ ] **Step 1: Write the failing tests**

```python
# tests/test_validation.py
from app.validation import validate_event_schema, canonical_equal, parse_iso_ts

def test_valid_transfer_and_optional_memo():
    ev = {
        "session_id": "S-1", "seq": 2, "type": "TRANSFER",
        "ts": "2026-12-10T23:20:00+06:00", "received_at": "2026-12-10T23:20:03+06:00",
        "customer": {"id": "C-1", "segment": "SALARIED", "age_band": "26-35",
                     "account_age_days": 10, "last_active_days": 0, "avg_monthly_out": 0, "home_geo": "Dhaka"},
        "account_id": "A-1", "amount": 500, "rail": "NPSB", "device_id": "D-1", "geo": "Dhaka",
        "counterparty": {"account_id": "X-1", "bank": "EBL", "name": "Bob", "first_seen": None},
        "extra_ignored": 123,
    }
    assert validate_event_schema(ev) is None

def test_missing_vs_invalid_fields_and_unknown_type():
    assert validate_event_schema({"session_id": "S-1", "seq": 1, "type": "BOGUS", "ts": "2026-12-10T22:00:00+06:00", "received_at": "2026-12-10T22:00:00+06:00"}) == ("UNKNOWN_TYPE", 400)
    assert validate_event_schema({"session_id": "S-1", "seq": True, "type": "SESSION_END", "ts": "2026-12-10T22:00:00+06:00", "received_at": "2026-12-10T22:00:00+06:00"}) == ("INVALID_FIELD", 400)
    assert validate_event_schema({"session_id": "S-1", "seq": 2, "type": "SESSION_START", "ts": "2026-12-10T22:00:00+06:00", "received_at": "2026-12-10T22:00:00+06:00", "config": {"night_start": "2026-12-10T22:00:00+06:00", "night_end": "2026-12-11T04:00:00+06:00", "hold_capacity_per_hour": 1, "gap_timeout_ms": 1500, "accounts": [], "rules": {"version": "R-1", "default": {"decision": "APPROVE", "reason": "NONE"}, "rules": []}}}) == ("INVALID_FIELD", 400)

def test_canonical_equal_strict_bool_vs_int():
    assert canonical_equal({"a": 1, "b": 2}, {"b": 2, "a": 1}) is True
    assert canonical_equal({"a": True}, {"a": 1}) is False
```

- [ ] **Step 2: Run test to verify it fails**

Run: `.venv/bin/pytest tests/test_validation.py -v`
Expected: FAIL with `ModuleNotFoundError: No module named 'app.validation'`

- [ ] **Step 3: Implement `app/validation.py`**

Implement strict validation for:
- Envelope (`session_id`, `seq >= 1`, `type in EVENT_TYPES`, `ts`, `received_at >= ts`).
- `SESSION_START` (`seq == 1`, `config` fields + `accounts` items + `rules` presence).
- All 14 other event types (`ANALYST_VERDICT`, `BENEFICIARY_ADD`, `BILL_PAY`, `CARD_TXN`, `DEVICE_CHANGE`, `LOGIN`, `MFS_CASHOUT`, `PASSWORD_RESET`, `REMITTANCE_IN`, `RULES_UPDATE`, `SALARY_CREDIT`, `SESSION_END`, `SIM_SWAP`, `TRANSFER`), checking `MISSING_FIELD` (absent or `None` for required keys, including `counterparty.first_seen` key presence) before `INVALID_FIELD` (wrong type, `bool` passed as `int`, `amount <= 0`, negative counts, invalid enums, invalid `YYYY-MM-DD` date on `first_seen`, invalid timestamp).
- `canonical_equal(a, b)` handling nested dicts/lists with strict `type` checks (`bool` != `int`).

- [ ] **Step 4: Run test to verify it passes**

Run: `.venv/bin/pytest tests/test_validation.py -v`
Expected: PASS

- [ ] **Step 5: Commit**

```bash
git add app/validation.py tests/test_validation.py
git commit -m "feat: add strict event schema validation and canonical equality"
```

---

### Task 3: Deterministic English Rule Compiler (`app/compiler.py`)

**Files:**
- Create: `app/compiler.py`
- Test: `tests/test_compiler.py`

**Interfaces:**
- Consumes: `app/models.py` (`ConditionLeaf`, `ConditionAll`, `ConditionAny`, `ConditionNot`, `CompiledRule`, `CompiledRuleset`, `CompilationError`, `DECISIONS`, `FRAUD_REASONS`, `RAILS`, `SEGMENTS`, `AGE_BANDS`, `ENTRY_MODES`, `VERDICTS`, `EVENT_TYPES`).
- Produces:
  - `compile_ruleset(rules_obj: dict[str, Any]) -> CompiledRuleset` (raises `CompilationError` if uncompilable).
  - `compile_rule_text(rule_id: str, priority: int, enabled: bool, text: str) -> CompiledRule`
  - `extract_referenced_facts(rule: CompiledRule) -> set[str]` (returns all `fact` keywords referenced in `rule.when`).

- [ ] **Step 1: Write the failing tests**

```python
# tests/test_compiler.py
from app.compiler import compile_ruleset, extract_referenced_facts
from app.models import ConditionAll, ConditionAny, ConditionLeaf, ConditionNot

def test_compile_night0_r1_and_r2_rules():
    ruleset = compile_ruleset({
        "version": "R-2",
        "default": {"decision": "APPROVE", "reason": "NONE"},
        "rules": [
            {
                "id": "R-ATO-02", "priority": 10, "enabled": True,
                "text": "Decline it as an account takeover and freeze the account when three things come together: the customer's latest SIM swap was 60 minutes ago or less, it's a transfer to a payee this customer has never paid before, and either the amount is at least 50000 Taka or this account already made at least 1 outgoing payment (a transfer, MFS cash-out, card payment or bill payment) in the 10 minutes before this one. Once that matches, don't check any further rules."
            },
            {
                "id": "R-ATO-03", "priority": 20, "enabled": True,
                "text": "If the customer has failed to log in 2 or more times in the 45 minutes before this event, and their SIM was swapped 60 minutes ago or less, hold it for the analysts as an account takeover, and keep checking the rest."
            },
        ],
    })
    r1, r2 = ruleset.rules
    assert r1.decision == "DECLINE" and r1.reason == "ACCOUNT_TAKEOVER" and r1.freeze is True and r1.stop is True
    assert extract_referenced_facts(r1) == {"f.mins_since_sim_swap", "counterparty.is_new", "event.amount", "f.out_count_10m"}
    assert r2.decision == "HOLD" and r2.reason == "ACCOUNT_TAKEOVER" and r2.freeze is False and r2.stop is False
    assert extract_referenced_facts(r2) == {"f.failed_logins_45m", "f.mins_since_sim_swap"}

def test_unknown_concept_and_unsupported_window_compile_to_missing():
    ruleset = compile_ruleset({
        "version": "R-X",
        "default": {"decision": "APPROVE", "reason": "NONE"},
        "rules": [
            {
                "id": "R-UNK-1", "priority": 10, "enabled": True,
                "text": "If the customer's risk score is 80 or more, decline it as card testing, and don't check any further rules."
            },
            {
                "id": "R-UNK-2", "priority": 20, "enabled": True,
                "text": "If the number of outgoing payments (transfers, MFS cash-outs, card payments or bill payments) from the same account in the 5 minutes before this one is 3 or more, hold it for the analysts as mule activity, and keep checking the rest."
            },
        ],
    })
    assert ruleset.rules[0].when == ConditionLeaf(fact="__unknown__", op="gte", value=80)
    assert ruleset.rules[1].when == ConditionLeaf(fact="__unknown__", op="gte", value=3)

def test_strict_types_contains_any_empty_lists_and_not():
    ruleset = compile_ruleset({
        "version": "R-T",
        "default": {"decision": "APPROVE", "reason": "NONE"},
        "rules": [
            {
                "id": "R-1", "priority": 1, "enabled": True,
                "text": 'If it is not the case that both whether the payee is new equals the number 1 and the memo contains any of these, ignoring case: "Cash", "জরুরি", then approve it with no fraud reason, and keep checking the rest.'
            },
            {
                "id": "R-2", "priority": 2, "enabled": True,
                "text": 'If the merchant country is none of these: "BD" and all of an empty list of conditions are met, which is always true, then hold it as card testing, and don\'t check any further rules.'
            },
        ],
    })
    assert isinstance(ruleset.rules[0].when, ConditionNot)
    assert ruleset.rules[1].when == ConditionAll(children=[
        ConditionLeaf(fact="event.merchant.country", op="not_in", value=["BD"]),
        ConditionAll(children=[]),
    ])
```

- [ ] **Step 2: Run test to verify it fails**

Run: `.venv/bin/pytest tests/test_compiler.py -v`
Expected: FAIL with `ModuleNotFoundError: No module named 'app.compiler'`

- [ ] **Step 3: Implement `app/compiler.py`**

Implement:
- Position-independent outcome + stop extractor covering all `§1.7` / `§2` outcome templates (`approve/hold/decline`, 6 reasons, `freeze`, `stop`).
- Quote-safe clause splitter & recursive-descent combinator parser (`not`, `both ... and ...`, `either ... or ...`, `all of these:`, `any one of these:`, spoken counts `"three things ..."`, `"all of an empty list..."`, `"any of an empty list..."`, `"on top of both of those"`, flat conjunctions/disjunctions).
- Full operator + typed-literal parser (`"the number X"`, `"the string \"X\""`, `true/false`, `null`, quoted strings, digits with optional units, enum phrases, lists with `"is one of"` / `"is none of"` / `"contains any of these, ignoring case:"`, empty lists).
- Two-stage Keyword Table linker covering all `8` built-in facts, `49` features (exact `{N}` enforcement), `34` `event.*` fields, and `12` event types, plus strict guards routing undefined concepts/unsupported windows to `__unknown__`.

- [ ] **Step 4: Run test to verify it passes**

Run: `.venv/bin/pytest tests/test_compiler.py -v`
Expected: PASS

- [ ] **Step 5: Commit**

```bash
git add app/compiler.py tests/test_compiler.py
git commit -m "feat: add deterministic English rule compiler"
```

---

### Task 4: Built-in Facts, All 49 Features & Condition Evaluator (`app/features.py`)

**Files:**
- Create: `app/features.py`
- Test: `tests/test_features.py`

**Interfaces:**
- Consumes: `app/models.py` (`DHAKA_TZ`, `MONEY_OUT_TYPES`, `typed_key`, `json_type_name`, `ConditionNode`, `SessionState`).
- Produces:
  - `compute_fact(fact_name: str, event: dict[str, Any], session: SessionState) -> Any` (returns `None` for missing/null).
  - `compute_facts_map(fact_names: Iterable[str], event: dict[str, Any], session: SessionState) -> dict[str, Any]` (includes built-in + `f.*` only, excludes `event.*` and `__unknown__`).
  - `eval_condition(node: ConditionNode, event: dict[str, Any], session: SessionState, fact_cache: dict[str, Any]) -> bool`.

- [ ] **Step 1: Write the failing tests**

```python
# tests/test_features.py
from app.features import compute_fact, compute_facts_map, eval_condition
from app.models import AccountState, ConditionLeaf, ConditionNot, SessionState

def test_inclusive_windows_empty_defaults_and_distinct_types():
    sess = SessionState(
        session_id="S-1", night_start="2026-12-10T22:00:00+06:00",
        night_end="2026-12-11T04:00:00+06:00", hold_capacity_per_hour=5, gap_timeout_ms=1500,
    )
    sess.accounts["A-1"] = AccountState(account_id="A-1", customer_id="C-1", available_balance=50000)
    # Earlier MFS_CASHOUT with agent_id="AG-1" at 22:10; current MFS_CASHOUT with agent_id="AG-2" at 23:40 (exact 90m boundary!)
    sess.history.append({"seq": 2, "type": "MFS_CASHOUT", "ts": "2026-12-10T22:10:00+06:00", "account_id": "A-1", "customer": {"id": "C-1"}, "agent_id": "AG-1", "amount": 1000})
    cur = {"seq": 3, "type": "MFS_CASHOUT", "ts": "2026-12-10T23:40:00+06:00", "account_id": "A-1", "customer": {"id": "C-1", "home_geo": "Dhaka", "avg_monthly_out": 0}, "agent_id": "AG-2", "geo": "Dhaka", "amount": 2000}
    assert compute_fact("f.agents_90m", cur, sess) == 2  # inclusive of both ends and current event
    assert compute_fact("f.cash_max_45m", cur, sess) is None  # 90m ago > 45m -> missing
    assert compute_fact("f.cashouts_10m", cur, sess) == 0  # current event does not count
    assert compute_fact("txn.amount_pct_of_monthly_avg", cur, sess) == 200000  # max(1, 0)

def test_last_memo_no_fallback_when_latest_lacks_memo():
    sess = SessionState(session_id="S-1", night_start="", night_end="", hold_capacity_per_hour=1, gap_timeout_ms=1500)
    sess.history.append({"seq": 2, "type": "TRANSFER", "ts": "2026-12-10T22:00:00+06:00", "account_id": "A-1", "memo": "old"})
    sess.history.append({"seq": 3, "type": "TRANSFER", "ts": "2026-12-10T22:05:00+06:00", "account_id": "A-1", "memo": None})
    cur = {"seq": 4, "type": "TRANSFER", "ts": "2026-12-10T22:10:00+06:00", "account_id": "A-1"}
    assert compute_fact("f.last_memo", cur, sess) is None

def test_missing_fact_neq_is_false_and_not_inverts():
    sess = SessionState(session_id="S-1", night_start="", night_end="", hold_capacity_per_hour=1, gap_timeout_ms=1500)
    cur = {"seq": 2, "type": "TRANSFER", "ts": "2026-12-10T22:10:00+06:00", "account_id": "A-1"}
    leaf = ConditionLeaf(fact="event.merchant.category", op="neq", value="GROCERY")
    assert eval_condition(leaf, cur, sess, {}) is False
    assert eval_condition(ConditionNot(child=leaf), cur, sess, {}) is True
```

- [ ] **Step 2: Run test to verify it fails**

Run: `.venv/bin/pytest tests/test_features.py -v`
Expected: FAIL with `ModuleNotFoundError: No module named 'app.features'`

- [ ] **Step 3: Implement `app/features.py`**

Implement:
- All `8` built-in facts (`account.balance`, `txn.hour`, `txn.geo_is_home`, `txn.amount_pct_of_monthly_avg`, `counterparty.is_new`, `counterparty.first_seen_days`, `counterparty.confirmed_fraud`, `counterparty.mins_since_beneficiary_add`).
- Data-driven descriptor table for all `49` features (`f.*`), handling inclusive `[t - W, t]` window bounds, current-event inclusion (`6` inclusive features), `None` when current key missing, `0` vs `None` empty semantics (`4` max features return `None`), `typed_key` distinct counting, and latest-event field lookup without fallback.
- `eval_condition` supporting all 10 operators with strict JSON typing, Unicode NFC + lowercase `contains_any`, and missing-fact false semantics.

- [ ] **Step 4: Run test to verify it passes**

Run: `.venv/bin/pytest tests/test_features.py -v`
Expected: PASS

- [ ] **Step 5: Commit**

```bash
git add app/features.py tests/test_features.py
git commit -m "feat: implement all built-in facts, 49 features, and condition evaluator"
```

---

### Task 5: 7-Step Bank Pipeline, Ledger, Hold Capacity, Verdicts & Freezes (`app/engine.py`)

**Files:**
- Create: `app/engine.py`
- Test: `tests/test_engine.py`

**Interfaces:**
- Consumes: `app/models.py`, `app/compiler.py` (`compile_ruleset`, `extract_referenced_facts`), `app/features.py` (`compute_facts_map`, `eval_condition`).
- Produces:
  - `process_event_in_order(session: SessionState, event: dict[str, Any]) -> tuple[int, dict[str, Any]]` (executes `SESSION_START`, `RULES_UPDATE`, `ANALYST_VERDICT`, non-money `ACK`, money-in, or 7-step money-out pipeline; updates ledger/holds/freezes/confirmed_fraud/history and returns `(http_status, response_dict)`).

- [ ] **Step 1: Write the failing tests**

```python
# tests/test_engine.py
from app.engine import process_event_in_order
from app.models import AccountState, CompiledRuleset, SessionState

def test_internal_transfer_hold_verdict_and_confirmed_fraud_on_approved_transfer():
    sess = SessionState(session_id="S-1", night_start="2026-12-10T22:00:00+06:00", night_end="2026-12-11T04:00:00+06:00", hold_capacity_per_hour=1, gap_timeout_ms=1500)
    sess.accounts["A-1"] = AccountState(account_id="A-1", customer_id="C-1", available_balance=10000)
    sess.accounts["A-2"] = AccountState(account_id="A-2", customer_id="C-2", available_balance=500)
    sess.rules = CompiledRuleset(version="R-1", default_decision="APPROVE", default_reason="NONE", rules=[])
    # Approve an INTERNAL transfer -> credits A-2 immediately
    status, body = process_event_in_order(sess, {
        "session_id": "S-1", "seq": 2, "type": "TRANSFER", "ts": "2026-12-10T22:10:00+06:00",
        "received_at": "2026-12-10T22:10:00+06:00", "account_id": "A-1", "amount": 2000, "rail": "INTERNAL",
        "device_id": "D-1", "geo": "Dhaka", "customer": {"id": "C-1", "avg_monthly_out": 1000, "home_geo": "Dhaka"},
        "counterparty": {"account_id": "A-2", "bank": "Byte", "name": "C2", "first_seen": None},
    })
    assert status == 200 and body["decision"] == "APPROVE"
    assert sess.accounts["A-1"].available_balance == 8000
    assert sess.accounts["A-2"].available_balance == 2500
    # FRAUD verdict on approved TRANSFER has no money effect, but marks A-2 confirmed_fraud
    v_status, v_body = process_event_in_order(sess, {
        "session_id": "S-1", "seq": 3, "type": "ANALYST_VERDICT", "ts": "2026-12-10T22:15:00+06:00",
        "received_at": "2026-12-10T22:15:00+06:00", "ref_seq": 2, "verdict": "FRAUD",
    })
    assert v_status == 200 and v_body["decision"] == "ACK"
    assert sess.accounts["A-1"].available_balance == 8000
    assert "A-2" in sess.confirmed_fraud_payees
```

- [ ] **Step 2: Run test to verify it fails**

Run: `.venv/bin/pytest tests/test_engine.py -v`
Expected: FAIL with `ModuleNotFoundError: No module named 'app.engine'`

- [ ] **Step 3: Implement `app/engine.py`**

Implement:
- `SESSION_START` / `RULES_UPDATE` compilation handling (including `422 COMPILATION_FAILED` where `SESSION_START` leaves empty rules and `RULES_UPDATE` preserves prior ruleset).
- `ANALYST_VERDICT` (open-hold release/capture + `INTERNAL` delayed credit on `LEGIT` + `confirmed_fraud` side effect on `TRANSFER` regardless of decision).
- 7-step money pipeline (`SALARY_CREDIT` / `REMITTANCE_IN` credit even if frozen; frozen check; insufficient funds check; rule engine with `(priority, id)` sort, `facts` over enabled rules, `stop` short-circuit, `DECLINE > HOLD > APPROVE` precedence, ordered deduplicated `reason_codes`; Dhaka-hour `hold_capacity_per_hour` override preserving `matched_rules`; permanent `FREEZE` action; ledger mutation + `balance_after` + `explanation`).
- Append valid event to `session.history`.

- [ ] **Step 4: Run test to verify it passes**

Run: `.venv/bin/pytest tests/test_engine.py -v`
Expected: PASS

- [ ] **Step 5: Commit**

```bash
git add app/engine.py tests/test_engine.py
git commit -m "feat: implement 7-step bank pipeline, ledger, holds, verdicts, and freezes"
```

---

### Task 6: Per-Session Concurrency, OOO Reordering, Gap Timeout & Idempotency (`app/session.py`)

**Files:**
- Create: `app/session.py`
- Test: `tests/test_ooo.py`

**Interfaces:**
- Consumes: `app/models.py`, `app/validation.py` (`validate_event_schema`, `canonical_equal`), `app/engine.py` (`process_event_in_order`).
- Produces:
  - `SessionManager`: async `handle_raw_body(raw_body: bytes) -> tuple[int, dict[str, Any]]` and `handle_event(payload: dict[str, Any]) -> tuple[int, dict[str, Any]]`.

- [ ] **Step 1: Write the failing tests**

```python
# tests/test_ooo.py
import asyncio, json
from app.session import SessionManager

def _start(sid="S-1", gap=150):
    return {
        "session_id": sid, "seq": 1, "type": "SESSION_START",
        "ts": "2026-12-10T22:00:00+06:00", "received_at": "2026-12-10T22:00:00+06:00",
        "config": {
            "night_start": "2026-12-10T22:00:00+06:00", "night_end": "2026-12-11T04:00:00+06:00",
            "hold_capacity_per_hour": 5, "gap_timeout_ms": gap,
            "accounts": [{"account_id": "A-1", "customer_id": "C-1", "balance": 10000}],
            "rules": {"version": "R-1", "default": {"decision": "APPROVE", "reason": "NONE"}, "rules": []},
        },
    }

def test_ooo_wave_gap_timeout_stale_seq_and_idempotency():
    async def run():
        mgr = SessionManager()
        assert (await mgr.handle_event(_start()))[0] == 200
        # seq 4 arrives while seq 2 & 3 missing; seq 6 arrives 30ms later -> chained gaps resolve in ~150ms, not 300ms
        ev4 = {"session_id": "S-1", "seq": 4, "type": "SIM_SWAP", "ts": "2026-12-10T22:04:00+06:00", "received_at": "2026-12-10T22:04:00+06:00", "customer": {"id": "C-1", "segment": "SALARIED", "age_band": "26-35", "account_age_days": 10, "last_active_days": 1, "avg_monthly_out": 0, "home_geo": "Dhaka"}}
        ev6 = dict(ev4, seq=6, ts="2026-12-10T22:06:00+06:00", received_at="2026-12-10T22:06:00+06:00")
        t4 = asyncio.create_task(mgr.handle_event(ev4))
        await asyncio.sleep(0.03)
        t6 = asyncio.create_task(mgr.handle_event(ev6))
        r4, r6 = await asyncio.gather(t4, t6)
        assert r4[0] == 200 and r6[0] == 200
        # Late seq 3 -> 409 STALE_SEQ
        ev3 = dict(ev4, seq=3, ts="2026-12-10T22:03:00+06:00", received_at="2026-12-10T22:03:00+06:00")
        assert await mgr.handle_event(ev3) == (409, {"error": "STALE_SEQ"})
        # Duplicate seq 4 -> 200 ACK; mismatch seq 4 -> 409 PAYLOAD_MISMATCH
        assert await mgr.handle_event(ev4) == r4
        assert await mgr.handle_event(dict(ev4, ts="2026-12-10T22:04:01+06:00")) == (409, {"error": "PAYLOAD_MISMATCH"})
    asyncio.run(run())
```

- [ ] **Step 2: Run test to verify it fails**

Run: `.venv/bin/pytest tests/test_ooo.py -v`
Expected: FAIL with `ModuleNotFoundError: No module named 'app.session'`

- [ ] **Step 3: Implement `app/session.py`**

Implement:
- `handle_raw_body`: parse JSON (`MALFORMED_JSON` on failure or non-dict).
- `handle_event`: run `validate_event_schema`, check `UNKNOWN_SESSION` and `UNKNOWN_ACCOUNT` (before touching `seq` state!).
- Per-session `asyncio.Lock` managing `stored_responses`, `skipped_seqs`, `next_seq`, `pending` (`PendingEntry(payload, future, arrival_monotonic)`), duplicate/mismatch while pending, contiguous drain on `seq == next_seq`, and background gap-timeout timer per session anchored to `earliest_pending.arrival_monotonic + gap_timeout_ms / 1000.0`.

- [ ] **Step 4: Run test to verify it passes**

Run: `.venv/bin/pytest tests/test_ooo.py -v`
Expected: PASS

- [ ] **Step 5: Commit**

```bash
git add app/session.py tests/test_ooo.py
git commit -m "feat: add async session manager with OOO reordering and gap timeout"
```

---

### Task 7: FastAPI App, Night 0 End-to-End Verification & Deployment Docs

**Files:**
- Create: `app/main.py`
- Create: `tests/test_night0.py`
- Create: `tests/test_api.py`
- Create: `README.md`

**Interfaces:**
- Consumes: `app/session.py` (`SessionManager`).
- Produces:
  - `app/main.py`: `app` (`FastAPI`), `GET /health`, `POST /decide`.

- [ ] **Step 1: Write the failing tests (`tests/test_night0.py` & `tests/test_api.py`)**

```python
# tests/test_night0.py
import json
from pathlib import Path
from fastapi.testclient import TestClient
from app.main import app

def test_night_0_exact_replay():
    data = json.loads(Path("problem_set/Night_Watch_Night_0.json").read_text())
    with TestClient(app) as client:
        assert client.get("/health").json() == {"status": "ok"}
        for delivery in data["deliveries"]:
            resp = client.post("/decide", json=delivery["event"])
            assert resp.status_code == delivery["status"]
            body = resp.json()
            expected = delivery["body"]
            for key in ("decision", "reason_codes", "matched_rules", "actions", "balance_after", "facts"):
                if key in expected:
                    assert body.get(key) == expected[key]
            if "balance_after" in expected:
                assert isinstance(body.get("explanation"), str) and len(body["explanation"]) > 0
```

- [ ] **Step 2: Run test to verify it fails**

Run: `.venv/bin/pytest tests/test_night0.py -v`
Expected: FAIL with `ModuleNotFoundError: No module named 'app.main'`

- [ ] **Step 3: Implement `app/main.py` and `README.md`**

- `app/main.py`: instantiate `SessionManager` on app state/lifespan, expose `GET /health` -> `{"status": "ok"}`, `POST /decide` reading `await request.body()` and returning `JSONResponse(status_code=status, content=body)`.
- `README.md`: setup, local run (`uvicorn app.main:app --host 0.0.0.0 --port 8000 --workers 1`), Railway deployment instructions, tech stack, and AI tools disclosure (`Antigravity` / `Gemini`).

- [ ] **Step 4: Run full test suite**

Run: `.venv/bin/pytest -v`
Expected: All tests in `tests/` PASS with 0 failures and 0 skipped assertions.

- [ ] **Step 5: Commit**

```bash
git add app/main.py tests/test_night0.py tests/test_api.py README.md
git commit -m "feat: add FastAPI endpoints, Night 0 integration test, and README"
```
