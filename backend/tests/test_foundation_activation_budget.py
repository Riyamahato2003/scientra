from concurrent.futures import ThreadPoolExecutor
from decimal import Decimal

import pytest

from app.foundation_activation.budget import (
    ActivationBudget,
    ActivationBudgetExceeded,
)


def test_shared_budget_reserves_worst_case_then_settles_actual() -> None:
    budget = ActivationBudget(ceiling_usd=Decimal("0.25"))
    reservation = budget.reserve("azure_llm", units=1, worst_case_usd=Decimal("0.03"))

    assert budget.snapshot().outstanding_usd == Decimal("0.03")
    budget.settle(reservation, actual_usd=Decimal("0.005"))
    snapshot = budget.snapshot()
    assert snapshot.actual_usd == Decimal("0.005")
    assert snapshot.outstanding_usd == Decimal("0")
    assert snapshot.provider_calls["azure_llm"] == 1


def test_attempt_without_usage_keeps_full_reservation_charged() -> None:
    budget = ActivationBudget(ceiling_usd=Decimal("0.25"))
    reservation = budget.reserve("parallel_search", units=1, worst_case_usd=Decimal("0.005"))

    budget.settle_conservatively(reservation)

    assert budget.snapshot().actual_usd == Decimal("0.005")


def test_atomic_shared_usd_ceiling_rejects_concurrent_reservations() -> None:
    budget = ActivationBudget(ceiling_usd=Decimal("0.25"))

    def reserve() -> bool:
        try:
            budget.reserve("openalex", units=1, worst_case_usd=Decimal("0.10"))
            return True
        except ActivationBudgetExceeded:
            return False

    with ThreadPoolExecutor(max_workers=8) as pool:
        outcomes = list(pool.map(lambda _: reserve(), range(8)))

    assert sum(outcomes) == 2
    snapshot = budget.snapshot()
    assert snapshot.outstanding_usd == Decimal("0.20")
    assert snapshot.provider_calls["openalex"] == 2


def test_provider_units_and_attempts_are_capped() -> None:
    budget = ActivationBudget(ceiling_usd=Decimal("0.25"))
    budget.reserve("parallel_extract", units=3, worst_case_usd=Decimal("0.003"))
    budget.reserve("parallel_extract", units=2, worst_case_usd=Decimal("0.002"))

    with pytest.raises(ActivationBudgetExceeded, match="unit"):
        budget.reserve("parallel_extract", units=1, worst_case_usd=Decimal("0.001"))

    with pytest.raises(ActivationBudgetExceeded, match="request limit"):
        budget.reserve("parallel_search", units=1, worst_case_usd=Decimal("0.001"))
        budget.reserve("parallel_search", units=1, worst_case_usd=Decimal("0.001"))
        budget.reserve("parallel_search", units=1, worst_case_usd=Decimal("0.001"))
        budget.reserve("parallel_search", units=1, worst_case_usd=Decimal("0.001"))


def test_cannot_settle_above_reserved_worst_case() -> None:
    budget = ActivationBudget(ceiling_usd=Decimal("0.25"))
    reservation = budget.reserve("openalex", units=1, worst_case_usd=Decimal("0.0001"))

    with pytest.raises(ActivationBudgetExceeded, match="exceeded"):
        budget.settle(reservation, actual_usd=Decimal("0.0002"))


def test_resumed_session_carries_prior_attempts_into_the_same_caps() -> None:
    budget = ActivationBudget(ceiling_usd=Decimal("0.25"))
    budget.record_prior_usage(
        "direct_http",
        calls=4,
        units=4,
        amount_usd=Decimal("0"),
        source="prior source manifest",
    )
    assert budget.snapshot().provider_calls["direct_http"] == 4
    for _ in range(11):
        reservation = budget.reserve("direct_http", units=1, worst_case_usd=Decimal("0"))
        budget.settle_conservatively(reservation)
    with pytest.raises(ActivationBudgetExceeded, match="request limit"):
        budget.reserve("direct_http", units=1, worst_case_usd=Decimal("0"))
