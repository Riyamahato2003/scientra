import inspect
import json
import time
from email.message import Message
from pathlib import Path
from urllib.error import HTTPError, URLError

import pytest

from app.cp5.evidence import Journal
from app.discovery.budget import BudgetExceeded, SharedSearchBudget
from app.research_harness import web as web_module
from app.research_harness.hermes_runner import _build_runtime
from app.research_harness.web import (
    HermesProviderError,
    KeenableTinyFishProvider,
    Limits,
    WebResearch,
)


class Response:
    def __init__(self, payload):
        self.payload = payload

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return None

    def read(self, _limit):
        return self.payload


def http_error(status, retry_after=None):
    headers = Message()
    if retry_after:
        headers["Retry-After"] = retry_after
    return HTTPError("https://provider.invalid", status, "error", headers, None)


@pytest.mark.parametrize(
    ("status", "failure_class"),
    [
        (401, "authentication_error"),
        (402, "payment_required"),
        (403, "authentication_error"),
        (429, "rate_limited"),
        (500, "http_server_error"),
        (503, "http_server_error"),
    ],
)
def test_http_errors_are_classified_before_url_errors(monkeypatch, status, failure_class):
    provider = KeenableTinyFishProvider("k", "t")
    monkeypatch.setattr(
        web_module.urllib.request,
        "urlopen",
        lambda *a, **k: (_ for _ in ()).throw(http_error(status, "120")),
    )

    with pytest.raises(HermesProviderError) as exc:
        provider._request("keenable", "search", "https://provider.invalid", "GET")

    assert exc.value.failure_class == failure_class
    assert provider.stats["keenable_search"]["failures"] == 1
    if status == 429:
        assert exc.value.retry_after_seconds == 120


def test_malformed_json_is_protocol_error_and_network_error_is_transport(monkeypatch):
    provider = KeenableTinyFishProvider("k", "t")
    monkeypatch.setattr(web_module.urllib.request, "urlopen", lambda *a, **k: Response(b"{"))
    with pytest.raises(HermesProviderError) as malformed:
        provider._request("keenable", "search", "https://provider.invalid", "GET")
    assert malformed.value.failure_class == "protocol_error"

    monkeypatch.setattr(
        web_module.urllib.request,
        "urlopen",
        lambda *a, **k: (_ for _ in ()).throw(URLError("offline")),
    )
    with pytest.raises(HermesProviderError) as transport:
        provider._request("tinyfish", "search", "https://provider.invalid", "GET")
    assert transport.value.failure_class == "transport_error"


def test_empty_tinyfish_key_disables_paid_fallback(monkeypatch):
    provider = KeenableTinyFishProvider("k", "")
    monkeypatch.setattr(
        web_module.urllib.request,
        "urlopen",
        lambda *a, **k: (_ for _ in ()).throw(http_error(402)),
    )
    with pytest.raises(HermesProviderError) as exc:
        provider.search("oxide thin films India", 10)
    assert exc.value.failure_class == "payment_required"
    assert provider.stats["keenable_search"]["calls"] == 1
    assert provider.stats["tinyfish_search"]["calls"] == 0
    assert provider.stats["tinyfish_fetch"]["calls"] == 0


@pytest.mark.parametrize("operation", ["search", "fetch"])
@pytest.mark.parametrize("name", ["keenable", "tinyfish"])
def test_both_provider_circuits_cool_down_and_recover(operation, name):
    provider = KeenableTinyFishProvider("k", "t")
    error = HermesProviderError("transport_error")
    provider._record_failure(operation, name, error)
    assert provider._circuit_open(operation, name)
    provider._stopped[(operation, name)]["retry_at"] = time.monotonic() - 1
    assert not provider._circuit_open(operation, name)


def test_authentication_failure_opens_only_that_provider_circuit(monkeypatch):
    provider = KeenableTinyFishProvider("k", "t")
    calls = []

    def open_url(req, **_kwargs):
        calls.append(req.full_url)
        if "keenable.ai" in req.full_url:
            raise http_error(401)
        return Response(
            json.dumps(
                {
                    "results": [
                        {
                            "position": 1,
                            "title": "Study",
                            "url": "https://example.org/a",
                            "snippet": "Research",
                        }
                    ]
                }
            ).encode()
        )

    monkeypatch.setattr(web_module.urllib.request, "urlopen", open_url)
    assert provider.search("Indian materials research", 10)["provider"] == "tinyfish"
    assert provider.search("Indian laboratory funding", 10)["provider"] == "tinyfish"
    assert sum("keenable.ai" in url for url in calls) == 1
    assert sum("tinyfish.ai" in url for url in calls) == 2


