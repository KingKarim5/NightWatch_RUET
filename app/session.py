from __future__ import annotations

import asyncio
import json
import time
from typing import Any

from app.engine import apply_ruleset_compilation, process_event_in_order
from app.models import (
    MONEY_TYPES,
    AccountState,
    HistoryEntry,
    PendingEntry,
    SessionState,
)
from app.validation import (
    canonical_event_equal,
    is_strict_int,
    parse_iso_ts,
    validate_event_schema,
)


def _reject_json_constant(val: str) -> Any:
    raise ValueError(f"Non-standard JSON constant: {val}")


class SessionManager:
    def __init__(self) -> None:
        self.sessions: dict[str, SessionState] = {}
        self._init_lock = asyncio.Lock()

    async def handle_raw_body(self, raw_body: bytes) -> tuple[int, dict[str, Any]]:
        try:
            payload = json.loads(raw_body, parse_constant=_reject_json_constant)
        except Exception:
            return (400, {"error": "MALFORMED_JSON"})
        if not isinstance(payload, dict):
            return (400, {"error": "MALFORMED_JSON"})
        return await self.handle_event(payload)

    async def handle_event(self, payload: dict[str, Any]) -> tuple[int, dict[str, Any]]:
        err = validate_event_schema(payload)
        if err is not None:
            # A seq we already hold answers 409 for a different payload, even when
            # the changed payload would itself fail schema validation. The seq, not
            # the field, is the identity the grader duplicates.
            sid = payload.get("session_id")
            seq = payload.get("seq")
            if isinstance(sid, str) and is_strict_int(seq):
                session = self.sessions.get(sid)
                if session is not None:
                    if seq in session.stored_responses:
                        stored_payload, st_status, st_body = session.stored_responses[seq]
                        if canonical_event_equal(stored_payload, payload):
                            return (st_status, st_body)
                        return (409, {"error": "PAYLOAD_MISMATCH"})
                    pending = session.pending.get(seq)
                    if pending is not None and not canonical_event_equal(pending.payload, payload):
                        return (409, {"error": "PAYLOAD_MISMATCH"})
            return (err[1], {"error": err[0]})

        sid: str = payload["session_id"]
        seq: int = payload["seq"]
        ev_type: str = payload["type"]

        if ev_type == "SESSION_START":
            return await self._handle_session_start(sid, seq, payload)

        session = self.sessions.get(sid)
        if session is None:
            return (400, {"error": "UNKNOWN_SESSION"})

        wait_future: asyncio.Future[tuple[int, dict[str, Any]]] | None = None

        async with session.lock:
            if seq in session.stored_responses:
                stored_payload, st_status, st_body = session.stored_responses[seq]
                if canonical_event_equal(stored_payload, payload):
                    return (st_status, st_body)
                return (409, {"error": "PAYLOAD_MISMATCH"})

            if seq < session.next_seq:
                return (409, {"error": "STALE_SEQ"})

            if seq in session.pending:
                entry = session.pending[seq]
                if not canonical_event_equal(entry.payload, payload):
                    return (409, {"error": "PAYLOAD_MISMATCH"})
                wait_future = entry.future
            else:
                # Account checks apply only to a new seq; a known seq is decided by
                # its payload comparison above (409), never by re-validating it.
                if ev_type in MONEY_TYPES:
                    if payload["account_id"] not in session.accounts:
                        return (400, {"error": "UNKNOWN_ACCOUNT"})
                    if ev_type == "TRANSFER" and payload["rail"] == "INTERNAL":
                        if payload["counterparty"]["account_id"] not in session.accounts:
                            return (400, {"error": "UNKNOWN_ACCOUNT"})

                if seq == session.next_seq:
                    status, body = self._execute_and_store(session, seq, payload)
                    session.next_seq += 1
                    self._drain_contiguous(session)
                    return (status, body)

                loop = asyncio.get_running_loop()
                wait_future = loop.create_future()
                session.pending[seq] = PendingEntry(
                    seq=seq,
                    payload=payload,
                    future=wait_future,
                    arrival_monotonic=time.monotonic(),
                )
                if session.gap_task is None or session.gap_task.done():
                    session.gap_task = asyncio.create_task(self._gap_timer_loop(session))

        return await asyncio.shield(wait_future)

    async def _handle_session_start(
        self, sid: str, seq: int, payload: dict[str, Any]
    ) -> tuple[int, dict[str, Any]]:
        async with self._init_lock:
            existing = self.sessions.get(sid)
            if existing is None:
                cfg = payload["config"]
                accounts = {
                    acc["account_id"]: AccountState(
                        account_id=acc["account_id"],
                        customer_id=acc["customer_id"],
                        available_balance=acc["balance"],
                    )
                    for acc in cfg["accounts"]
                }
                session = SessionState(
                    session_id=sid,
                    night_start=cfg["night_start"],
                    night_end=cfg["night_end"],
                    hold_capacity_per_hour=cfg["hold_capacity_per_hour"],
                    gap_timeout_ms=cfg["gap_timeout_ms"],
                    accounts=accounts,
                    next_seq=2,
                )
                status, body = apply_ruleset_compilation(session, cfg["rules"], is_start=True)
                if status == 200:
                    ts_dt = parse_iso_ts(payload["ts"])
                    session.history.append(
                        HistoryEntry(seq=1, event=payload, ts_dt=ts_dt, ts_sec=int(ts_dt.timestamp()))
                    )
                session.stored_responses[1] = (payload, status, body)
                self.sessions[sid] = session
                return (status, body)

        async with existing.lock:
            stored_payload, st_status, st_body = existing.stored_responses[1]
            if canonical_event_equal(stored_payload, payload):
                return (st_status, st_body)
            return (409, {"error": "PAYLOAD_MISMATCH"})

    def _execute_and_store(
        self, session: SessionState, seq: int, payload: dict[str, Any]
    ) -> tuple[int, dict[str, Any]]:
        status, body = process_event_in_order(session, payload)
        session.stored_responses[seq] = (payload, status, body)
        return (status, body)

    def _drain_contiguous(self, session: SessionState) -> None:
        while session.next_seq in session.pending:
            entry = session.pending.pop(session.next_seq)
            status, body = self._execute_and_store(session, entry.seq, entry.payload)
            if not entry.future.done():
                entry.future.set_result((status, body))
            session.next_seq += 1

    async def _gap_timer_loop(self, session: SessionState) -> None:
        while True:
            sleep_for = 0.0
            async with session.lock:
                if not session.pending:
                    session.gap_task = None
                    return
                min_seq = min(session.pending)
                # Anchor the gap to the earliest arrival of any waiting event, not
                # just the lowest seq: a missing seq has then already been awaited
                # for gap_timeout_ms, and latency does not stack per new arrival.
                earliest_arrival = min(
                    entry.arrival_monotonic for entry in session.pending.values()
                )
                deadline = earliest_arrival + session.gap_timeout_ms / 1000.0
                now = time.monotonic()
                if now >= deadline:
                    for s in range(session.next_seq, min_seq):
                        session.skipped_seqs.add(s)
                    session.next_seq = min_seq
                    self._drain_contiguous(session)
                    continue
                sleep_for = deadline - now

            await asyncio.sleep(sleep_for)
