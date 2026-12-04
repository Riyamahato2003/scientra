"""Production-compatible live retrieval bootstrap for Scientra V2.

Reuses the exact initialization contracts of KeenableTinyFishProvider,
DirectFetcher, OpenAlexClient, WebResearch, ObservationStore, and
ScientraRetrievalGateway without duplicating retrieval logic.
"""

from __future__ import annotations

import os
from collections.abc import Callable
from pathlib import Path
from typing import Any

from app.discovery.budget import SharedCallBudget, SharedSearchBudget
from app.discovery.fetch import DirectFetcher, urllib_fetch_transport
from app.discovery.providers import OpenAlexClient
from app.research_harness.hermes_gateway import ObservationStore, ScientraRetrievalGateway
from app.research_harness.hermes_runner import _load_env, _LockedAppendJournal, _rehydrate_sources
from app.research_harness.opportunity_models import DecisionJournalStore
from app.research_harness.web import KeenableTinyFishProvider, Limits, WebResearch, public_url


def build_v2_retrieval_gateway(
    out_dir: Path,
    *,
    before_date: str | None = None,
    keenable_api_key: str | None = None,
    tinyfish_api_key: str | None = None,
    openalex_api_key: str | None = None,
    fetch_transport: Callable[..., Any] | None = None,
    provider: Any | None = None,
    openalex_client: OpenAlexClient | None = None,
) -> ScientraRetrievalGateway:
    """Initialize a production-compatible ScientraRetrievalGateway under out_dir."""
    out_dir.mkdir(parents=True, exist_ok=True)
    env_path = Path(__file__).resolve().parents[3] / ".env"
    scientra_env = _load_env(str(env_path)) if env_path.exists() else {}

    k_key = (
        keenable_api_key
        if keenable_api_key is not None
        else scientra_env.get("KEENABLE_API_KEY", "")
    )
    if tinyfish_api_key is not None:
        t_key = tinyfish_api_key
    elif os.environ.get("SCIENTRA_DISABLE_TINYFISH") == "1":
        t_key = ""
    else:
        t_key = scientra_env.get("TINYFISH_API_KEY", "")
    oa_key = (
        openalex_api_key if openalex_api_key is not None else scientra_env.get("OPENALEX_API_KEY")
    )

    journal_path = out_dir / "journal"
    (journal_path / "sources").mkdir(parents=True, exist_ok=True)
    rehydrated = (
        _rehydrate_sources(journal_path) if (journal_path / "events.jsonl").exists() else {}
    )
    journal: Any = _LockedAppendJournal(journal_path)

    observations = ObservationStore(out_dir / "observations.json")
    decision_journal = DecisionJournalStore(out_dir / "decision_journal.json")
    excluded_log_path = out_dir / "excluded_sources.jsonl"

    direct_budget = SharedCallBudget(800, state_path=out_dir / "direct_fetch_budget.json")
    search_budget = SharedSearchBudget(
        600,
        openalex_limit=250,
        provider_limit=350,
        state_path=out_dir / "shared_search_budget.json",
    )
    tinyfish_search_budget = SharedCallBudget(
        25, state_path=out_dir / "tinyfish_search_budget.json"
    )
    managed_fetch_budget = SharedCallBudget(80, state_path=out_dir / "managed_fetch_budget.json")

    if provider is None:
        provider = KeenableTinyFishProvider(
            k_key,
            t_key,
            journal=journal,
            search_budget=search_budget,
            tinyfish_search_budget=tinyfish_search_budget,
            fetch_budget=managed_fetch_budget,
        )

    base_transport = fetch_transport or urllib_fetch_transport

    def _guarded_transport(url: str, *, timeout: float, max_bytes: int, pinned_ip: str):
        if public_url(url) in web.denied:
            raise ValueError("restricted redirect target")
        return base_transport(url, timeout=timeout, max_bytes=max_bytes, pinned_ip=pinned_ip)

    direct = DirectFetcher(
        budget=direct_budget,
        max_bytes=8_000_000,
        max_redirects=3,
        transport=_guarded_transport,
    )
    alex = openalex_client or OpenAlexClient(
        budget=search_budget,
        api_key=oa_key,
        max_retries=1,
        timeout=15,
    )
    web = WebResearch(
        provider,
        journal,
        Limits(search=600, extract=80, direct=800),
        direct=direct,
        direct_attempts=lambda: direct_budget.snapshot().reserved,
        openalex_search=alex.search_works,
        openalex_limit=250,
        search_attempt_budget=search_budget,
        openalex_institution_country_code="IN",
        provider_search_limit=350,
        historical_availability_manifest_path=out_dir / "historical_availability_manifest.json",
    )
    web.sources.update(rehydrated)

    return ScientraRetrievalGateway(
        web=web,
        journal=journal,
        observations=observations,
        parallel_client=None,
        before_date=before_date,
        openalex_client=alex,
        decision_journal=decision_journal,
        excluded_log_path=excluded_log_path,
        current_opportunity_id="",
        progress_path=out_dir / "progress.json",
        archive_budget_path=out_dir / "archive_lookup_budget.json",
        parallel_circuit_path=out_dir / "provider_circuit_state.json",
    )
