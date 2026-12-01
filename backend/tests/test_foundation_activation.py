"""Offline fixture tests for the bounded activation and DB-backed source verifier."""

from __future__ import annotations

from datetime import UTC, date, datetime
from decimal import Decimal
from uuid import uuid4

import pytest

from app.discovery.budget import SharedCallBudget
from app.discovery.fetch import DirectFetcher, FetchResponse
from app.discovery.models import (
    AccessStatus,
    ExtractRequest,
    OpenAlexWorksRequest,
    ProviderResponse,
    SearchHit,
    SearchRequest,
    SourceObservation,
)
from app.discovery.providers import ProviderError
from app.foundation_activation.budget import ActivationBudget
from app.foundation_activation.persistence import persist_activation, verify_persisted_claims
from app.foundation_activation.research import (
    ActivationClaim,
    ResearchActivationPlan,
    run_research_activation,
)


def _resolver(host: str, port: int, *, type: int) -> list[tuple]:
    assert host and port == 443 and type
    return [(None, None, None, None, ("93.184.216.34", 443))]


class FixtureParallel:
    _max_retries = 0

    def __init__(self) -> None:
        self.searches: list[SearchRequest] = []
        self.extracts: list[ExtractRequest] = []

    def search(self, request: SearchRequest) -> ProviderResponse:
        self.searches.append(request)
        return ProviderResponse(
            provider="parallel",
            request_fingerprint="fixture-search",
            status_code=200,
            hits=(
                SearchHit(
                    url="https://iit.example.edu/faculty/pawan",
                    title="Faculty profile",
                    excerpts=("Pawan Kumar Singh is listed as a faculty member.",),
                ),
            ),
        )

    def extract(self, request: ExtractRequest) -> ProviderResponse:
        self.extracts.append(request)
        return ProviderResponse(
            provider="parallel",
            request_fingerprint="fixture-extract",
            status_code=200,
            hits=(
                SearchHit(
                    url=request.urls[0],
                    title="Experimental methods",
                    excerpts=("The ZnS films were grown by RF sputtering at 80 W.",),
                ),
            ),
        )


class FixtureOpenAlex:
    _max_retries = 0

    def __init__(self) -> None:
        self.calls: list[OpenAlexWorksRequest] = []

    def search_works(self, request: OpenAlexWorksRequest) -> ProviderResponse:
        self.calls.append(request)
        return ProviderResponse(
            provider="openalex",
            request_fingerprint="fixture-openalex",
            status_code=200,
            hits=(
                SearchHit(
                    url="https://doi.org/10.5555/zn-sputter",
                    title="RF sputtered ZnS films",
                    excerpts=("Films were grown by RF sputtering.",),
                    published_at=date(2026, 3, 1),
                ),
            ),
        )


class MemoryConnection:
    """Small SQL-shaped fake retaining rows by DB natural keys for replay checks."""

    def __init__(self) -> None:
        self.sources: dict[str, tuple] = {}
        self.snapshots: dict[tuple, tuple] = {}
        self.evidence: dict[str, tuple] = {}
        self.claims: dict[str, tuple] = {}
        self.claim_evidence: set[tuple] = set()
        self.verifications: dict[tuple, tuple] = {}
        self.claim_states: dict[str, str] = {}
        self.commits = 0
        self.rollbacks = 0

    def cursor(self) -> MemoryCursor:
        return MemoryCursor(self)

    def commit(self) -> None:
        self.commits += 1

    def rollback(self) -> None:
        self.rollbacks += 1


