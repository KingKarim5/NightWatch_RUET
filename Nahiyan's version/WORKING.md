# WORKING.md — central work log for Night Watch

The one place to learn what has been done, why, and what is left. **Read this first. After every
prompt or work session, add an entry to the Prompt log (template at the bottom) and update Status.**

Problem: RUET CSE Fest 2K27 · BYTE CITY AI Hackathon · Mission 01 "Night Watch" (build window
10 Dec 2026, 6–10 PM BST; evaluation 10 Dec 10 PM → 12 Dec 10 PM). Source documents are in `problem_set/`
(the organizer PDFs are git-ignored and stay local; only the Night 0 JSON is committed).
Repository: https://github.com/KingKarim5/NightWatch_RUET. This file lives in the folder `Nahiyan's version/`,
a self-contained project; paths below are relative to that folder. Shafin's FastAPI version is at the repository root.

---

## 1. Status (update every session)

| Area | State |
|---|---|
| Service (`/health`, `/decide`) | Done, single process, in-memory state |
| Night 0 replay | **40/40 checks** in-process and over real HTTP |
| Test suite | **266 passing** (`pytest -q`): 129 blind rule wordings, 58 spec corner cases; CI runs the tests and the Night 0 replay on every push |
| Load | 6 concurrent nights × 30-request rush: no errors. Higher local loads are limited by the Windows test machine, not the engine (0 timeouts, 0 exceptions in logs) |
| LLM fallback | Built, unit-tested with a stub, **not tested live** (no API key on the dev machine). Waits at most `NW_LLM_WAIT` (2.5 s) and never changes a ruleset mid-night |
| GitHub repo | Pushed to `main` as one commit on top of Shafin's history: his version unchanged at the root, this one in `Nahiyan's version/` |
| Deployment | **Live** at https://nightwatchruet-production.up.railway.app (Railway, Root Directory = `Nahiyan's version`). Night 0 replay against it: 40/40 |
| Explanation video | Not recorded |
| Participant Guidelines PDF | **Not in `problem_set/`**: conduct and submission-form rules are unverified. Add it and re-check §3 |

## 2. Submission checklist (Problem Statement §4, §12, §13)

- [ ] Public HTTPS base URL, `GET /health` → `{"status":"ok"}` within 90 s
- [ ] Exactly **one** instance and **one** worker (state is in memory)
- [ ] Always-on host (no sleep-on-idle): every `/decide` must answer within 8 s, for 48 hours
- [ ] Run `python tools/replay.py problem_set/Night_Watch_Night_0.json --url https://<host>`; expect 40/40
- [ ] GitHub repository, public or shared with the organizer account
- [ ] Explanation video (tie-break only); the README and §5 below are its script
- [ ] Submit the form before **10:00 PM**; no commits or redeploys after that
- [ ] Optional: set `ANTHROPIC_API_KEY` on the host to enable the LLM fallback

## 3. Rulebook compliance matrix

Audited against both PDFs, section by section. "Test" names the test that proves it.

