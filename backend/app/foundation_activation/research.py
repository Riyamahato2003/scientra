"""Bounded synchronous discovery activation with evidence-grade provenance."""

from __future__ import annotations

import hashlib
import tempfile
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any, Literal, Protocol

from pydantic import BaseModel, ConfigDict, Field, model_validator

from app.discovery.fetch import DirectFetcher, FetchResult
from app.discovery.models import (
    AccessStatus,
    ExtractRequest,
    OpenAlexWorksRequest,
    ProviderResponse,
    SearchRequest,
    SourceObservation,
)
from app.discovery.providers import OpenAlexClient, ParallelClient, ProviderError
from app.discovery.urls import UnsafeURLError, canonicalize_url
from app.foundation_activation.budget import (
    ActivationBudget,
    ActivationBudgetExceeded,
    Reservation,
)
from app.foundation_activation.documents import DocumentExtractionError, extract_document


class ActivationStrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class ActivationClaim(ActivationStrictModel):
    claim_key: str = Field(min_length=1, max_length=512)
    subject_type: str = Field(min_length=1, max_length=80)
    subject_id: str | None = None
    predicate: str = Field(min_length=1, max_length=160)
    object_value: Any
    evidence_urls: tuple[str, ...] = ()
    evidence_role: Literal["supports", "contradicts", "context"] = "supports"
    temporal_start: str | None = None
    temporal_end: str | None = None


class ResearchActivationPlan(ActivationStrictModel):
    parallel_search: tuple[SearchRequest, ...] = Field(default=(), max_length=3)
    openalex: tuple[OpenAlexWorksRequest, ...] = Field(default=(), max_length=6)
    parallel_extract: tuple[ExtractRequest, ...] = Field(default=(), max_length=5)
    direct_urls: tuple[str, ...] = Field(default=(), max_length=15)
    claims: tuple[ActivationClaim, ...] = ()

    @model_validator(mode="after")
    def validate_limits(self) -> ResearchActivationPlan:
        if sum(len(request.urls) for request in self.parallel_extract) > 5:
            raise ValueError("activation permits at most five total Parallel Extract URLs")
        canonical_urls = [canonicalize_url(url) for url in self.direct_urls]
        if len(canonical_urls) != len(set(canonical_urls)):
            raise ValueError("direct retrieval plan contains duplicate canonical URLs")
        if any(request.mode != "fast" for request in self.parallel_search):
            raise ValueError("activation Parallel Search requests must use mode='fast'")
        return self


class ActivationCallFailure(ActivationStrictModel):
    provider: str
    operation_index: int
    error_code: str
    error_type: str


class ResearchActivationResult(ActivationStrictModel):
    observations: tuple[SourceObservation, ...]
    provider_responses: tuple[ProviderResponse, ...] = ()
    direct_results: tuple[FetchResult, ...] = ()
    failures: tuple[ActivationCallFailure, ...] = ()
    replay: bool = False
    provider_call_counts: dict[str, int] = Field(default_factory=dict)
    extract_url_units: int = 0


class _Parallel(Protocol):
    _max_retries: int

    def search(self, request: SearchRequest) -> ProviderResponse: ...

    def extract(self, request: ExtractRequest) -> ProviderResponse: ...


class _OpenAlex(Protocol):
    _max_retries: int

    def search_works(self, request: OpenAlexWorksRequest) -> ProviderResponse: ...


PARALLEL_SEARCH_MAX_USD = Decimal("0.005")
PARALLEL_EXTRACT_PER_URL_MAX_USD = Decimal("0.001")
OPENALEX_SEARCH_MAX_USD = Decimal("0.001")
OPENALEX_LIST_FILTER_MAX_USD = Decimal("0.0001")
DIRECT_HTTP_MAX_USD = Decimal("0")


def _reserve(budget: ActivationBudget, provider: str, *, units: int, rate: Decimal) -> Reservation:
    return budget.reserve(provider, units=units, worst_case_usd=rate * units)


def _settle_conservatively(budget: ActivationBudget, reservation: Reservation) -> None:
    # The base response contract does not yet expose billable usage headers.
    budget.settle_conservatively(reservation)


def _run_call(
    budget: ActivationBudget,
    provider: str,
    *,
    units: int,
    rate: Decimal,
    call: Any,
) -> Any:
    reservation = _reserve(budget, provider, units=units, rate=rate)
    try:
        response = call()
    except Exception:
        _settle_conservatively(budget, reservation)
        raise
    _settle_conservatively(budget, reservation)
    return response


