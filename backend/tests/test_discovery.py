from __future__ import annotations

import json
import logging
import threading
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime

import pytest
from pydantic import ValidationError

from app.discovery.budget import BudgetExceeded, SharedCallBudget
from app.discovery.evidence import grade_observation, merge_observation
from app.discovery.fetch import DirectFetcher, FetchResponse
from app.discovery.models import (
    AccessStatus,
    EvidenceGrade,
    ExtractRequest,
    SearchRequest,
    SourceObservation,
)
from app.discovery.providers import (
    HTTPResult,
    OpenAlexClient,
    ParallelClient,
    ProviderError,
    urllib_transport,
)
from app.discovery.queries import (
    DiscoveryProfile,
    institution_first_queries,
    publication_first_queries,
)
from app.discovery.urls import UnsafeURLError, canonicalize_url, validate_public_destination


def public_resolver(host: str, port: int, *, type: int) -> list[tuple]:
    assert port == 443
    assert type
    return [(None, None, None, None, ("93.184.216.34", 443))]


class FakeTransport:
    def __init__(self, response: HTTPResult | None = None) -> None:
        self.response = response or HTTPResult(200, {"results": []}, {})
        self.calls: list[tuple[str, str, dict[str, str], bytes | None]] = []

    def __call__(
        self, method: str, url: str, *, headers: dict[str, str], body: bytes | None, timeout: float
    ) -> HTTPResult:
        self.calls.append((method, url, headers, body))
        return self.response


def test_parallel_rejects_old_query_field_before_dispatch() -> None:
    transport = FakeTransport()
    client = ParallelClient(
        api_key="sentinel-secret", budget=SharedCallBudget(3), transport=transport
    )
    with pytest.raises(ProviderError) as caught:
        client.search({"objective": "find labs", "query": ["thin film"]})
    assert caught.value.code == "invalid_request"
    assert not transport.calls


def test_parallel_search_uses_documented_search_queries_payload() -> None:
    transport = FakeTransport()
    client = ParallelClient(
        api_key="sentinel-secret", budget=SharedCallBudget(3), transport=transport
    )
    response = client.search(
        {
            "objective": "Find Indian groups publishing thin film methods",
            "search_queries": ["thin film deposition"],
        }
    )
    assert response.provider == "parallel"
    assert len(transport.calls) == 1
    method, url, _, body = transport.calls[0]
    assert method == "POST" and url.endswith("/v1/search")
    assert body is not None and b'"search_queries"' in body and b'"query"' not in body


def test_parallel_422_is_non_retryable_and_charged_once(caplog: pytest.LogCaptureFixture) -> None:
    transport = FakeTransport(HTTPResult(422, {"error": {"message": "private body"}}, {}))
    budget = SharedCallBudget(10)
    client = ParallelClient(
        api_key="sentinel-secret", budget=budget, transport=transport, max_retries=3
    )
    with caplog.at_level(logging.WARNING):
        with pytest.raises(ProviderError) as caught:
            client.search({"objective": "search", "search_queries": ["xrd methods research"]})
    assert caught.value.code == "configuration_error"
    assert not caught.value.retryable
    assert len(transport.calls) == 1
    assert budget.snapshot().reserved == 1
    assert "sentinel-secret" not in caplog.text
    assert "private body" not in caplog.text


def test_retryable_503_is_bounded_and_charged_per_attempt() -> None:
    class Flaky(FakeTransport):
        def __call__(
            self,
            method: str,
            url: str,
            *,
            headers: dict[str, str],
            body: bytes | None,
            timeout: float,
        ) -> HTTPResult:
            self.calls.append((method, url, headers, body))
            return (
                HTTPResult(503, {}, {})
                if len(self.calls) == 1
                else HTTPResult(200, {"results": []}, {})
            )

    transport = Flaky()
    budget = SharedCallBudget(2)
    client = ParallelClient(
        api_key="key", budget=budget, transport=transport, max_retries=1, sleep=lambda _: None
    )
    client.search({"objective": "search", "search_queries": ["thin film research"]})
    assert len(transport.calls) == 2
    assert budget.snapshot().reserved == 2


