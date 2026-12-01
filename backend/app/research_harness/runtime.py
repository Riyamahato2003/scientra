"""Construct the bounded adaptive engine for an explicitly authorized execution."""

from __future__ import annotations

import re
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

from app.appserver_chat import CodexAppServerChatModel, DurableInferenceBudget
from app.cp5.evidence import Journal
from app.discovery.budget import SharedCallBudget, SharedSearchBudget
from app.discovery.fetch import DirectFetcher, FetchResponse, urllib_fetch_transport
from app.discovery.providers import OpenAlexClient
from app.research_harness.engine import ResearchEngine
from app.research_harness.orchestration import ROUND_TOOL, DeepAgentRoundPlanner
from app.research_harness.web import HermesProvider, Limits, WebResearch, public_url


@dataclass(frozen=True)
class LiveResearchOptions:
    hermes_root: Path
    provider: Literal["exa", "parallel"]
    inference_budget: DurableInferenceBudget
    max_model_attempts: int
    max_searches: int
    max_source_fetches: int
    max_provider_searches: int | None = None
    max_provider_extracts: int = 0
    max_openalex_searches: int = 0
    openalex_institution_country_code: str | None = "IN"
    research_rounds: int = 5
    followup_rounds: int = 2
    max_candidates: int = 12
    timeout_seconds: float = 120
    prior_source_denials: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        if not (
            1 <= self.max_model_attempts <= 40
            and 0 <= self.max_searches <= 20
            and 0 <= self.max_source_fetches <= 25
            and (
                self.max_provider_searches is None
                or 0 <= self.max_provider_searches <= self.max_searches
            )
            and 0 <= self.max_provider_extracts <= 12
            and 0 <= self.max_openalex_searches <= self.max_searches
            and (
                self.openalex_institution_country_code is None
                or re.fullmatch(r"[A-Z]{2}", self.openalex_institution_country_code) is not None
            )
            and 1 <= self.research_rounds <= 10
            and 1 <= self.followup_rounds <= 3
            and 1 <= self.max_candidates <= 12
            and 1 <= self.timeout_seconds <= 150
        ):
            raise ValueError("invalid live research limits")


@contextmanager
def live_research_engine(
    *,
    journal: Journal,
    options: LiveResearchOptions,
    progress: Callable[[str, dict], None] | None = None,
    cancelled: Callable[[], bool] | None = None,
) -> Iterator[ResearchEngine]:
    """Use a fixed Luna route and one selected web provider within job limits.

    The caller supplies the already authorized inference ledger. Each research
    job creates exactly one research engine. Reopening an interrupted research
    stage would reset web accounting and must be disallowed by the job owner.
    A completed engine artifact can be reused to retry persistence locally.
    """
    model = CodexAppServerChatModel(
        model_id="gpt-6-luna",
        max_inference_turns=options.max_model_attempts,
        timeout_seconds=options.timeout_seconds,
        allowed_tool_names=(ROUND_TOOL,),
    )
    model.usage_ledger.durable_budget = options.inference_budget
    direct_budget = SharedCallBudget(options.max_source_fetches)
    provider = HermesProvider(options.hermes_root, options.provider, authorized=True)
    try:

        def transport(url: str, *, timeout: float, max_bytes: int, pinned_ip: str) -> FetchResponse:
            if public_url(url) in web.denied:
                raise ValueError("restricted redirect target")
            return urllib_fetch_transport(
                url, timeout=timeout, max_bytes=max_bytes, pinned_ip=pinned_ip
            )

        direct = DirectFetcher(
            budget=direct_budget, max_bytes=8_000_000, max_redirects=3, transport=transport
        )
        provider_search_limit = (
            options.max_searches
            if options.max_provider_searches is None
            else options.max_provider_searches
        )
        search_budget = SharedSearchBudget(
            options.max_searches,
            openalex_limit=options.max_openalex_searches,
            provider_limit=provider_search_limit,
        )
        alex = (
            OpenAlexClient(
                budget=search_budget,
                max_retries=1,
                timeout=15,
            )
            if options.max_openalex_searches
            else None
        )
        web = WebResearch(
            provider,
            journal,
            Limits(
                search=options.max_searches,
                extract=options.max_provider_extracts,
                direct=options.max_source_fetches,
            ),
            direct=direct,
            direct_attempts=lambda: direct_budget.snapshot().reserved,
            openalex_search=alex.search_works if alex else None,
            openalex_limit=options.max_openalex_searches,
            search_attempt_budget=search_budget,
            openalex_institution_country_code=options.openalex_institution_country_code,
            provider_search_limit=provider_search_limit,
        )
        if options.prior_source_denials:
            seeded = [web.seed_denial(url) for url in options.prior_source_denials]
            journal.event("prior_source_denials_loaded", {"urls": seeded})
        engine = ResearchEngine(
            model=model,
            journal=journal,
            web=web,
            rounds=options.research_rounds,
            followup_rounds=options.followup_rounds,
            max_candidates=options.max_candidates,
            progress=progress,
            cancelled=cancelled,
        )
        engine.round_planner = DeepAgentRoundPlanner(model)
        engine.model_usage = model.usage_ledger.summary

        def remaining_attempts() -> int:
            usage = model.usage_ledger.summary()
            return min(
                options.max_model_attempts - usage["attempted_turns"],
                usage["run_wide_budget"]["remaining_attempts"],
            )

        engine.model_remaining = remaining_attempts
        yield engine
    finally:
        provider.close()