class MemoryCursor:
    def __init__(self, conn: MemoryConnection) -> None:
        self.conn = conn
        self.result: tuple | None = None
        self.rows: list[tuple] = []

    def __enter__(self) -> MemoryCursor:
        return self

    def __exit__(self, *_args: object) -> None:
        return None

    def execute(self, query: str, params: tuple | None = None) -> None:
        statement = " ".join(query.split())
        args = params or ()
        self.result = None
        self.rows = []
        if statement.startswith("INSERT INTO source_registry"):
            key = args[0]
            if key not in self.conn.sources:
                row = (uuid4(), *args)
                self.conn.sources[key] = row
                self.result = (row[0],)
        elif statement.startswith("SELECT id FROM source_registry"):
            row = self.conn.sources.get(args[0])
            self.result = (row[0],) if row else None
        elif statement.startswith("SELECT id FROM source_snapshot"):
            key = (args[0], args[1], args[2], args[3])
            row = self.conn.snapshots.get(key)
            self.result = (row[0],) if row else None
        elif statement.startswith("INSERT INTO source_snapshot"):
            key = (args[0], args[1], args[8], args[9])
            if key not in self.conn.snapshots:
                row = (uuid4(), *args)
                self.conn.snapshots[key] = row
                self.result = (row[0],)
        elif statement.startswith("INSERT INTO evidence"):
            key = args[2]
            if key not in self.conn.evidence:
                row = (uuid4(), *args)
                self.conn.evidence[key] = row
                self.result = (row[0],)
        elif statement.startswith("SELECT id FROM evidence"):
            row = self.conn.evidence.get(args[0])
            self.result = (row[0],) if row else None
        elif statement.startswith("INSERT INTO claim("):
            key = args[0]
            if key not in self.conn.claims:
                row = (uuid4(), *args)
                self.conn.claims[key] = row
                self.result = (row[0],)
        elif statement.startswith("SELECT id FROM claim WHERE"):
            row = self.conn.claims.get(args[0])
            self.result = (row[0],) if row else None
        elif statement.startswith("INSERT INTO claim_evidence"):
            self.conn.claim_evidence.add(tuple(args))
        elif statement.startswith("SELECT c.id,c.claim_key,c.predicate"):
            self.rows = self._joined_rows()
            if args:
                requested_ids = {str(value) for value in args[0]}
                self.rows = [row for row in self.rows if str(row[0]) in requested_ids]
        elif statement.startswith("INSERT INTO verification"):
            key = (args[0], args[2])
            self.conn.verifications[key] = args
        elif statement.startswith("UPDATE claim SET state"):
            self.conn.claim_states[str(args[1])] = str(args[0])
        else:
            raise AssertionError(f"Unexpected SQL: {statement}")

    def fetchone(self) -> tuple | None:
        return self.result

    def fetchall(self) -> list[tuple]:
        return self.rows

    def _joined_rows(self) -> list[tuple]:
        evidences = {str(row[0]): row for row in self.conn.evidence.values()}
        snapshots = {str(row[0]): row for row in self.conn.snapshots.values()}
        linked_by_claim: dict[str, list[tuple]] = {}
        for claim_id, evidence_id, _role in self.conn.claim_evidence:
            linked_by_claim.setdefault(str(claim_id), []).append(evidences[str(evidence_id)])
        results = []
        for claim_key, claim in self.conn.claims.items():
            claim_id = claim[0]
            for evidence in linked_by_claim.get(str(claim_id), [None]):
                if evidence is None:
                    results.append((claim_id, claim_key, claim[4], claim[5], *([None] * 14)))
                    continue
                snapshot = snapshots[str(evidence[2])]
                # Evidence insert: id, source, snapshot, key, type, directness, source URL,
                # canonical, route, retrieved, date, hash, locator, excerpt, observed,
                # source date, precision, access, allowed use, provenance.
                source_snapshot = snapshot
                # Snapshot insert parameters follow the id: source, original URL, canonical,
                # source date, precision, retrieval time/date/precision, hash, locator,
                # excerpt, extraction state, access, allowed use, provenance.
                results.append(
                    (
                        claim_id,
                        claim_key,
                        claim[4],
                        claim[5],
                        evidence[0],
                        evidence[5],
                        evidence[17],
                        evidence[18],
                        "public",
                        evidence[12],
                        evidence[13],
                        evidence[2],
                        source_snapshot[2],
                        source_snapshot[3],
                        source_snapshot[13],
                        source_snapshot[14],
                        "public",
                        source_snapshot[11],
                    )
                )
        return results


def _direct_observation(url: str, excerpt: str, *, locator: str) -> SourceObservation:
    return SourceObservation(
        source_url=url,
        canonical_url=url,
        source_type="publisher_original",
        retrieval_route="direct_http",
        retrieved_at=datetime(2026, 11, 28, 10, 0, tzinfo=UTC),
        source_date=date(2026, 1, 1),
        date_precision="year",
        locator=locator,
        excerpt=excerpt,
        content_sha256="f" * 64,
        extraction_status="complete",
        access_status=AccessStatus.PUBLIC,
        allowed_use="research_replay_only",
        attribution="fixture original source observation",
    )


