"""Thread-safe shared call budget; failed attempts remain charged."""

from __future__ import annotations

from dataclasses import dataclass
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
    def __init__(self, limit: int) -> None:
        if limit < 0:
            raise ValueError("budget limit cannot be negative")
        self._limit = limit
        self._reserved = 0
        self._lock = Lock()

    def reserve(self, calls: int = 1) -> None:
        if calls < 1:
            raise ValueError("reservation must be positive")
        with self._lock:
            if self._reserved + calls > self._limit:
                raise BudgetExceeded("shared provider call budget exhausted")
            self._reserved += calls

    def snapshot(self) -> BudgetSnapshot:
        with self._lock:
            return BudgetSnapshot(self._limit, self._reserved, self._limit - self._reserved)


class SharedSearchBudget:
    """Atomically meter provider searches and OpenAlex HTTP attempts under shared caps."""

    def __init__(
        self, search_limit: int, *, openalex_limit: int, provider_limit: int | None = None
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

    def reserve(self, calls: int = 1) -> None:
        """Reserve OpenAlex HTTP attempts; OpenAlexClient calls this per retry."""
        if calls < 1:
            raise ValueError("reservation must be positive")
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
        with self._lock:
            if (
                self._provider_reserved + self._openalex_reserved + calls > self._search_limit
                or self._provider_reserved + calls > self._provider_limit
            ):
                raise BudgetExceeded("shared provider search budget exhausted")
            self._provider_reserved += calls

    def snapshot(self) -> BudgetSnapshot:
        with self._lock:
            reserved = self._provider_reserved + self._openalex_reserved
            return BudgetSnapshot(self._search_limit, reserved, self._search_limit - reserved)

    def openalex_attempts(self) -> int:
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
