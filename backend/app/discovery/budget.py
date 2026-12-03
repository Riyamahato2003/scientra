"""Thread-safe shared call budget; failed attempts remain charged."""

from __future__ import annotations

import fcntl
import json
import os
from dataclasses import dataclass
from pathlib import Path
from threading import Lock
from typing import Any, Protocol


class BudgetExceeded(RuntimeError):
    pass


@dataclass(frozen=True)
class BudgetSnapshot:
    limit: int
    reserved: int
    remaining: int


class CallBudget(Protocol):
    def reserve(self, calls: int = 1) -> None: ...


class SharedCallBudget:
    def __init__(self, limit: int, *, state_path: Path | None = None) -> None:
        if limit < 0:
            raise ValueError("budget limit cannot be negative")
        self._limit = limit
        self._reserved = 0
        self._lock = Lock()
        self._state_path = state_path

    def reserve(self, calls: int = 1) -> None:
        if calls < 1:
            raise ValueError("reservation must be positive")
        if self._state_path is not None:
            self._reserve_file(calls)
            return
        with self._lock:
            if self._reserved + calls > self._limit:
                raise BudgetExceeded("shared provider call budget exhausted")
            self._reserved += calls

    def _reserve_file(self, calls: int) -> None:
        path = self._state_path
        assert path is not None
        path.parent.mkdir(parents=True, exist_ok=True)
        with open(path.with_suffix(path.suffix + ".lock"), "a+", encoding="utf-8") as lock:
            fcntl.flock(lock.fileno(), fcntl.LOCK_EX)
            try:
                try:
                    state = json.loads(path.read_text(encoding="utf-8"))
                except (OSError, json.JSONDecodeError):
                    state = {"limit": self._limit, "reserved": 0}
                if state.get("limit") != self._limit:
                    raise ValueError("shared call budget limit changed during a run")
                reserved = int(state.get("reserved", 0))
                if reserved + calls > self._limit:
                    raise BudgetExceeded("shared provider call budget exhausted")
                state["reserved"] = reserved + calls
                tmp = path.with_suffix(f".{os.getpid()}.tmp")
                tmp.write_text(json.dumps(state), encoding="utf-8")
                os.replace(tmp, path)
                with self._lock:
                    self._reserved = state["reserved"]
            finally:
                fcntl.flock(lock.fileno(), fcntl.LOCK_UN)

    def snapshot(self) -> BudgetSnapshot:
        if self._state_path is not None:
            path = self._state_path
            try:
                state = json.loads(path.read_text(encoding="utf-8"))
                reserved = int(state.get("reserved", 0))
            except (OSError, json.JSONDecodeError, TypeError, ValueError):
                reserved = 0
            return BudgetSnapshot(self._limit, reserved, self._limit - reserved)
        with self._lock:
            return BudgetSnapshot(self._limit, self._reserved, self._limit - self._reserved)