def _method_direct_fetcher(fetcher: DirectFetcher, budget: ActivationBudget) -> DirectFetcher:
    """Clone the guarded fetcher and meter each actual HTTP attempt, including redirects."""
    base_transport = fetcher._transport

    def metered_transport(url: str, *, timeout: float, max_bytes: int, pinned_ip: str) -> Any:
        return _run_call(
            budget,
            "direct_http",
            units=1,
            rate=DIRECT_HTTP_MAX_USD,
            call=lambda: base_transport(
                url,
                timeout=timeout,
                max_bytes=max_bytes,
                pinned_ip=pinned_ip,
            ),
        )

    return DirectFetcher(
        budget=fetcher._budget,
        transport=metered_transport,
        timeout=fetcher._timeout,
        max_bytes=fetcher._max_bytes,
        max_redirects=fetcher._max_redirects,
        resolver=fetcher._resolver,
    )


def _source_observations(
    response: ProviderResponse,
    *,
    route: str,
    retrieved_at: datetime,
) -> list[SourceObservation]:
    observations: list[SourceObservation] = []
    for hit in response.hits:
        try:
            canonical = canonicalize_url(hit.url)
        except UnsafeURLError:
            continue
        excerpt = "\n".join(hit.excerpts).strip() or None
        observations.append(
            SourceObservation(
                source_url=hit.url,
                canonical_url=canonical,
                source_type=(
                    "scholarly_index" if response.provider == "openalex" else "web_search"
                ),
                retrieval_route=route,
                retrieved_at=retrieved_at,
                source_date=hit.published_at,
                date_precision="day" if hit.published_at else "unknown",
                locator=None,
                excerpt=excerpt[:8000] if excerpt else None,
                content_sha256=None,
                extraction_status="provider_excerpt" if excerpt else "metadata_only",
                access_status=AccessStatus.UNKNOWN,
                allowed_use="unknown",
                attribution=response.provider,
            )
        )
    return observations


def _direct_observations(result: FetchResult, retrieved_at: datetime) -> list[SourceObservation]:
    content_hash = hashlib.sha256(result.body).hexdigest() if result.body else None
    if result.reason == "restricted_or_challenge":
        access = AccessStatus.CHALLENGE if result.status_code == 200 else AccessStatus.RESTRICTED
    elif result.accepted_as_evidence:
        access = AccessStatus.PUBLIC
    else:
        access = AccessStatus.UNKNOWN
    common = {
        "source_url": result.requested_url,
        "canonical_url": result.final_url,
        "source_type": "original_source",
        "retrieval_route": "direct_http",
        "retrieved_at": retrieved_at,
        "date_precision": "unknown",
        "content_sha256": content_hash,
        "access_status": access,
        "allowed_use": "research_replay_only",
        "attribution": "direct_http",
    }
    if result.accepted_as_evidence and result.body:
        suffix = ".pdf" if result.body.startswith(b"%PDF-") else ".html"
        try:
            with tempfile.TemporaryDirectory(prefix="scientra-activation-") as directory:
                path = Path(directory) / f"source{suffix}"
                path.write_bytes(result.body)
                document = extract_document(path, source_url=result.final_url)
        except (OSError, DocumentExtractionError):
            document = None
        if document is not None and document.pages:
            observations = [
                SourceObservation(
                    **common,
                    locator=page.locator,
                    excerpt=page.text[:8_000] or None,
                    extraction_status=(
                        "direct_page_text" if page.text.strip() else "direct_page_empty"
                    ),
                )
                for page in document.pages
            ]
            if any(item.excerpt for item in observations):
                return observations
    return [
        SourceObservation(
            **common,
            locator=None,
            excerpt=None,
            extraction_status="retrieved_unparsed" if result.body else result.reason,
        )
    ]


