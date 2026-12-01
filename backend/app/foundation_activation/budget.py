"""Atomic request and worst-case USD reservations for one activation run."""

from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal
from threading import Lock
from uuid import uuid4


class ActivationBudgetExceeded(RuntimeError):
    """Raised before dispatch when a call cannot fit the shared run budget."""


@dataclass(frozen=True)
class ProviderLimit:
    calls: int
    units: int


@dataclass(frozen=True)
class Reservation:
    reservation_id: str
    provider: str
    units: int
    reserved_usd: Decimal


@dataclass(frozen=True)
class BudgetSnapshot:
    ceiling_usd: Decimal
    actual_usd: Decimal
    outstanding_usd: Decimal
    provider_calls: dict[str, int]
    provider_units: dict[str, int]
    provider_actual_usd: dict[str, Decimal]


class ActivationBudget:
    """One lock protects all request counts and money held across providers.

    A reservation is made before dispatch at the provider's worst-case bounded
    call price. Once the response exposes actual usage, settle the reservation
    to that amount. A dispatched call without trustworthy usage stays charged
    at its reservation amount.
    """

    def __init__(
        self,
        *,
        ceiling_usd: Decimal = Decimal("0.25"),
        limits: dict[str, ProviderLimit] | None = None,
    ) -> None:
        if ceiling_usd <= 0:
            raise ValueError("ceiling_usd must be positive")
        self._ceiling = ceiling_usd
        self._limits = limits or {
            "parallel_search": ProviderLimit(calls=3, units=3),
            "parallel_extract": ProviderLimit(calls=5, units=5),
            "openalex": ProviderLimit(calls=6, units=6),
            "azure_llm": ProviderLimit(calls=12, units=12),
            "direct_http": ProviderLimit(calls=15, units=15),
        }
        self._calls = {provider: 0 for provider in self._limits}
        self._units = {provider: 0 for provider in self._limits}
        self._outstanding: dict[str, Reservation] = {}
        self._actual = Decimal("0")
        self._provider_actual = {provider: Decimal("0") for provider in self._limits}
        self._history: dict[str, dict[str, object]] = {}
        self._lock = Lock()

    def reserve(self, provider: str, *, units: int, worst_case_usd: Decimal) -> Reservation:
        if provider not in self._limits:
            raise ValueError(f"provider is not allowlisted: {provider}")
        if units < 1 or worst_case_usd < 0:
            raise ValueError("units must be positive and cost cannot be negative")
        with self._lock:
            limit = self._limits[provider]
            if self._calls[provider] + 1 > limit.calls:
                raise ActivationBudgetExceeded(f"{provider} request limit exhausted")
            if self._units[provider] + units > limit.units:
                raise ActivationBudgetExceeded(f"{provider} unit limit exhausted")
            held = sum((item.reserved_usd for item in self._outstanding.values()), Decimal("0"))
            if self._actual + held + worst_case_usd > self._ceiling:
                raise ActivationBudgetExceeded("shared USD ceiling would be exceeded")
            reservation = Reservation(
                reservation_id=str(uuid4()),
                provider=provider,
                units=units,
                reserved_usd=worst_case_usd,
            )
            self._calls[provider] += 1
            self._units[provider] += units
            self._outstanding[reservation.reservation_id] = reservation
            self._history[reservation.reservation_id] = {
                "reservation_id": reservation.reservation_id,
                "provider": provider,
                "units": units,
                "reserved_usd": reservation.reserved_usd,
                "actual_usd": None,
                "settlement": "pending",
            }
            return reservation

    def settle(self, reservation: Reservation, *, actual_usd: Decimal) -> None:
        if actual_usd < 0:
            raise ValueError("actual_usd cannot be negative")
        with self._lock:
            current = self._outstanding.get(reservation.reservation_id)
            if current != reservation:
                raise ValueError("reservation is unknown or already settled")
            if actual_usd > reservation.reserved_usd:
                raise ActivationBudgetExceeded("actual charge exceeded the reserved worst case")
            del self._outstanding[reservation.reservation_id]
            self._actual += actual_usd
            self._provider_actual[reservation.provider] += actual_usd
            event = self._history[reservation.reservation_id]
            event["actual_usd"] = actual_usd
            event["settlement"] = "settled"

    def settle_conservatively(self, reservation: Reservation) -> None:
        """Keep the full reserve for an attempted call without usage evidence."""
        self.settle(reservation, actual_usd=reservation.reserved_usd)
        with self._lock:
            self._history[reservation.reservation_id]["settlement"] = "conservative_charge"

    def record_prior_usage(
        self,
        provider: str,
        *,
        calls: int,
        units: int,
        amount_usd: Decimal,
        source: str,
    ) -> None:
        """Carry already-dispatched attempts into a resumed process budget."""
        if provider not in self._limits or calls < 0 or units < calls or amount_usd < 0:
            raise ValueError("prior usage is malformed")
        with self._lock:
            limit = self._limits[provider]
            if self._calls[provider] + calls > limit.calls:
                raise ActivationBudgetExceeded(f"{provider} prior usage exceeds request limit")
            if self._units[provider] + units > limit.units:
                raise ActivationBudgetExceeded(f"{provider} prior usage exceeds unit limit")
            if self._actual + amount_usd > self._ceiling:
                raise ActivationBudgetExceeded("prior usage exceeds shared USD ceiling")
            self._calls[provider] += calls
            self._units[provider] += units
            self._actual += amount_usd
            self._provider_actual[provider] += amount_usd
            key = f"prior:{provider}:{len(self._history) + 1}"
            self._history[key] = {
                "reservation_id": key,
                "provider": provider,
                "units": units,
                "reserved_usd": amount_usd,
                "actual_usd": amount_usd,
                "settlement": "prior_accounted",
                "source": source,
            }

    def history(self) -> tuple[dict[str, object], ...]:
        with self._lock:
            return tuple(dict(item) for item in self._history.values())

    def snapshot(self) -> BudgetSnapshot:
        with self._lock:
            held = sum((item.reserved_usd for item in self._outstanding.values()), Decimal("0"))
            return BudgetSnapshot(
                ceiling_usd=self._ceiling,
                actual_usd=self._actual,
                outstanding_usd=held,
                provider_calls=dict(self._calls),
                provider_units=dict(self._units),
                provider_actual_usd=dict(self._provider_actual),
            )