| Spec | Requirement | Where | Test |
|---|---|---|---|
| PS §5 | `/health`, `/decide`; non-JSON or other statuses fail | `server.py` | replay |
| PS §5.1 | 422 only for SESSION_START / RULES_UPDATE, never expected → **we never send it**; always ACK, best-effort compile | `compiler.py` | test_compiler |
| PS §6 | seq 1 = SESSION_START, nights isolated, run concurrently | `engine.Engine` | test_isolation |
| PS §6 | duplicate → exactly the first answer, even after a rules change | `Session.submit` | test_duplicates |
| PS §6.2 | gap timeout `config.gap_timeout_ms`; late copy ≥ 4 s later → STALE_SEQ | `_arm_gap_timer` | test_lost_event |
| PS §7.2 | `received_at` used by no rule or step (only checked ≥ ts; ignored for duplicates) | `validation.py`, `canonical()` | test_duplicates |
| PS §7.3–7.7 | required fields; `memo` optional/null; `first_seen` key required, may be null | `validation.py` | test_validation |
| PS §8.1–8.2 | response shape; ACK body for non-money; `balance_after` + `explanation` on every money event; `facts` = all features/built-ins of enabled rules, null when missing, no `event.*` | `engine._money_out` | replay, test_combination |
| PS §8.3 | system codes ACCOUNT_FROZEN, INSUFFICIENT_FUNDS, HOLD_CAPACITY_EXCEEDED | `engine` | test_freeze, test_rush, test_hold_capacity |
| PS §8.4 | 400 MALFORMED_JSON / MISSING_FIELD / INVALID_FIELD / UNKNOWN_TYPE / UNKNOWN_SESSION / UNKNOWN_ACCOUNT (incl. INTERNAL payee); 409 PAYLOAD_MISMATCH / STALE_SEQ; invalid event changes no state and does not take its seq | `validation.py`, `engine` | test_validation, test_nan |
| PS §10.1 | available balance; HOLD reserves; money in always credited (even frozen); INTERNAL credit on approve, on LEGIT for holds | `engine` | test_verdicts, test_freeze |
| PS §10.2 | pipeline order 1–7 | `_money_out` | several |
| PS §10.3 | capacity per Dhaka clock hour of the event; only final HOLDs count; never returned | `_money_out` | test_hold_capacity |
| PS §10.4 | FRAUD release / LEGIT capture; no effect otherwise; FRAUD on TRANSFER → payee confirmed fraudster | `_verdict` | test_verdicts, test_confirmed_fraud |
| PS §10.5 | freeze permanent; later money-out → ACCOUNT_FROZEN | `_money_out` | test_freeze |
| PS §11.1 | Taka score = apply official rules exactly; **no fraud checks of our own** | everywhere | — |
| PS §12 | < 8 s per request incl. held-back events and compilation | budgets in `engine`, background compile | loadtest |
| RL §1.2 | priority ascending, ties by id codepoint; disabled rules skipped completely | `_money_out` | test_combination |
| RL §1.3–1.4 | operators; missing/null/wrong type → false (incl. neq, not_in); `not` flips; strict types; contains_any NFC + lower-case; empty-string element matches | `facts.eval_leaf` | test_spec_corners |
| RL §1.5 | built-ins (balance before event, Dhaka hour, geo_is_home only with geo, pct floor, payee facts) | `facts.FactContext` | test_parser, replay |
| RL §1.6 | features over full history (any decision), windows `[t−W, t]`, key match by type, include-current only where stated, undefined → missing | `facts.compute_feature`, `keywords.py` | test_spec_corners, replay |
| RL §1.7 | desk conventions (names, numbers, quotes, enums, types, boundaries, not/missing, lists, grouping, outcome words) | `nlrules.py` | test_parser, test_parser_blind (129 new phrasings) |
| RL §1.8 | failed compile: previous ruleset stays / default only | we never fail: lenient leaf → missing fact | test_compiler |
| RL §2 | every keyword of the table | `keywords.py`, `prompt.py` | test_parser |

## 4. Interpretation decisions (not stated outright in the PDFs)