def test_research_activation_uses_fixture_clients_and_reserves_shared_budget() -> None:
    parallel = FixtureParallel()
    openalex = FixtureOpenAlex()
    fetch_calls: list[tuple[str, str]] = []

    def transport(url: str, *, timeout: float, max_bytes: int, pinned_ip: str) -> FetchResponse:
        fetch_calls.append((url, pinned_ip))
        return FetchResponse(
            200,
            {"Content-Type": "text/html"},
            b"<html><title>Methods</title><body><h2 id='methods'>Experimental Methods</h2>"
            b"<p>The ZnS films were grown by RF sputtering at 80 W.</p></body></html>",
        )

    fetcher = DirectFetcher(budget=SharedCallBudget(15), transport=transport, resolver=_resolver)
    budget = ActivationBudget()
    plan = ResearchActivationPlan(
        parallel_search=(
            SearchRequest(
                objective="Find Indian institutional researchers",
                search_queries=("magnetron sputtering thin films",),
                mode="fast",
            ),
        ),
        openalex=(OpenAlexWorksRequest(search="RF sputtered ZnS films", per_page=5),),
        parallel_extract=(
            ExtractRequest(
                urls=("https://publisher.example/paper",),
                objective="Extract experimental deposition methods",
            ),
        ),
        direct_urls=("https://publisher.example/paper",),
    )
    result = run_research_activation(
        plan,
        openalex_client=openalex,  # type: ignore[arg-type]
        parallel_client=parallel,  # type: ignore[arg-type]
        direct_fetcher=fetcher,
        budget=budget,
        now=datetime(2026, 11, 28, 10, 5, tzinfo=UTC),
    )
    snapshot = budget.snapshot()
    assert len(parallel.searches) == 1
    assert len(parallel.extracts) == 1
    assert len(openalex.calls) == 1
    assert fetch_calls == [("https://publisher.example/paper", "93.184.216.34")]
    assert snapshot.provider_calls == {
        "parallel_search": 1,
        "parallel_extract": 1,
        "openalex": 1,
        "azure_llm": 0,
        "direct_http": 1,
    }
    assert snapshot.actual_usd == Decimal("0.007")
    assert result.extract_url_units == 1
    assert len(result.observations) == 5
    assert result.observations[0].retrieval_route == "parallel_search"
    assert result.observations[1].retrieval_route == "openalex_indexed"
    direct_observations = [
        item for item in result.observations if item.retrieval_route == "direct_http"
    ]
    assert len(direct_observations) == 2
    assert any(item.locator == "#methods" for item in direct_observations)
    assert any(
        item.excerpt == "The ZnS films were grown by RF sputtering at 80 W."
        for item in direct_observations
    )
    assert all(item.allowed_use == "research_replay_only" for item in direct_observations)
    assert result.provider_call_counts == {
        "parallel_search": 1,
        "parallel_extract": 1,
        "openalex": 1,
        "direct_http": 1,
    }


def test_activation_plan_rejects_more_than_five_extract_url_units() -> None:
    request = ExtractRequest(
        urls=tuple(f"https://source.example/{index}" for index in range(3)),
        objective="Extract source details",
    )
    with pytest.raises(ValueError, match="five total"):
        ResearchActivationPlan(parallel_extract=(request, request))