def test_rate_limit_respects_retry_after_and_uses_secondary(monkeypatch):
    provider = KeenableTinyFishProvider("k", "t")
    calls = []

    def open_url(req, **_kwargs):
        calls.append(req.full_url)
        if "keenable.ai" in req.full_url:
            raise http_error(429, "90")
        return Response(
            json.dumps(
                {
                    "results": [
                        {"title": "Paper", "url": "https://example.org/p", "snippet": "Thin film"}
                    ]
                }
            ).encode()
        )

    monkeypatch.setattr(web_module.urllib.request, "urlopen", open_url)
    provider.search("Indian sputtering research", 10)
    assert provider._circuit_open("search", "keenable")
    assert sum("keenable.ai" in url for url in calls) == 1


def test_empty_search_falls_back_and_accounts_each_request(monkeypatch):
    provider = KeenableTinyFishProvider("k", "t")
    calls = []

    def open_url(req, **_kwargs):
        calls.append(req.full_url)
        if "keenable.ai" in req.full_url:
            body = {
                "results": [],
                "usage": {"credits": 1, "paid": False, "cost": {"amount_decimal": "0.004"}},
            }
        else:
            body = {
                "results": [
                    {
                        "position": 1,
                        "site_name": "example.org",
                        "title": "Study",
                        "snippet": "Evidence",
                        "url": "https://example.org/study",
                    }
                ]
            }
        return Response(json.dumps(body).encode())

    monkeypatch.setattr(web_module.urllib.request, "urlopen", open_url)
    result = provider.search("Indian materials research", 10)

    assert result["provider"] == "tinyfish"
    assert result["data"]["web"][0]["provider"] == "tinyfish"
    assert len(calls) == 2
    assert provider.stats["keenable_search"]["calls"] == 1
    assert provider.stats["tinyfish_search"]["calls"] == 1
    assert provider.stats["tinyfish_search"]["fallback_requests"] == 1
    assert provider.stats["keenable_search"]["credits"] == 1
    assert provider.stats["keenable_search"]["free_requests"] == 1
    assert provider.stats["keenable_search"]["charge_usd_micros"] == 4000


def test_partial_fetch_error_falls_back_without_opening_circuit(monkeypatch):
    provider = KeenableTinyFishProvider("k", "t")

    def open_url(req, **_kwargs):
        if "keenable.ai" in req.full_url:
            return Response(
                json.dumps(
                    {"results": [{"url": "https://example.org", "error": {"code": "blocked"}}]}
                ).encode()
            )
        return Response(
            json.dumps(
                {
                    "results": [
                        {
                            "url": "https://example.org",
                            "final_url": "https://example.org/final",
                            "title": "Page",
                            "text": "Source text",
                        }
                    ],
                    "errors": [],
                }
            ).encode()
        )

    monkeypatch.setattr(web_module.urllib.request, "urlopen", open_url)
    result = provider.extract("https://example.org")

    assert result[0]["provider"] == "tinyfish"
    assert result[0]["final_url"] == "https://example.org/final"
    assert not provider._circuit_open("fetch", "keenable")
    assert provider.stats["keenable_fetch"]["failures"] == 1
    assert provider.stats["tinyfish_fetch"]["successes"] == 1


def test_both_providers_unavailable_returns_failure_without_retries(monkeypatch):
    provider = KeenableTinyFishProvider("k", "t")
    calls = []

    def open_url(req, **_kwargs):
        calls.append(req.full_url)
        raise http_error(401)

    monkeypatch.setattr(web_module.urllib.request, "urlopen", open_url)
    with pytest.raises(HermesProviderError, match="authentication_error"):
        provider.search("Indian laboratory recruitment", 10)
    assert len(calls) == 2
    with pytest.raises(HermesProviderError):
        provider.search("Indian laboratory recruitment", 10)
    assert len(calls) == 2


def test_shared_search_budget_is_shared_between_worker_instances(tmp_path: Path):
    state_path = tmp_path / "shared-search.json"
    first = SharedSearchBudget(3, openalex_limit=1, provider_limit=2, state_path=state_path)
    second = SharedSearchBudget(3, openalex_limit=1, provider_limit=2, state_path=state_path)
    first.reserve_provider()
    second.reserve_provider()
    with pytest.raises(BudgetExceeded):
        first.reserve_provider()
    assert second.snapshot().reserved == 2