| Question | Our choice | Why | Switch |
|---|---|---|---|
| Several rules match: which decision? | Strictest (DECLINE > HOLD > APPROVE) | **Confirmed by the organisers** (10 Dec) | `NW_COMBINE=first` |
| reason_codes with several matches | Reasons **only of the matched rules whose decision won** (organisers' clarification, 10 Dec), in evaluation order, NONE dropped, de-duplicated; `["NONE"]` if empty | Clarification; "Order matters", "`["NONE"]` when nothing to report". Dropping NONE and repeats is still our reading | `NW_REASON_DEDUPE=0` |
| Facts after a stop rule | Facts of **every** enabled rule are reported | "every feature … that an enabled rule of the live ruleset reads" | — |
| Give-up time for a missing seq | `gap_timeout_ms` + 1.5 s grace (`NW_GAP_GRACE_MS`, capped at 2 s) | Wave stagger ≤ 100 ms and late copies come ≥ 4 s after give-up (PS §6.2), so any wait under 4 s gives the same answers; the grace absorbs network jitter (seen live: requests from one burst reaching Railway > 1.5 s apart) | `NW_GAP_GRACE_MS=0` |
| Several holes in one burst | All waiting counts from the first event behind the hole; holes are given up together | Keeps every request within one gap timeout; the spec's stagger ≤ 100 ms makes this safe | — |
| Duplicate payload comparison | Whole body except `received_at` | **Confirmed by the organisers** (10 Dec): same session_id, seq and payload, received_at may differ | — |
| `received_at` earlier than `ts` | 400 INVALID_FIELD | "Never earlier than ts", so a valid event never has it | — |

## 5. Architecture in one minute (also the video script)

1. **Validation** rejects bad bodies before ordering, so an invalid event never takes its seq.
2. **Ordering**: each night parks events in `pending[seq]` and drains them strictly in order under one lock; a gap timer gives up lost events.
3. **Compiler**: the desk's English goes through a deterministic parser built on the published conventions. It masks quotes, lists, comparators and grouping words, reads the fixed outcome vocabulary, and matches each condition against a *declarative feature catalog* (measure × event types × key × window × filter × includes-current). Unsure → Claude fallback (validated JSON, outcome words always deterministic) → cache shared by all nights. Compilation runs in the background, so ACKs are instant.
4. **One generic feature engine** computes all ~45 features from their catalog entries.
5. **Pipeline + ledger** exactly as PS §10, with evidence-carrying explanations, e.g.
   `HOLD by R-ATO-03 (ACCOUNT_TAKEOVER); … R-ATO-03 matched: ([f.failed_logins_45m=2 >= 2: yes] AND [f.mins_since_sim_swap=15 <= 60: yes]).`
6. **Rule studio** `POST /compile {"text": "..."}` shows how any spoken rule compiles (confidence, facts read, undefined facts, plain rendering). The grader never calls it; it exists for judges, the video and debugging.

## 5b. Our engine vs the teammate's prototype (final check before push, 10 Dec 2026)

Both were run side by side: same events, every graded field compared (status, error code, decision,
reason_codes, matched_rules, actions, balance_after, every fact).

| Check | Ours (`nightwatch/`) | Prototype (`app/`, 76af943) |
|---|---|---|
| Night 0 replay | 40/40 | 40/40 |
| Differential fuzz: 220 random nights, 9,852 deliveries, rules both compilers read identically | identical on every field, except the row below | identical |
| Duplicate whose `received_at` differs (136 cases) | replays the first answer | 409 PAYLOAD_MISMATCH |
| Rule paraphrases (52, our suite) | 52/52 | 32/52 |
| Rule wordings it cannot read | never 422; unread part = missing fact (Rule Language §1.6.5) | 422 COMPILATION_FAILED, then old/no rules for the rest of the night |
| Timestamp with another offset (`...Z`) | INVALID_FIELD (format is always `+06:00`) | accepted |
| Out-of-order + rush load test (6 nights) | no problems, p50 672 ms | no problems, p50 1622 ms |
| Optional LLM fallback | yes | no |

Decision: deploy this version (`Nahiyan's version/`). Shafin's version stays unchanged at the repository root;
CI tests both. Rule combination (strictest decision wins,
reasons in order, NONE dropped, duplicates removed) was chosen independently by both versions.
Open risk, by design: if the grader ever tests PAYLOAD_MISMATCH by changing **only** `received_at`, ours
answers with the replay instead. We judged a re-stamped duplicate (idempotency, 9 marks) far more likely,
because §7.2 says `received_at` is network noise that no rule or step uses.

## 5c. Shafin's second push (10 Dec, 8:57 PM and 9:06 PM) vs this version

Commits `1805c53` and `b3f02be` touch only the repository root (not this folder). His engine now uses a copy of
this folder's parser **as pushed at 851bdb2** (`app/nw/nlrules.py` is byte-identical to that version, so it lacks entry #7's fixes)
and adopts our `received_at` and gap-timer choices. His README tells Railway to deploy the root.

