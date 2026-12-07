"""Capture resolved metadata into a bounded local buffer and flush off the query path."""

import json
from collections import Counter, deque
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from threading import Lock
from uuid import uuid4

from sqlalchemy import event
from sqlalchemy.engine import Engine

from .resolver import Resolution, SnapshotResolver

MAX_BATCH_OBSERVATIONS = 256


@dataclass(frozen=True, slots=True)
class _Observed:
    observed_at: datetime
    resolution: Resolution


class TelemetryAdapter:
    def __init__(
        self, engine: Engine, resolver: SnapshotResolver, version: str, *, capacity: int = 1024,
    ):
        if engine.dialect.name != "postgresql":
            raise ValueError("The telemetry adapter requires a PostgreSQL target engine")
        if not version.strip() or len(version) > 255 or capacity < 1:
            raise ValueError("Expected a service version and positive queue capacity")
        self._engine = engine
        self._resolver = resolver
        self._version = version
        self._capacity = capacity
        self._queue: deque[_Observed] = deque()
        self._dropped = 0
        self._buffer_lock = Lock()
        self._flush_lock = Lock()
        self._pending: bytes | None = None
        event.listen(engine, "after_cursor_execute", self._capture)

    def close(self) -> None:
        """Stop capture. The caller can still flush accepted observations."""
        if event.contains(self._engine, "after_cursor_execute", self._capture):
            event.remove(self._engine, "after_cursor_execute", self._capture)

    def _capture(self, _conn, _cursor, statement, _parameters, context, _executemany) -> None:
        if context.execution_options.get("migrationguard_telemetry_skip"):
            return
        with self._buffer_lock:
            if len(self._queue) >= self._capacity:
                self._dropped += 1
                return
        # A connection may opt out of unqualified resolution even on a configured engine.
        use_search_path = not context.execution_options.get("migrationguard_unproven_search_path")
        try:
            resolution = self._resolver.resolve(statement, use_search_path=use_search_path)
        except Exception:
            # Instrumentation must never fail the application's successful query.
            resolution = Resolution(gap="resolution_error")
        observed = _Observed(datetime.now(UTC), resolution)
        with self._buffer_lock:
            if len(self._queue) >= self._capacity:
                self._dropped += 1
            else:
                self._queue.append(observed)

    def _new_batch(self, *, heartbeat: bool) -> bytes | None:
        with self._buffer_lock:
            if not self._queue and not self._dropped and not heartbeat:
                return None
            # Bound the drain even if every queued query has zero dependencies.
            events: list[_Observed] = []
            size = 0
            while self._queue and len(events) < MAX_BATCH_OBSERVATIONS:
                next_size = len(self._queue[0].resolution.dependencies)
                if size + next_size > MAX_BATCH_OBSERVATIONS:
                    break
                size += next_size
                events.append(self._queue.popleft())
            dropped, self._dropped = self._dropped, 0

        observations = []
        gaps: Counter[str] = Counter()
        for observed in events:
            resolution = observed.resolution
            if resolution.gap:
                gaps[resolution.gap] += 1
                continue
            observed_at = observed.observed_at.isoformat().replace("+00:00", "Z")
            observations.extend({
                "schema": item.schema, "table": item.table, "column": item.column,
                "kind": item.kind, "operation": resolution.operation,
                "observed_at": observed_at, "count": 1,
            } for item in resolution.dependencies)

        return json.dumps({
            "batch_id": str(uuid4()),
            "sent_at": datetime.now(UTC).isoformat().replace("+00:00", "Z"),
            "version": self._version,
            "snapshot_sha256": self._resolver.snapshot_sha256,
            "observations": observations,
            "coverage": {
                "seen": len(events), "unresolved": sum(gaps.values()), "dropped": dropped,
                "gaps": gaps,
            },
        }, sort_keys=True, separators=(",", ":")).encode("utf-8")

    def flush(self, send: Callable[[bytes], bool], *, heartbeat: bool = False) -> bool:
        """Send one batch. False or an exception retains its exact bytes for the next retry."""
        with self._flush_lock:
            if self._pending is None:
                self._pending = self._new_batch(heartbeat=heartbeat)
            if self._pending is None or not send(self._pending):
                return False
            self._pending = None
            return True