def test_parallel_budget_is_checked_before_provider_dispatch() -> None:
    transport = FakeTransport()
    client = ParallelClient(api_key="key", budget=SharedCallBudget(0), transport=transport)
    with pytest.raises(BudgetExceeded):
        client.search({"objective": "search", "search_queries": ["thin film research"]})
    assert not transport.calls


def test_parallel_malformed_result_is_rejected_structurally() -> None:
    transport = FakeTransport(HTTPResult(200, {"results": [{"title": "missing URL"}]}, {}))
    client = ParallelClient(api_key="key", budget=SharedCallBudget(1), transport=transport)
    with pytest.raises(ProviderError) as caught:
        client.search({"objective": "search", "search_queries": ["thin film research"]})
    assert caught.value.code == "invalid_response"


def test_successful_non_json_provider_body_is_a_structured_nonretryable_error(monkeypatch) -> None:
    class Response:
        status = 200
        headers = {}

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def read(self, limit):
            return b"<html>service unavailable</html>"

    class Opener:
        def open(self, request, timeout):
            return Response()

    monkeypatch.setattr("app.discovery.providers.build_opener", lambda handler: Opener())
    with pytest.raises(ProviderError) as caught:
        urllib_transport(
            "POST",
            "https://api.parallel.ai/v1/search",
            headers={"content-type": "application/json"},
            body=b"{}",
            timeout=1,
        )
    assert caught.value.code == "invalid_response"
    assert not caught.value.retryable


def test_openalex_search_uses_bounded_works_endpoint_and_parses_work() -> None:
    transport = FakeTransport(
        HTTPResult(
            200,
            {
                "meta": {"count": 1},
                "results": [
                    {
                        "id": "https://openalex.org/W123",
                        "doi": "https://doi.org/10.1234/example",
                        "title": "Thin film study",
                        "publication_date": "2026-01-02",
                        "best_oa_location": {
                            "landing_page_url": "https://publisher.example/article/123",
                            "pdf_url": "https://10.0.0.8/private.pdf",
                            "license": "cc-by-4.0 " + ("l" * 200),
                            "is_oa": True,
                            "version": "publishedVersion " + ("v" * 100),
                            "source": {"unbounded_payload": "x" * 1_000_000},
                        },
                        "open_access": {
                            "is_oa": True,
                            "unbounded_payload": "x" * 1_000_000,
                        },
                        "primary_location": {"unbounded_payload": "x" * 1_000_000},
                        "authorships": [
                            {
                                "author": {
                                    "id": "https://openalex.org/A1",
                                    "display_name": "A. Author",
                                },
                                "institutions": [
                                    {
                                        "id": "https://openalex.org/I123",
                                        "display_name": "Example Institute",
                                        "country_code": "IN",
                                    }
                                ],
                            }
                        ],
                        "abstract_inverted_index": {
                            "Films": [0],
                            "were": [1],
                            "grown": [2],
                            "by": [3],
                            "sputtering.": [4],
                        },
                    }
                ],
            },
            {},
        )
    )
    client = OpenAlexClient(
        api_key="unit-test-key", budget=SharedCallBudget(1), transport=transport
    )
    response = client.search_works(
        {
            "search": "sputtering thin films",
            "per_page": 5,
            "from_publication_date": "2024-01-01",
            "to_publication_date": "2026-12-31",
            "institution_id": "I123",
            "institution_country_code": "IN",
        }
    )
    method, url, _, body = transport.calls[0]
    assert method == "GET" and url.startswith("https://api.openalex.org/works?")
    assert "per_page=5" in url and "institutions.id%3AI123" in url
    assert "authorships.institutions.country_code%3Ain" in url
    assert "api_key=unit-test-key" in url
    assert body is None
    assert response.hits[0].url == "https://doi.org/10.1234/example"
    assert response.hits[0].published_at.isoformat() == "2026-01-02"
    assert response.hits[0].excerpts == ("Films were grown by sputtering.",)
    assert response.hits[0].provider_metadata["authorships"][0]["author_name"] == "A. Author"
    metadata = response.hits[0].provider_metadata
    assert metadata["best_oa_location"] == {
        "landing_page_url": "https://publisher.example/article/123",
        "pdf_url": None,
        "license": "cc-by-4.0 " + ("l" * 110),
        "is_oa": True,
        "version": "publishedVersion " + ("v" * 63),
    }
    assert metadata["open_access"] == {"is_oa": True}
    assert "primary_location" not in metadata
    assert len(json.dumps(metadata)) < 10_000
    assert "unit-test-key" not in response.request_fingerprint