| Check | This version | Root version (b3f02be) |
|---|---|---|
| Own tests | 266 pass | 514 pass |
| Night 0 | 40/40 | 40/40 |
| Organisers' reason_codes rule | Followed: winning decision's rules only | **Not followed**: reasons of every matched rule |
| 120 fuzzed nights, 5,454 deliveries | Same answers on all graded fields except 3; all 3 are the reason_codes rule above | |
| 129 blind rule wordings (entry #7) | 129/129 | **112/129**; 5 are silent wrong readings: balance read as amount, card id read as entry mode, `f.out_sum_30m` for `f.out_sum_30m_inc`, `f.payers_60m` for `f.senders_to_cp_60m`, a wrong geo condition; the rest become unknown (never match) |
| Load, 6 nights | no problems, p50 0.85 s | no problems, p50 1.54 s |

**Decision for the team:** deploy one of the two. This version follows the organisers' clarification and reads every tested wording; the root version would need both fixes (reason filter in `app/engine.py`, and `app/nw/` refreshed from this folder) before 10 PM.

## 6. How to continue

```bash
pip install -r requirements-dev.txt
pytest -q                                                    # everything must stay green
python tools/replay.py problem_set/Night_Watch_Night_0.json  # 40/40
uvicorn nightwatch.server:app --port 8000 --workers 1        # run locally
curl -X POST localhost:8000/compile -d '{"text":"If the amount is 50000 Taka or more, hold it as mule activity and keep checking the rest."}'
```

- **A new phrasing is misread** → add it to `CASES` in `tests/test_parser.py` (or `tests/test_parser_crosscheck.py`) first, then fix `nlrules.py`. The parser must stay *fail-closed*: when unsure, raise `ParseError` or mark the parse `loose`; never guess.
- **Feature semantics** live only in `keywords.py` (data) and `facts.py` (engine); the parser and the LLM prompt both read the same catalog.
- **Never** run more than one worker or instance. **Never** add fraud logic beyond the live rules (it lowers the Taka score).

## 7. Prompt log

### #1: build the solution (10 Dec 2026, ~6:30 PM)
**Asked:** act as the top team and build a winning, creative solution from the three problem files.
**Done:** read both PDFs and Night 0 in full. Built `nightwatch/` (validation, engine, features, NL compiler, LLM fallback, server), `tools/replay.py` (grader-style replay), `tools/loadtest.py`, deployment files (Dockerfile, Procfile, render.yaml), README. Night 0 = 40/40. Found and fixed stacking gap waits under load (holes now time out from first arrival). Two git commits.
**Left:** push to GitHub, deploy, API key, video.

### #2: central log + rulebook re-audit (10 Dec 2026)
**Asked:** create this WORKING.md so every prompt is tracked for whoever continues; re-read the rulebook and make sure everything is done properly, uniquely and efficiently. The "gravitas" skill was requested, but no skill of that name is installed, so the work was done directly.
**Done:** re-audited both PDFs (matrix in §3). Added: NaN/Infinity → MALFORMED_JSON; evidence-carrying explanations (`render.py`); `POST /compile` rule studio; this file. Tests 69 → 71.
**Found:** the Participant Guidelines PDF is missing from the workspace, so its rules are unchecked.
**Left:** same as #1, plus checking the Guidelines PDF once it is added.

### #3: prepare the repo for GitHub (10 Dec 2026)
**Asked:** refine the repo so it can be pushed to https://github.com/KingKarim5/NightWatch_RUET; do not push (a team member pushes manually).
**Found:** the GitHub repo already held a teammate's FastAPI prototype (`app/`, 10 commits, head `76af943`), so a plain push would have been rejected. Compared the two: both pass Night 0 (40/40). On our 52 rule paraphrases the prototype's compiler was exact on 32. The other way round, the prototype's 74 test wordings found 8 that our compiler got wrong, including one silent mis-map: "small card payments (amount 100 or less)" lost its filter.
**Done:**
- Fixed the 8 wordings in `nlrules.py`: amount filters in parentheses, a filter after the key phrase, parenthetical narrowing of "outgoing payment", lists of event types and age bands, "the login failed" → `event.success`, "it is a card payment" → `event.type`, values that name their field ("the customer is one of: elderly, student"), and "200 percent or more". Added `tests/test_parser_crosscheck.py`. Tests 71 → 79; Night 0 still 40/40.
- Repo: built local `main` on top of the remote's history, so the push is a fast-forward and the prototype stays in history. The prototype's `app/` is removed from the tree. Added `.gitattributes` (LF), merged `.gitignore` (organizer PDFs and `docs/` stay out, as the team had chosen), `.dockerignore`, `requirements-dev.txt`, `pyproject.toml` (pytest config), GitHub Actions CI. README: clone/setup, Railway steps, History, AI tools and credits.
**Left:** push (`git push origin main`), deploy on Railway, replay against the live URL, record the video, submit the form.

### #4: final check before push: ours vs the teammate's version (10 Dec 2026)
**Asked:** say what differs between what is already pushed (the teammate's prototype) and Claude's work; make sure no rule violation or corner case costs a penalty; keep the better version for the push.
**Done:** re-read both PDFs; read the prototype's engine, session and validation code; built a differential fuzzer (random nights with every event type, verdicts, holds, freezes, hour boundaries, rule updates, duplicates, mismatches and one-problem invalid events) and compared both services on 9,852 deliveries; ran the load test and a 422 test on both. Results in §5b. Checked our response shapes (ACK body, explanation on every money event, no `event.*` in facts, freeze then ACCOUNT_FROZEN). No code change was needed; tests 79/79, Night 0 40/40.
**Found:** the only engine difference is duplicates with a changed `received_at`; the prototype returns 422 on rule wordings it cannot read, which costs that event and every later decision.
**Left:** push `main` (fast-forward), deploy on Railway, replay against the live URL, video, form. The Participant Guidelines PDF is still not in the workspace (conduct rules unchecked).

### #5: keep the teammate's app in the repo (10 Dec 2026)
**Asked:** keep Shafin's app instead of removing it, without overwriting anything; and what to text him.
**Done:** rebuilt the unpushed local commits so `main` only adds to his history: `app/` is unchanged, his README is now `app/README.md`, his 9 test files moved to `tests_prototype/` (two names clash with ours). pytest runs both folders (`--import-mode=importlib`); `fastapi` added to `requirements-dev.txt` only. 160 tests pass (79 ours + 81 his); Night 0 40/40. The deployed service is still `nightwatch/`. The previous local main is saved as branch `pre-keep-app`. (Entry #3's "app/ is removed from the tree" no longer holds.)
**Left:** send Shafin the message, then `git push origin main` (fast-forward), deploy on Railway.

### #6: own folder for this version, then push (10 Dec 2026)
**Asked:** keep this work in a folder "Nahiyan's version" with its own README and everything, so the other members find it easily; then push.
**Done:** rebuilt the unpushed commit: the repository root is exactly Shafin's version again (his README, Dockerfile, `app/`, `tests/`), and this whole project moved into `Nahiyan's version/` (engine, tests, tools, Dockerfile, Procfile, render.yaml, requirements, pyproject, .gitignore, .dockerignore, README, this file, Night 0 sample). New at the root only: `.gitattributes`, `.github/workflows/ci.yml` (one job per version) and `problem_set/Night_Watch_Night_0.json` (Shafin's Night 0 test needed it). This replaces #5's `tests_prototype/` layout. Tests: 79 here, 81 at the root; Night 0 40/40. Pushed to `main` (fast-forward). Railway must use Root Directory `Nahiyan's version`.
**Left:** deploy on Railway (Root Directory!), replay against the live URL, video, form.

### #7: rulebook re-audit and corner-case testing (10 Dec 2026)
**Asked:** check both PDFs again for anything violated or missing, fix it, test many more corner cases.
**Done:** re-read both PDFs line by line against `facts.py`, `engine.py`, `validation.py`, `compiler.py`, `server.py`. The engine semantics matched every clause; no engine change was needed. Wrote two blind sets of 129 new rule wordings (every keyword, table-verbatim feature meanings, outcome-first, two sentences, deep nesting, typed values, empty lists) and fixed every gap they exposed in `nlrules.py`:
- silent wrong readings: "the card used is "K-1"" was read as entry mode; "what the customer could still spend" was read as the amount (the filler word "still" was dropped);
- "the current event also counting" (the keyword table's own wording) was not recognised as include-current;
- "is 0" (bare-number equality), "paid 3 bills", "city or district" (its "or" split the condition), "reset was done by "X"", "two things are both true:", "is one of these: card payment, bill payment", "the customer is "C-1"", "the account is "A-1"", "the date this customer first paid this payee";
- "earlier … before this event" now counts as excluding the current event (exact, no LLM call).
`compiler.py`: a ruleset is sealed when first read, so a late LLM answer never changes a rule's meaning mid-night (it only goes to the cache for later nights), and no event waits more than `NW_LLM_WAIT` (2.5 s) for the LLM.
New tests: `tests/test_parser_blind.py` (129), `tests/test_spec_corners.py` (57: operators, missing vs zero, window ends, include-current, missing keys, last-value features, Dhaka calendar, verdicts, capacity, freeze, duplicates, stale, validation codes, malformed bodies, rush), one sealing test in `test_compiler.py`. 265 pass; Night 0 40/40 in-process and over HTTP; 6-night load test: no problems; the 104-text rule pool compiles unchanged.
**Found:** nothing in the engine violates the PDFs. Remaining judgement calls are listed in §4.
**Left:** deploy (Root Directory `Nahiyan's version`), replay against the live URL, restart the service, video, form before 10 PM.

---

### #8: audit Shafin's second push + organisers' clarifications (10 Dec 2026)
**Asked:** audit the repo after Shafin's new push; apply the organisers' clarifications (strictest decision wins; reason_codes only from matched rules with the winning decision; duplicates may differ only in received_at).
**Done:** `engine.py`: reason_codes now come only from matched rules whose decision is the winning one. The other two clarifications already matched our behaviour. Tests updated plus one new test (266 pass); Night 0 40/40. Audited Shafin's push: his 514 tests pass, Night 0 40/40. Differential fuzz: 3 of 5,454 deliveries differ, all from the reason rule. Blind wordings: his parser reads 112/129. Details in §5c. Rebased this folder's local commits on top of his push (no overlapping files).
**Found:** the root version breaks the reason_codes clarification, and its parser is the copy from before entry #7. Its README tells Railway to deploy the root version, which contradicts the earlier plan (Root Directory `Nahiyan's version`).
**Left:** the team picks which version is deployed; push; deploy; replay against the live URL; restart; video; form before 10 PM.

### #9: deploy and live check (10 Dec 2026, ~9:20 PM)
**Asked:** deploy this version on Railway and get the demo link.
**Done:** pushed `2d2e844`; Railway Root Directory set to `Nahiyan's version`; live at https://nightwatchruet-production.up.railway.app. `/` and `/compile` confirm this version. Night 0 replay against it: 40/40. Load test from the dev PC over the internet showed two in-order events of one burst reaching the server > 1.5 s after the rest (TLS and congestion from the PC), so they were given up (STALE). Added a 1.5 s grace before giving up a missing seq (`engine.GAP_GRACE_S`); 266 tests pass, Night 0 40/40.
**Left:** push the grace commit before 10 PM, wait for ACTIVE, replay again, restart, submit the form.

### Template for the next entry
```
### #N: <short title> (<date, time>)
**Asked:** <the prompt in one or two lines>
**Done:** <changes, files, test results>
**Found:** <bugs, risks, spec questions>
**Left:** <what the next person should do>
```