def test_primary_negative_method_and_institution_reference_verification_is_source_based() -> None:
    primary_url = "https://publisher.example/zns-methods"
    negative_url = "https://publisher.example/spin-coating-methods"
    institution_url = "https://iit.example.edu/faculty/pawan"
    observations = (
        _direct_observation(
            primary_url,
            "The ZnS films were grown by RF sputtering at 80 W.",
            locator="Section 2, Experimental methods, paragraph 3",
        ),
        _direct_observation(
            negative_url,
            "Experimental films were prepared by sol-gel spin coating. RF magnetron sputtering "
            "is discussed in the introduction as related prior work but was not used "
            "in this study.",
            locator="Section 2, Experimental methods and Introduction, paragraphs 1-2",
        ),
        _direct_observation(
            institution_url,
            "Pawan Kumar Singh is listed as a faculty member at IIT Example.",
            locator="People / Faculty profile, biography paragraph",
        ),
        SourceObservation(
            source_url="https://openalex.org/A123",
            canonical_url="https://openalex.org/A123",
            source_type="scholarly_index",
            retrieval_route="openalex_indexed",
            retrieved_at=datetime(2026, 11, 28, 10, tzinfo=UTC),
            locator=None,
            excerpt="Pawan Kumar Singh authored a work affiliated with IIT Example.",
            extraction_status="provider_excerpt",
            access_status=AccessStatus.UNKNOWN,
            allowed_use="unknown",
        ),
    )
    claims = (
        ActivationClaim(
            claim_key="method:rf-sputtered-zns",
            subject_type="publication",
            predicate="performed_method",
            object_value={"technique": "RF sputtering", "role": "performed"},
            evidence_urls=(primary_url,),
        ),
        ActivationClaim(
            claim_key="method:spin-paper-sputtering-negative",
            subject_type="publication",
            predicate="performed_method",
            object_value={"technique": "RF magnetron sputtering", "role": "performed"},
            evidence_urls=(negative_url,),
            evidence_role="contradicts",
        ),
        ActivationClaim(
            claim_key="institution:pawan-current-profile",
            subject_type="researcher",
            predicate="institutional_profile_identity",
            object_value="Pawan Kumar Singh",
            evidence_urls=(institution_url,),
        ),
        ActivationClaim(
            claim_key="institution:pawan-index-control",
            subject_type="researcher",
            predicate="institutional_profile_identity",
            object_value="Pawan Kumar Singh",
            evidence_urls=("https://openalex.org/A123",),
        ),
    )
    conn = MemoryConnection()
    saved = persist_activation(
        conn,
        type(
            "ActivationResultFixture",
            (),
            {"observations": observations},
        )(),  # type: ignore[arg-type]
        claims,
    )
    assert saved["observations_persisted"] == 4
    direct_evidence = next(row for row in conn.evidence.values() if row[8] == "direct_http")
    assert direct_evidence[12] == "Section 2, Experimental methods, paragraph 3"
    assert direct_evidence[13] == "The ZnS films were grown by RF sputtering at 80 W."
    assert direct_evidence[2] in {row[0] for row in conn.snapshots.values()}

    results = verify_persisted_claims(
        conn,
        claim_ids=tuple(saved["claim_ids"].values()),
        verified_at=datetime(2026, 11, 28, 11, tzinfo=UTC),
    )
    decisions = {result["claim_key"]: result["decision"] for result in results}
    assert decisions["method:rf-sputtered-zns"] == "confirmed"
    assert decisions["method:spin-paper-sputtering-negative"] == "incorrect"
    assert decisions["institution:pawan-current-profile"] == "confirmed"
    assert decisions["institution:pawan-index-control"] == "insufficient_evidence"
    assert len(conn.verifications) == 4
    verified_id = saved["claim_ids"]["method:rf-sputtered-zns"]
    assert conn.claim_states[verified_id] == "verified"
    verify_persisted_claims(
        conn,
        claim_ids=(verified_id,),
        verified_at=datetime(2026, 11, 28, 12, tzinfo=UTC),
    )
    assert len(conn.verifications) == 4
    newer = observations[0].model_copy(
        update={
            "retrieved_at": datetime(2026, 11, 29, 10, tzinfo=UTC),
            "content_sha256": "a" * 64,
        }
    )
    replayed = type("ActivationResultFixture", (), {"observations": (newer,)})()
    persist_activation(conn, replayed, (claims[0],))  # type: ignore[arg-type]
    verify_persisted_claims(
        conn,
        claim_ids=(verified_id,),
        verified_at=datetime(2026, 11, 29, 12, tzinfo=UTC),
    )
    assert len(conn.verifications) == 5


def test_replayed_activation_persists_observation_and_claim_idempotently() -> None:
    url = "https://publisher.example/paper"
    observation = _direct_observation(
        url,
        "The films were grown by sputtering.",
        locator="Methods, paragraph 2",
    )
    claim = ActivationClaim(
        claim_key="method:stable-key",
        subject_type="publication",
        predicate="performed_method",
        object_value={"technique": "sputtering", "role": "performed"},
        evidence_urls=(url,),
    )
    result = type("ActivationResultFixture", (), {"observations": (observation,)})()
    conn = MemoryConnection()
    first = persist_activation(conn, result, (claim,))  # type: ignore[arg-type]
    second = persist_activation(conn, result, (claim,))  # type: ignore[arg-type]
    assert first["evidence_ids_by_url"] == second["evidence_ids_by_url"]
    assert len(conn.sources) == 1
    assert len(conn.snapshots) == 1
    assert len(conn.evidence) == 1
    assert len(conn.claims) == 1
    assert len(conn.claim_evidence) == 1
    assert conn.commits == 2
    assert conn.rollbacks == 0


def test_budget_reservation_is_conservative_and_rejects_over_ceiling_before_dispatch() -> None:
    budget = ActivationBudget(ceiling_usd=Decimal("0.006"))
    parallel = FixtureParallel()
    openalex = FixtureOpenAlex()
    plan = ResearchActivationPlan(
        parallel_search=(
            SearchRequest(
                objective="Find thin film researchers",
                search_queries=("magnetron sputtering films",),
                mode="fast",
            ),
        ),
        openalex=(OpenAlexWorksRequest(search="RF sputtered ZnS films"),),
        parallel_extract=(
            ExtractRequest(
                urls=("https://publisher.example/paper",),
                objective="Extract experimental methods",
            ),
        ),
    )
    fetcher = DirectFetcher(
        budget=SharedCallBudget(15),
        transport=lambda _url, **_kwargs: FetchResponse(200, {}, b""),
        resolver=_resolver,
    )
    result = run_research_activation(
        plan,
        openalex_client=openalex,  # type: ignore[arg-type]
        parallel_client=parallel,  # type: ignore[arg-type]
        direct_fetcher=fetcher,
        budget=budget,
    )
    assert len(parallel.searches) == 1
    assert len(openalex.calls) == 1
    assert len(parallel.extracts) == 0
    assert result.failures[0].provider == "parallel_extract"
    assert budget.snapshot().actual_usd == Decimal("0.006")