def run_research_activation(
    plan: ResearchActivationPlan,
    *,
    openalex_client: OpenAlexClient | _OpenAlex,
    parallel_client: ParallelClient | _Parallel,
    direct_fetcher: DirectFetcher,
    budget: ActivationBudget,
    now: datetime | None = None,
) -> ResearchActivationResult:
    """Execute a prevalidated, capped discovery plan and preserve every observation.

    All requests are synchronous and injectable. Provider retries must be disabled
    for live activation (`max_retries=0`) so each reservation corresponds to one
    dispatch. Provider excerpts remain mediated candidates, never original proof.
    """
    if getattr(openalex_client, "_max_retries", 0) != 0:
        raise ValueError("live activation requires OpenAlex retries disabled")
    if getattr(parallel_client, "_max_retries", 0) != 0:
        raise ValueError("live activation requires Parallel retries disabled")
    timestamp = (now or datetime.now(UTC)).astimezone(UTC)
    budget_before = budget.snapshot()
    observations: list[SourceObservation] = []
    responses: list[ProviderResponse] = []
    direct_results: list[FetchResult] = []
    failures: list[ActivationCallFailure] = []

    operations: list[tuple[str, int, Any]] = []
    for i, request in enumerate(plan.parallel_search):
        operations.append(
            (
                "parallel_search",
                i,
                lambda request=request: _run_call(
                    budget,
                    "parallel_search",
                    units=1,
                    rate=PARALLEL_SEARCH_MAX_USD,
                    call=lambda: parallel_client.search(request),
                ),
            )
        )
    for i, request in enumerate(plan.openalex):
        operations.append(
            (
                "openalex",
                i,
                lambda request=request: _run_call(
                    budget,
                    "openalex",
                    units=1,
                    rate=OPENALEX_SEARCH_MAX_USD,
                    call=lambda: openalex_client.search_works(request),
                ),
            )
        )
    for i, request in enumerate(plan.parallel_extract):
        urls = len(request.urls)
        operations.append(
            (
                "parallel_extract",
                i,
                lambda request=request, urls=urls: _run_call(
                    budget,
                    "parallel_extract",
                    units=urls,
                    rate=PARALLEL_EXTRACT_PER_URL_MAX_USD,
                    call=lambda: parallel_client.extract(request),
                ),
            )
        )

    stopped_lanes: set[str] = set()
    for provider, index, operation in operations:
        lane = "parallel" if provider in {"parallel_search", "parallel_extract"} else provider
        if lane in stopped_lanes:
            failures.append(
                ActivationCallFailure(
                    provider=provider,
                    operation_index=index,
                    error_code="lane_stopped_after_nonretryable_error",
                    error_type="SkippedCall",
                )
            )
            continue
        try:
            response = operation()
        except Exception as exc:
            code = getattr(exc, "code", "activation_call_failed")
            failures.append(
                ActivationCallFailure(
                    provider=provider,
                    operation_index=index,
                    error_code=str(code),
                    error_type=type(exc).__name__,
                )
            )
            if isinstance(exc, ProviderError) and code in {
                "authentication_error",
                "configuration_error",
            }:
                stopped_lanes.add(lane)
            continue
        responses.append(response)
        route = "openalex_indexed" if provider == "openalex" else provider
        observations.extend(_source_observations(response, route=route, retrieved_at=timestamp))

    budgeted_fetcher = _method_direct_fetcher(direct_fetcher, budget)
    for index, url in enumerate(plan.direct_urls):
        try:
            result = budgeted_fetcher.fetch(url)
        except (ActivationBudgetExceeded, UnsafeURLError) as exc:
            failures.append(
                ActivationCallFailure(
                    provider="direct_http",
                    operation_index=index,
                    error_code=getattr(exc, "code", "direct_fetch_failed"),
                    error_type=type(exc).__name__,
                )
            )
            continue
        except Exception as exc:
            failures.append(
                ActivationCallFailure(
                    provider="direct_http",
                    operation_index=index,
                    error_code="direct_fetch_failed",
                    error_type=type(exc).__name__,
                )
            )
            continue
        direct_results.append(result)
        observations.extend(_direct_observations(result, timestamp))
    budget_after = budget.snapshot()
    counts = {
        provider: budget_after.provider_calls.get(provider, 0)
        - budget_before.provider_calls.get(provider, 0)
        for provider in ("parallel_search", "parallel_extract", "openalex", "direct_http")
    }
    extract_units = budget_after.provider_units.get(
        "parallel_extract", 0
    ) - budget_before.provider_units.get("parallel_extract", 0)

    return ResearchActivationResult(
        observations=tuple(observations),
        provider_responses=tuple(responses),
        direct_results=tuple(direct_results),
        failures=tuple(failures),
        replay=False,
        provider_call_counts=counts,
        extract_url_units=extract_units,
    )