def test_openalex_rate_limit_retries_once_after_server_wait() -> None:
    class SequenceTransport:
        def __init__(self) -> None:
            self.responses = [
                HTTPResult(
                    429,
                    {"reason": "requests_per_second", "retryAfter": 0.25},
                    {},
                ),
                HTTPResult(200, {"results": []}, {}),
            ]
            self.calls = []

        def __call__(self, method, url, *, headers, body, timeout):
            self.calls.append((method, url, headers, body))
            return self.responses.pop(0)

    transport = SequenceTransport()
    delays = []
    budget = SharedCallBudget(2)
    client = OpenAlexClient(
        budget=budget,
        transport=transport,
        max_retries=1,
        sleep=delays.append,
    )

    client.search_works({"search": "sputtering thin films", "per_page": 5})

    assert len(transport.calls) == 2
    assert delays == [0.25]
    assert budget.snapshot().reserved == 2


def test_openalex_daily_budget_rate_limit_does_not_retry() -> None:
    transport = FakeTransport(
        HTTPResult(
            429,
            {"reason": "daily_budget", "retryAfter": 1},
            {"Retry-After": "1"},
        )
    )
    delays = []
    budget = SharedCallBudget(4)
    client = OpenAlexClient(
        budget=budget,
        transport=transport,
        max_retries=3,
        sleep=delays.append,
    )

    with pytest.raises(ProviderError) as caught:
        client.search_works({"search": "sputtering thin films", "per_page": 5})

    assert caught.value.code == "rate_limited"
    assert caught.value.reason == "daily_budget"
    assert not caught.value.retryable
    assert len(transport.calls) == 1
    assert delays == []
    assert budget.snapshot().reserved == 1


def test_openalex_best_oa_location_discards_non_public_and_unbounded_values() -> None:
    hit = OpenAlexClient._openalex_hit(
        {
            "id": "https://openalex.org/W124",
            "title": "T" * 2_000,
            "abstract": "A" * 25_000,
            "best_oa_location": {
                "landing_page_url": "https://user:pass@example.org/paper",
                "pdf_url": "http://example.org/paper.pdf",
                "license": "L" * 1_000,
                "is_oa": "yes",
                "version": "V" * 100,
            },
            "authorships": [
                {
                    "author": {"id": "https://openalex.org/A1", "display_name": "N" * 800},
                    "institutions": [
                        {
                            "id": "https://openalex.org/I1",
                            "display_name": "I" * 800,
                            "country_code": "IN" * 20,
                        }
                    ],
                }
            ],
            "abstract_inverted_index": {
                "word": list(range(25_000)),
                "ignored": [True, -1],
            },
        }
    )

    metadata = hit.provider_metadata
    location = metadata["best_oa_location"]
    assert location == {
        "landing_page_url": None,
        "pdf_url": None,
        "license": "L" * 120,
        "is_oa": None,
        "version": "V" * 80,
    }
    assert len(hit.title) == 1_000
    assert len(hit.excerpts[0]) == 20_000
    assert len(metadata["authorships"][0]["author_name"]) == 500
    assert len(metadata["authorships"][0]["institutions"][0]["display_name"]) == 500
    assert len(metadata["authorships"][0]["institutions"][0]["country_code"]) == 8
    assert len(OpenAlexClient._reconstruct_abstract({"word": list(range(25_000))})) <= 20_000