def test_final_redirect_is_public_and_provenance_is_retained(monkeypatch, tmp_path):
    provider = KeenableTinyFishProvider("k", "t")
    urls = []
    monkeypatch.setattr(
        web_module, "resolve_public_destination", lambda url: urls.append(url) or url
    )

    def open_url(req, **_kwargs):
        return Response(
            json.dumps(
                {
                    "results": [
                        {
                            "url": "https://example.org/original",
                            "content": "Exact scientific source text",
                            "title": "Source title",
                            "usage": {"credits": 1, "paid": False},
                        }
                    ]
                }
            ).encode()
        )

    monkeypatch.setattr(web_module.urllib.request, "urlopen", open_url)
    web = WebResearch(provider, Journal(tmp_path / "journal"), Limits())
    web.discovered.add("https://example.org/original")
    receipt = web.fetch("https://example.org/original", route="provider")

    assert receipt["status"] == "ok"
    source = web.sources[receipt["source_id"]]
    assert source["url"] == "https://example.org/original"
    assert source["final_url"] == "https://example.org/original"
    assert source["provider"] == "keenable"
    assert source["title"] == "Source title"
    assert urls == ["https://example.org/original", "https://example.org/original"]


def test_provider_captcha_text_is_denied_and_never_captured_as_source(tmp_path, monkeypatch):
    provider = KeenableTinyFishProvider("k", "t")
    monkeypatch.setattr(
        provider,
        "extract",
        lambda url: [{"url": url, "content": "Please complete the CAPTCHA to verify you are human."}],
    )
    web = WebResearch(provider, Journal(tmp_path / "journal"), Limits())
    url = "https://example.org/restricted-document"
    web.discovered.add(url)

    receipt = web.fetch(url, route="provider")

    assert receipt["status"] == "restricted_or_challenge"
    assert url in web.denied
    assert not web.sources


def test_provider_final_url_mismatch_is_not_attached_to_requested_source(tmp_path, monkeypatch):
    provider = KeenableTinyFishProvider("k", "t")
    monkeypatch.setattr(
        provider,
        "extract",
        lambda url: [{"url": url, "final_url": "https://example.org/home", "content": "PDF text from another page"}],
    )
    web = WebResearch(provider, Journal(tmp_path / "journal"), Limits())
    url = "https://example.org/facilities.pdf"
    web.discovered.add(url)

    receipt = web.fetch(url, route="provider")

    assert receipt["status"] == "provider_extract_failed"
    assert not web.sources


def test_unsafe_final_redirect_is_rejected_then_secondary_can_succeed(monkeypatch):
    provider = KeenableTinyFishProvider("k", "t")
    monkeypatch.setattr(
        web_module,
        "resolve_public_destination",
        lambda url: (
            (_ for _ in ()).throw(ValueError("private destination")) if "127.0.0.1" in url else url
        ),
    )

    def open_url(req, **_kwargs):
        if "keenable.ai" in req.full_url:
            body = {
                "results": [
                    {
                        "url": "https://example.org",
                        "content": "Unsafe redirect text",
                        "title": "Bad",
                    }
                ]
            }
        else:
            body = {
                "results": [
                    {
                        "url": "https://example.org",
                        "final_url": "https://example.org/final",
                        "text": "Safe source",
                        "title": "Good",
                    }
                ],
                "errors": [],
            }
        return Response(json.dumps(body).encode())

    monkeypatch.setattr(web_module.urllib.request, "urlopen", open_url)
    original_request = provider._request

    def request_with_private_redirect(provider_name, operation, url, method, body=None):
        result = original_request(provider_name, operation, url, method, body)
        if provider_name == "keenable" and operation == "fetch":
            result["results"][0]["url"] = "http://127.0.0.1/private"
        return result

    provider._request = request_with_private_redirect
    result = provider.extract("https://example.org")

    assert result[0]["provider"] == "tinyfish"
    assert result[0]["final_url"] == "https://example.org/final"


def test_active_runtime_does_not_construct_parallel_or_exa_clients():
    source = inspect.getsource(_build_runtime)
    assert "KeenableTinyFishProvider(" in source
    assert "ParallelClient(" not in source
    assert "HermesProvider(" not in source