def test_verifier_requires_persisted_source_snapshot_locator_and_allowed_use() -> None:
    conn = MemoryConnection()
    url = "https://publisher.example/paper"
    obs = _direct_observation(
        url,
        "The films were grown by sputtering.",
        locator="Methods, paragraph 2",
    ).model_copy(update={"allowed_use": "unknown"})
    claim = ActivationClaim(
        claim_key="method:unknown-rights",
        subject_type="publication",
        predicate="performed_method",
        object_value={"technique": "sputtering", "role": "performed"},
        evidence_urls=(url,),
    )
    result = type("ActivationResultFixture", (), {"observations": (obs,)})()
    saved = persist_activation(conn, result, (claim,))  # type: ignore[arg-type]
    verdict = verify_persisted_claims(conn, claim_ids=tuple(saved["claim_ids"].values()))[0]
    assert verdict["decision"] == "insufficient_evidence"


def test_verifier_requires_an_explicit_nonempty_claim_scope() -> None:
    with pytest.raises(ValueError, match="explicit non-empty"):
        verify_persisted_claims(MemoryConnection(), claim_ids=())


def test_activation_call_counts_include_failed_dispatches_and_redirects() -> None:
    class BrokenParallel(FixtureParallel):
        def search(self, request: SearchRequest) -> ProviderResponse:
            self.searches.append(request)
            raise RuntimeError("fixture provider failure")

    class RedirectThenSuccess:
        def __init__(self) -> None:
            self.calls = 0

        def __call__(
            self, url: str, *, timeout: float, max_bytes: int, pinned_ip: str
        ) -> FetchResponse:
            self.calls += 1
            if self.calls == 1:
                return FetchResponse(302, {"Location": "https://publisher.example/final"}, b"")
            return FetchResponse(200, {}, b"Final original text")

    transport = RedirectThenSuccess()
    fetcher = DirectFetcher(budget=SharedCallBudget(15), transport=transport, resolver=_resolver)
    result = run_research_activation(
        ResearchActivationPlan(
            parallel_search=(
                SearchRequest(
                    objective="Find Indian research groups",
                    search_queries=("magnetron sputtering films",),
                    mode="fast",
                ),
            ),
            direct_urls=("https://publisher.example/start",),
        ),
        openalex_client=FixtureOpenAlex(),  # type: ignore[arg-type]
        parallel_client=BrokenParallel(),  # type: ignore[arg-type]
        direct_fetcher=fetcher,
        budget=ActivationBudget(),
    )
    assert len(result.failures) == 1
    assert result.provider_call_counts["parallel_search"] == 1
    assert result.provider_call_counts["direct_http"] == 2
    assert transport.calls == 2


def test_activation_stops_parallel_lane_after_authentication_failure() -> None:
    class AuthFailParallel(FixtureParallel):
        def search(self, request: SearchRequest) -> ProviderResponse:
            self.searches.append(request)
            raise ProviderError("authentication_error", "redacted fixture error")

    parallel = AuthFailParallel()
    openalex = FixtureOpenAlex()
    plan = ResearchActivationPlan(
        parallel_search=(
            SearchRequest(
                objective="Search official product sources",
                search_queries=("ATC Flagship thin film research",),
                mode="fast",
            ),
            SearchRequest(
                objective="Search institution sources",
                search_queries=("IIT Bombay nanofabrication facility",),
                mode="fast",
            ),
        ),
        parallel_extract=(ExtractRequest(urls=("https://publisher.example/paper",)),),
    )
    result = run_research_activation(
        plan,
        openalex_client=openalex,
        parallel_client=parallel,  # type: ignore[arg-type]
        direct_fetcher=DirectFetcher(budget=SharedCallBudget(15), resolver=_resolver),
        budget=ActivationBudget(),
    )
    assert len(parallel.searches) == 1
    assert result.provider_call_counts["parallel_search"] == 1
    assert result.provider_call_counts["parallel_extract"] == 0
    assert [failure.error_code for failure in result.failures] == [
        "authentication_error",
        "lane_stopped_after_nonretryable_error",
        "lane_stopped_after_nonretryable_error",
    ]