def test_parallel_extract_requires_public_https_destination() -> None:
    transport = FakeTransport()
    client = ParallelClient(
        api_key="key",
        budget=SharedCallBudget(2),
        transport=transport,
        destination_validator=lambda url: validate_public_destination(
            url, resolver=public_resolver
        ),
    )
    with pytest.raises(ProviderError):
        client.extract({"urls": ["https://127.0.0.1/private"]})
    assert not transport.calls


def test_parallel_extract_places_full_content_in_advanced_settings() -> None:
    transport = FakeTransport(
        HTTPResult(
            200,
            {
                "results": [
                    {
                        "url": "https://publisher.example/paper",
                        "title": "Methods",
                        "excerpts": ["RF sputtering"],
                        "full_content": "The films were grown by RF sputtering.",
                    }
                ]
            },
            {},
        )
    )
    client = ParallelClient(
        api_key="key",
        budget=SharedCallBudget(1),
        transport=transport,
        destination_validator=lambda url: url,
        max_retries=0,
    )
    result = client.extract(
        {
            "urls": ["https://publisher.example/paper"],
            "objective": "Extract experimental methods",
            "advanced_settings": {"full_content": True},
        }
    )
    sent = json.loads(transport.calls[0][3] or b"{}")
    assert sent["advanced_settings"] == {"full_content": True}
    assert result.hits[0].provider_metadata["full_content"] == (
        "The films were grown by RF sputtering."
    )

    with pytest.raises(ValidationError, match="advanced setting"):
        ExtractRequest(
            urls=("https://publisher.example/paper",),
            advanced_settings={"full_content": True, "max_chars_total": 10},
        )


def test_canonical_url_drops_fragment_preserves_query() -> None:
    assert canonicalize_url("HTTPS://Example.Org/paper?a=1&b=2#page=5") == (
        "https://example.org/paper?a=1&b=2"
    )
    assert canonicalize_url("https://[2606:4700:4700::1111]/") == (
        "https://[2606:4700:4700::1111]/"
    )


def test_direct_fetch_deduplicates_canonical_url() -> None:
    calls: list[str] = []

    def transport(url: str, *, timeout: float, max_bytes: int, pinned_ip: str) -> FetchResponse:
        calls.append(url)
        assert pinned_ip == "93.184.216.34"
        return FetchResponse(200, {"Content-Type": "text/html"}, b"public article")

    fetcher = DirectFetcher(
        budget=SharedCallBudget(2), transport=transport, resolver=public_resolver
    )
    first = fetcher.fetch("https://example.org/paper?version=2#page=3")
    duplicate = fetcher.fetch("https://EXAMPLE.org/paper?version=2#page=8")
    assert first.accepted_as_evidence
    assert duplicate.reason == "duplicate_url"
    assert calls == ["https://example.org/paper?version=2"]


@pytest.mark.parametrize(
    ("status", "headers", "body"),
    [
        (403, {"Content-Type": "text/html"}, b"restricted"),
        (200, {"Content-Type": "text/html"}, b"CAPTCHA: verify you are human"),
    ],
)
def test_direct_fetch_does_not_accept_restricted_or_challenge_pages(
    status: int, headers: dict[str, str], body: bytes
) -> None:
    fetcher = DirectFetcher(
        budget=SharedCallBudget(1),
        transport=lambda _url, **_kwargs: FetchResponse(status, headers, body),
        resolver=public_resolver,
    )
    result = fetcher.fetch("https://example.org/paper")
    assert not result.accepted_as_evidence
    assert result.reason == "restricted_or_challenge"


def test_redirect_is_revalidated_and_private_target_is_not_fetched() -> None:
    calls: list[str] = []

    def transport(url: str, *, timeout: float, max_bytes: int, pinned_ip: str) -> FetchResponse:
        calls.append(url)
        assert pinned_ip == "93.184.216.34"
        return FetchResponse(302, {"Location": "http://127.0.0.1/admin"}, b"")

    fetcher = DirectFetcher(
        budget=SharedCallBudget(2), transport=transport, resolver=public_resolver
    )
    with pytest.raises(UnsafeURLError):
        fetcher.fetch("https://example.org/redirect")
    assert calls == ["https://example.org/redirect"]