class SharedSearchBudget:
    """Atomically meter provider searches and OpenAlex HTTP attempts under shared caps."""

    def __init__(
        self, search_limit: int, *, openalex_limit: int, provider_limit: int | None = None,
        state_path: Path | None = None,
    ) -> None:
        provider_ceiling = search_limit if provider_limit is None else provider_limit
        if not (0 <= openalex_limit <= search_limit and 0 <= provider_ceiling <= search_limit):
            raise ValueError("search limits must fit the shared search ceiling")
        self._search_limit = search_limit
        self._openalex_limit = openalex_limit
        self._provider_limit = provider_ceiling
        self._provider_reserved = 0
        self._openalex_reserved = 0
        self._lock = Lock()
        self._state_path = state_path

    def _reserve_shared(self, *, provider: bool, calls: int) -> None:
        path = self._state_path
        if path is None:
            return
        path.parent.mkdir(parents=True, exist_ok=True)
        expected = {
            "search_limit": self._search_limit,
            "openalex_limit": self._openalex_limit,
            "provider_limit": self._provider_limit,
        }
        with open(path.with_suffix(path.suffix + ".lock"), "a+", encoding="utf-8") as lock:
            fcntl.flock(lock.fileno(), fcntl.LOCK_EX)
            try:
                try:
                    state = json.loads(path.read_text(encoding="utf-8"))
                except (OSError, json.JSONDecodeError):
                    state = {**expected, "provider_reserved": 0, "openalex_reserved": 0}
                if any(state.get(k) != v for k, v in expected.items()):
                    raise ValueError("shared search budget limits changed during a run")
                provider_count = int(state.get("provider_reserved", 0))
                openalex_count = int(state.get("openalex_reserved", 0))
                provider_after = provider_count + (calls if provider else 0)
                openalex_after = openalex_count + (0 if provider else calls)
                if provider_after + openalex_after > self._search_limit:
                    raise BudgetExceeded("shared search budget exhausted")
                if provider and provider_after > self._provider_limit:
                    raise BudgetExceeded("shared provider search budget exhausted")
                if not provider and openalex_after > self._openalex_limit:
                    raise BudgetExceeded("shared OpenAlex search budget exhausted")
                state.update(provider_reserved=provider_after, openalex_reserved=openalex_after)
                tmp = path.with_suffix(f".{os.getpid()}.tmp")
                tmp.write_text(json.dumps(state), encoding="utf-8")
                os.replace(tmp, path)
                with self._lock:
                    self._provider_reserved = provider_after
                    self._openalex_reserved = openalex_after
            finally:
                fcntl.flock(lock.fileno(), fcntl.LOCK_UN)

    def _shared_snapshot(self) -> tuple[int, int] | None:
        if self._state_path is None:
            return None
        try:
            state = json.loads(self._state_path.read_text(encoding="utf-8"))
            return int(state.get("provider_reserved", 0)), int(state.get("openalex_reserved", 0))
        except (OSError, json.JSONDecodeError, TypeError, ValueError):
            return 0, 0

    def reserve(self, calls: int = 1) -> None:
        """Reserve OpenAlex HTTP attempts; OpenAlexClient calls this per retry."""
        if calls < 1:
            raise ValueError("reservation must be positive")
        if self._state_path is not None:
            self._reserve_shared(provider=False, calls=calls)
            return
        with self._lock:
            if (
                self._provider_reserved + self._openalex_reserved + calls > self._search_limit
                or self._openalex_reserved + calls > self._openalex_limit
            ):
                raise BudgetExceeded("shared OpenAlex search budget exhausted")
            self._openalex_reserved += calls

    def reserve_provider(self, calls: int = 1) -> None:
        """Reserve provider search requests against both provider and shared limits."""
        if calls < 1:
            raise ValueError("reservation must be positive")
        if self._state_path is not None:
            self._reserve_shared(provider=True, calls=calls)
            return
        with self._lock:
            if (
                self._provider_reserved + self._openalex_reserved + calls > self._search_limit
                or self._provider_reserved + calls > self._provider_limit
            ):
                raise BudgetExceeded("shared provider search budget exhausted")
            self._provider_reserved += calls

    def snapshot(self) -> BudgetSnapshot:
        shared = self._shared_snapshot()
        if shared is not None:
            reserved = sum(shared)
            return BudgetSnapshot(self._search_limit, reserved, self._search_limit - reserved)
        with self._lock:
            reserved = self._provider_reserved + self._openalex_reserved
            return BudgetSnapshot(self._search_limit, reserved, self._search_limit - reserved)

    def openalex_attempts(self) -> int:
        shared = self._shared_snapshot()
        if shared is not None:
            return shared[1]
        with self._lock:
            return self._openalex_reserved


class PersistentCallBudget:
    """Atomically reserve calls in the PostgreSQL budget ledger before dispatch."""

    def __init__(self, conn: Any, *, ledger_key: str, provider: str, limit: int) -> None:
        if not ledger_key.strip() or not provider.strip() or limit < 0:
            raise ValueError("ledger key, provider and non-negative limit are required")
        self._conn = conn
        self._ledger_key = ledger_key
        self._provider = provider
        self._limit = limit

    def reserve(self, calls: int = 1) -> None:
        if calls < 1:
            raise ValueError("reservation must be positive")
        try:
            with self._conn.cursor() as cursor:
                cursor.execute(
                    """INSERT INTO budget_ledger(
                           ledger_key,provider,call_limit,reserved_calls,updated_at)
                       VALUES (%s,%s,%s,%s,now())
                       ON CONFLICT (ledger_key) DO UPDATE SET
                           reserved_calls=budget_ledger.reserved_calls + EXCLUDED.reserved_calls,
                           updated_at=now()
                       WHERE budget_ledger.provider=EXCLUDED.provider
                         AND budget_ledger.call_limit=EXCLUDED.call_limit
                         AND budget_ledger.reserved_calls + EXCLUDED.reserved_calls
                             <= budget_ledger.call_limit
                       RETURNING reserved_calls""",
                    (self._ledger_key, self._provider, self._limit, calls),
                )
                row = cursor.fetchone()
            if row is None:
                self._conn.rollback()
                raise BudgetExceeded("persistent provider call budget exhausted")
            self._conn.commit()
        except BudgetExceeded:
            raise
        except Exception:
            self._conn.rollback()
            raise