def test_ssrf_rejects_private_literal_and_private_dns() -> None:
    with pytest.raises(UnsafeURLError):
        canonicalize_url("https://10.0.0.2/secret")
    with pytest.raises(UnsafeURLError):
        validate_public_destination(
            "https://example.org/",
            resolver=lambda *_args, **_kwargs: [(None, None, None, None, ("127.0.0.1", 443))],
        )


def test_restricted_and_challenge_observations_are_never_evidence() -> None:
    base = SourceObservation(
        source_url="https://example.org/a",
        canonical_url="https://example.org/a",
        source_type="publisher",
        retrieval_route="direct_https",
        retrieved_at=datetime.now(UTC),
        locator="Methods, paragraph 2",
        excerpt="The films were deposited by sputtering.",
        extraction_status="complete",
        access_status=AccessStatus.CHALLENGE,
        allowed_use="permitted",
    )
    assert grade_observation(base) == EvidenceGrade.REJECTED
    restricted = base.model_copy(update={"access_status": AccessStatus.RESTRICTED})
    assert grade_observation(restricted) == EvidenceGrade.REJECTED


def test_http_challenge_detector_does_not_accept_captcha_or_403() -> None:
    from app.discovery.evidence import is_challenge_page

    assert is_challenge_page(status_code=200, headers={}, body="Please verify you are human")
    assert is_challenge_page(status_code=403, headers={}, body="publisher")
    assert not is_challenge_page(status_code=200, headers={}, body="Methods: sputtering was used")


def test_shared_concurrent_budget_cannot_be_overspent() -> None:
    budget = SharedCallBudget(25)
    barrier = threading.Barrier(40)

    def reserve() -> bool:
        barrier.wait()
        try:
            budget.reserve()
            return True
        except BudgetExceeded:
            return False

    with ThreadPoolExecutor(max_workers=40) as pool:
        results = list(pool.map(lambda _: reserve(), range(40)))
    assert sum(results) == 25
    assert budget.snapshot().reserved == 25
    assert budget.snapshot().remaining == 0


def test_source_observations_append_without_overwriting_usable_record() -> None:
    old = SourceObservation(
        source_url="https://example.org/paper",
        canonical_url="https://example.org/paper",
        source_type="publisher",
        retrieval_route="direct_https",
        retrieved_at=datetime(2026, 11, 1, tzinfo=UTC),
        locator="Methods, p. 3",
        excerpt=(
            "A sufficiently complete original excerpt describing the experimental "
            "deposition conditions."
        ),
        content_sha256="a" * 64,
        extraction_status="complete",
        access_status=AccessStatus.PUBLIC,
        allowed_use="permitted",
    )
    short = old.model_copy(
        update={
            "retrieved_at": datetime(2026, 11, 2, tzinfo=UTC),
            "excerpt": "short",
            "content_sha256": "b" * 64,
        }
    )
    merged = merge_observation(old, short)
    assert len(merged) == 2
    assert merged[0].excerpt == old.excerpt
    assert merged[1].excerpt == "short"
    assert merged[0].grade == EvidenceGrade.SUPPORTED


def test_query_profiles_separate_publication_and_institution_intent() -> None:
    profile = DiscoveryProfile("Korvus HEX", ("magnetron sputtering", "electron beam evaporation"))
    publication = publication_first_queries(profile)
    institution = institution_first_queries(profile)
    assert publication[0] == "magnetron sputtering experimental methods"
    assert institution[0] == "magnetron sputtering faculty research India"
    assert all("India" not in item for item in publication)


def test_query_profiles_work_for_non_usual_research_profile_without_product_terms() -> None:
    profile = DiscoveryProfile("Example system", (), ("thin film metrology",))
    assert publication_first_queries(profile) == ("thin film metrology experimental methods",)
    assert institution_first_queries(profile) == ("thin film metrology faculty research India",)


def test_parallel_invalid_extra_fields_are_forbidden() -> None:
    with pytest.raises(ValueError):
        SearchRequest.model_validate(
            {"objective": "search", "query": ["bad"], "search_queries": ["good"]}
        )
