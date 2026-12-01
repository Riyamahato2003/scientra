"""Deterministic tests for cumulative authorized workflow call accounting."""

from __future__ import annotations

import json
from concurrent.futures import ThreadPoolExecutor

import pytest

from app.workflow_campaign import (
    FRESH_CAMPAIGN_LIMITS,
    RESOURCE_LIMITS,
    CampaignBudgetLedger,
    CampaignLedgerConflict,
    CampaignLedgerError,
    CampaignLimitExceeded,
    CampaignTerminalReceipt,
    parse_campaign_limits,
)

AUTHORIZATION_ID = "scientra-nov29-autonomous-v1"
ZERO = {name: 0 for name in RESOURCE_LIMITS}


def _bounds(**changes: int) -> dict[str, int]:
    return {**ZERO, **changes}


def _fresh_bounds(**changes: int) -> dict[str, int]:
    zeros = {name: 0 for name in FRESH_CAMPAIGN_LIMITS}
    return {**zeros, **changes}


def _ledger(tmp_path, *, limits=None, authorization_id=AUTHORIZATION_ID):
    return CampaignBudgetLedger(
        (tmp_path / f"{authorization_id}.campaign.json").absolute(),
        authorization_id=authorization_id,
        limits=limits,
    )


def test_campaign_reserves_atomically_and_preserves_existing_inference_ledger(tmp_path):
    old_ledger = tmp_path / f"{AUTHORIZATION_ID}.inference.json"
    old_ledger.write_text('{"preserve": "historical"}')
    old_contents = old_ledger.read_bytes()
    ledger = _ledger(tmp_path)

    reservation = ledger.reserve_run("investigation-run-0001", upper_bounds=_bounds(luna=16))
    repeated = ledger.reserve_run("investigation-run-0001", upper_bounds=_bounds(luna=16))

    assert reservation.status == "reserved"
    assert reservation.newly_reserved is True
    assert reservation.dispatch_permitted is True
    assert repeated.status == "reserved"
    assert repeated.newly_reserved is False
    assert repeated.dispatch_permitted is False
    assert ledger.snapshot().outstanding["luna"] == 16
    assert ledger.snapshot().remaining["luna"] == 44
    assert old_ledger.read_bytes() == old_contents

    with pytest.raises(CampaignLedgerConflict):
        ledger.reserve_run("investigation-run-0001", upper_bounds=_bounds(luna=15))


def test_simultaneous_run_reservations_cannot_exceed_campaign_cap(tmp_path):
    ledger = _ledger(tmp_path)

    def reserve(index):
        try:
            return ledger.reserve_run(
                f"investigation-run-{index:04d}", upper_bounds=_bounds(luna=16)
            )
        except CampaignLimitExceeded:
            return None

    with ThreadPoolExecutor(max_workers=5) as pool:
        outcomes = list(pool.map(reserve, range(5)))

    assert sum(item is not None for item in outcomes) == 3
    assert ledger.snapshot().outstanding["luna"] == 48
    assert ledger.snapshot().remaining["luna"] == 12


def test_terminal_usage_releases_unused_slice_once(tmp_path):
    ledger = _ledger(tmp_path)
    bounds = _bounds(luna=16, parallel=15, direct_http=24)
    ledger.reserve_run("investigation-run-0002", upper_bounds=bounds)
    receipt = CampaignTerminalReceipt(
        run_id="investigation-run-0002",
        status="completed",
        actuals=_bounds(luna=4, parallel=12, direct_http=9),
    )

    snapshot = ledger.settle_run(receipt)
    repeated = ledger.settle_run(receipt)

    assert snapshot == repeated
    assert snapshot.consumed == _bounds(luna=4, parallel=12, direct_http=9)
    assert snapshot.outstanding == ZERO
    assert snapshot.remaining["luna"] == 56
    assert snapshot.remaining["parallel"] == 48
    assert snapshot.remaining["direct_http"] == 91
    with pytest.raises(CampaignLedgerConflict):
        ledger.settle_run(
            CampaignTerminalReceipt(
                run_id="investigation-run-0002",
                status="completed",
                actuals=_bounds(luna=5, parallel=12, direct_http=9),
            )
        )


def test_missing_or_invalid_usage_receipt_charges_full_slice(tmp_path):
    ledger = _ledger(tmp_path)
    bounds = _bounds(luna=16, parallel=15, public_extract=10, direct_http=24)
    ledger.reserve_run("investigation-run-0003", upper_bounds=bounds)
    snapshot = ledger.settle_run(
        CampaignTerminalReceipt(run_id="investigation-run-0003", status="failed")
    )
    assert snapshot.consumed == bounds
    assert snapshot.remaining == {
        "luna": 44,
        "parallel": 45,
        "public_extract": 10,
        "direct_http": 76,
    }


def test_proven_pre_dispatch_setup_failure_releases_reserved_slice(tmp_path):
    ledger = _ledger(tmp_path)
    bounds = _bounds(luna=16, parallel=15, direct_http=24)
    ledger.reserve_run("investigation-run-0004", upper_bounds=bounds)

    snapshot = ledger.settle_run(
        CampaignTerminalReceipt(
            run_id="investigation-run-0004",
            status="failed_setup",
            no_dispatch_proven=True,
        )
    )

    assert snapshot.consumed == ZERO
    assert snapshot.outstanding == ZERO
    assert snapshot.remaining == RESOURCE_LIMITS


def test_invalid_receipt_cannot_release_a_reservation(tmp_path):
    ledger = _ledger(tmp_path)
    ledger.reserve_run("investigation-run-0005", upper_bounds=_bounds(luna=16))

    with pytest.raises(ValueError):
        ledger.settle_run(
            CampaignTerminalReceipt(
                run_id="investigation-run-0005",
                status="failed",
                actuals={"luna": 0},
            )
        )
    with pytest.raises(ValueError):
        ledger.settle_run(
            CampaignTerminalReceipt(
                run_id="investigation-run-0005",
                status="completed",
                no_dispatch_proven=True,
            )
        )
    with pytest.raises(CampaignLedgerConflict):
        ledger.settle_run(
            CampaignTerminalReceipt(
                run_id="investigation-run-0005",
                status="completed",
                actuals=_bounds(luna=17),
            )
        )
    assert ledger.snapshot().outstanding["luna"] == 16


def test_corrupt_or_symlink_ledger_fails_closed(tmp_path):
    path = (tmp_path / f"{AUTHORIZATION_ID}.campaign.json").absolute()
    ledger = CampaignBudgetLedger(path, authorization_id=AUTHORIZATION_ID)
    ledger.reserve_run("investigation-run-0006", upper_bounds=_bounds(luna=1))
    path.write_text("not json")
    with pytest.raises(CampaignLedgerError):
        ledger.snapshot()

    path.unlink()
    target = tmp_path / "outside.json"
    target.write_text(json.dumps({"runs": {}}))
    path.symlink_to(target)
    with pytest.raises(CampaignLedgerError):
        ledger.snapshot()


def test_custom_authorization_limits_are_persisted_and_reused(tmp_path):
    campaign_id = "scientra-nov30-expanded-v2"
    path = (tmp_path / f"{campaign_id}.campaign.json").absolute()
    ledger = CampaignBudgetLedger(path, authorization_id=campaign_id, limits=FRESH_CAMPAIGN_LIMITS)
    reservation = ledger.reserve_run(
        "investigation-expanded-0001",
        upper_bounds=_fresh_bounds(luna=100, public_search=150, public_extract=60, direct_http=250),
    )

    assert reservation.dispatch_permitted is True
    persisted = json.loads(path.read_text())
    assert persisted["authorization_id"] == campaign_id
    assert persisted["limits"] == FRESH_CAMPAIGN_LIMITS
    assert (
        CampaignBudgetLedger(path, authorization_id=campaign_id, limits=FRESH_CAMPAIGN_LIMITS)
        .snapshot()
        .remaining
        == _fresh_bounds()
    )

    with pytest.raises(CampaignLedgerError):
        CampaignBudgetLedger(path, authorization_id=campaign_id).snapshot()
    with pytest.raises(CampaignLedgerError):
        CampaignBudgetLedger(
            path,
            authorization_id=campaign_id,
            limits={**FRESH_CAMPAIGN_LIMITS, "luna": 99},
        ).snapshot()


def test_custom_limits_do_not_mutate_v1_defaults_or_old_authorization(tmp_path):
    legacy = _ledger(tmp_path)
    legacy.reserve_run("investigation-legacy-0001", upper_bounds=_bounds(luna=1))
    legacy_before = legacy.path.read_bytes()

    expanded = _ledger(
        tmp_path,
        limits=FRESH_CAMPAIGN_LIMITS,
        authorization_id="scientra-nov30-expanded-v2",
    )
    expanded.reserve_run("investigation-expanded-0002", upper_bounds=_fresh_bounds(luna=100))

    assert RESOURCE_LIMITS == {
        "luna": 60,
        "parallel": 60,
        "public_extract": 20,
        "direct_http": 100,
    }
    assert legacy.path.read_bytes() == legacy_before
    assert legacy.snapshot().limits == RESOURCE_LIMITS
    assert expanded.snapshot().limits == FRESH_CAMPAIGN_LIMITS


@pytest.mark.parametrize(
    "raw",
    [
        "not-json",
        "[]",
        '{"luna":100,"luna":101,"parallel":150,"public_extract":60,"direct_http":250}',
        '{"luna":true,"parallel":150,"public_extract":60,"direct_http":250}',
        '{"luna":100,"parallel":150,"public_extract":60}',
        '{"luna":101,"public_search":150,"public_extract":60,"direct_http":250}',
        '{"luna":100,"public_search":151,"public_extract":60,"direct_http":250}',
        '{"luna":100,"public_search":150,"public_extract":61,"direct_http":250}',
        '{"luna":100,"public_search":150,"public_extract":60,"direct_http":251}',
        '{"luna":60,"parallel":61,"public_extract":20,"direct_http":100}',
    ],
)
def test_campaign_limits_environment_parser_rejects_invalid_configuration(raw):
    with pytest.raises(ValueError, match="campaign limits configuration is invalid"):
        parse_campaign_limits(raw)


def test_campaign_limits_environment_parser_accepts_explicit_valid_configuration():
    raw = json.dumps(FRESH_CAMPAIGN_LIMITS)
    assert parse_campaign_limits(raw) == FRESH_CAMPAIGN_LIMITS
    assert parse_campaign_limits(json.dumps(RESOURCE_LIMITS)) == RESOURCE_LIMITS


def test_workflow_campaign_uses_validated_environment_limits(tmp_path, monkeypatch):
    from app.workflow_operations import (
        CAMPAIGN_ID_ENV,
        CAMPAIGN_LEDGER_ENV,
        CAMPAIGN_LIMITS_ENV,
        _campaign,
    )

    campaign_id = "scientra-nov30-expanded-v2"
    path = (tmp_path / f"{campaign_id}.campaign.json").absolute()
    assert not path.exists()
    monkeypatch.setenv(CAMPAIGN_ID_ENV, campaign_id)
    monkeypatch.setenv(CAMPAIGN_LEDGER_ENV, str(path))
    monkeypatch.setenv(CAMPAIGN_LIMITS_ENV, json.dumps(FRESH_CAMPAIGN_LIMITS))

    campaign = _campaign()
    campaign.reserve_run("investigation-expanded-0003", upper_bounds=_fresh_bounds())
    assert campaign.snapshot().limits == FRESH_CAMPAIGN_LIMITS
    assert path.stat().st_mode & 0o777 == 0o600

    monkeypatch.setenv(CAMPAIGN_LIMITS_ENV, "not-json")
    from app.workflow_execution import MissingAuthorization

    with pytest.raises(MissingAuthorization, match="limits are invalid"):
        _campaign()


def test_provider_search_can_be_disabled_while_openalex_uses_shared_cap(tmp_path):
    from app.cp5.evidence import Journal
    from app.discovery.models import ProviderResponse, SearchHit
    from app.research_harness.web import Limits, WebResearch

    class Provider:
        name = "offline-provider"
        mode = "synthetic_offline"

        def __init__(self):
            self.calls = []

        def search(self, query, limit):
            self.calls.append((query, limit))
            return {"success": True, "data": {"web": []}}

        def extract(self, url):
            raise AssertionError("provider extraction must not be called")

    provider = Provider()
    journal = Journal(tmp_path / "provider-disabled")
    web = WebResearch(
        provider,
        journal,
        Limits(search=5, extract=0),
        provider_search_limit=0,
        openalex_search=lambda _request: ProviderResponse(
            provider="openalex",
            request_fingerprint="fixture",
            status_code=200,
            hits=(SearchHit(url="https://example.org/paper", title="Fixture paper"),),
        ),
        openalex_limit=5,
    )

    assert web.search("synthetic science topic")["status"] == "search_budget_or_provider_stopped"
    assert provider.calls == []
    assert web.search_openalex("synthetic science topic")["status"] == "ok"
    web.discovered.add("https://example.org/paper")
    assert web.fetch("https://example.org/paper", route="provider")["status"] == (
        "extract_budget_or_provider_stopped"
    )
    assert provider.calls == []
    assert web.summary()["search_attempts"] == 0
    assert web.summary()["openalex_search_attempts"] == 1
    assert web.summary()["provider_search_remaining"] == 0


def test_provider_neutral_campaign_settles_openalex_in_public_search_total(tmp_path):
    from app.workflow_operations import settle_campaign_research

    campaign_id = "scientra-nov30-expanded-v2"
    campaign = _ledger(
        tmp_path,
        limits=FRESH_CAMPAIGN_LIMITS,
        authorization_id=campaign_id,
    )
    campaign.reserve_run(
        "investigation-openalex-0001",
        upper_bounds=_fresh_bounds(luna=10, public_search=10),
    )

    settle_campaign_research(
        campaign,
        "investigation-openalex-0001",
        {
            "status": "completed",
            "model_usage": {"run_wide_budget": {"total_attempts_used": 3}},
            "web_usage": {
                "search_attempts": 0,
                "openalex_search_attempts": 4,
                "extract_url_attempts": 0,
                "direct_http_attempts": 0,
            },
        },
    )

    snapshot = campaign.snapshot()
    assert snapshot.consumed == _fresh_bounds(luna=3, public_search=4)
    assert snapshot.remaining["public_search"] == 146


def test_provider_neutral_campaign_settles_each_search_attempt_once(tmp_path):
    from app.workflow_operations import settle_campaign_research

    campaign_id = "scientra-nov30-expanded-v2"
    campaign = _ledger(
        tmp_path,
        limits=FRESH_CAMPAIGN_LIMITS,
        authorization_id=campaign_id,
    )
    campaign.reserve_run(
        "investigation-combined-search-0001",
        upper_bounds=_fresh_bounds(luna=10, public_search=8),
    )

    settle_campaign_research(
        campaign,
        "investigation-combined-search-0001",
        {
            "status": "completed",
            "model_usage": {"run_wide_budget": {"total_attempts_used": 3}},
            "web_usage": {
                "search_attempts": 2,
                "openalex_search_attempts": 3,
                "extract_url_attempts": 0,
                "direct_http_attempts": 0,
            },
        },
    )

    snapshot = campaign.snapshot()
    assert snapshot.consumed == _fresh_bounds(luna=3, public_search=5)
    assert snapshot.remaining["public_search"] == 145


def test_openalex_retry_attempts_are_shared_and_settled_once(tmp_path):
    from app.cp5.evidence import Journal
    from app.discovery.budget import SharedSearchBudget
    from app.discovery.providers import HTTPResult, OpenAlexClient
    from app.research_harness.web import Limits, WebResearch
    from app.workflow_operations import settle_campaign_research

    class Provider:
        name = "parallel"
        mode = "synthetic_offline"

        def __init__(self):
            self.calls = []

        def search(self, query, limit):
            self.calls.append((query, limit))
            return {"success": True, "data": {"web": []}}

        def extract(self, url):
            raise AssertionError("provider extraction is not authorized")

    class RetryTransport:
        def __init__(self):
            self.responses = [
                HTTPResult(429, {"reason": "requests_per_second", "retryAfter": 0.1}, {}),
                HTTPResult(200, {"results": []}, {}),
            ]
            self.calls = 0

        def __call__(self, method, url, *, headers, body, timeout):
            assert method == "GET"
            self.calls += 1
            return self.responses.pop(0)

    budget = SharedSearchBudget(3, openalex_limit=2, provider_limit=1)
    transport = RetryTransport()
    alex = OpenAlexClient(
        budget=budget,
        transport=transport,
        max_retries=1,
        sleep=lambda _delay: None,
    )
    provider = Provider()
    web = WebResearch(
        provider,
        Journal(tmp_path / "openalex-retry-run"),
        Limits(search=3, extract=0),
        openalex_search=alex.search_works,
        openalex_limit=2,
        search_attempt_budget=budget,
        provider_search_limit=1,
    )

    assert web.search("parallel synthetic research topic")["status"] == "ok"
    assert web.search_openalex("OpenAlex synthetic research topic")["status"] == "ok"
    assert web.search_openalex("another OpenAlex synthetic research topic")["status"] == (
        "openalex_budget_or_provider_stopped"
    )
    usage = web.summary()
    assert transport.calls == 2
    assert len(provider.calls) == 1
    assert usage["search_attempts"] == 1
    assert usage["openalex_search_attempts"] == 2
    assert usage["web_attempts"] == 3
    assert usage["search_remaining"] == 0

    campaign = _ledger(
        tmp_path,
        limits=FRESH_CAMPAIGN_LIMITS,
        authorization_id="scientra-nov30-expanded-v2",
    )
    campaign.reserve_run(
        "investigation-openalex-retry-0001",
        upper_bounds=_fresh_bounds(luna=10, public_search=3),
    )
    settle_campaign_research(
        campaign,
        "investigation-openalex-retry-0001",
        {
            "status": "completed",
            "model_usage": {"run_wide_budget": {"total_attempts_used": 0}},
            "web_usage": usage,
        },
    )
    assert campaign.snapshot().consumed == _fresh_bounds(public_search=3)


def _authorized_campaign_fixture(
    tmp_path,
    monkeypatch,
    *,
    max_openalex_searches=0,
    provider="parallel",
    document_id="a" * 64,
):
    from datetime import UTC, datetime, timedelta

    from app.workflow_execution import (
        AUTHORIZATION_ENV,
        InvestigationGrant,
        InvestigationRequest,
    )
    from app.workflow_operations import (
        CAMPAIGN_ID_ENV,
        CAMPAIGN_LEDGER_ENV,
        LiveWorkflowOperations,
    )

    request = InvestigationRequest(document_ids=(document_id,))
    hermes_root = tmp_path / "hermes"
    hermes_root.mkdir(exist_ok=True)
    grant_path = tmp_path / f"{request.run_id}.authorization.json"
    grant = InvestigationGrant(
        run_id=request.run_id,
        authorization_id="scientra-recovery-test",
        expires_at=datetime.now(UTC) + timedelta(hours=1),
        provider=provider,
        hermes_root=str(hermes_root),
        max_interpretation_attempts=4,
        max_provider_extracts=0,
        max_openalex_searches=max_openalex_searches,
        public_documents_only=True,
        public_source_access=True,
    )
    grant_path.write_text(grant.model_dump_json())
    grant_path.chmod(0o600)
    campaign_id = "scientra-recovery-campaign"
    campaign_path = tmp_path / f"{campaign_id}.campaign.json"
    monkeypatch.setenv(AUTHORIZATION_ENV, str(grant_path))
    monkeypatch.setenv(CAMPAIGN_ID_ENV, campaign_id)
    monkeypatch.setenv(CAMPAIGN_LEDGER_ENV, str(campaign_path))
    monkeypatch.delenv("SCIENTRA_INVESTIGATION_CAMPAIGN_LIMITS", raising=False)

    operations = LiveWorkflowOperations(lambda _document_id: None)
    operations._graph_ready = lambda: True
    directory = tmp_path / request.run_id
    directory.mkdir()
    return request, grant, grant_path, campaign_path, operations, directory


def test_provider_neutral_campaign_reserves_one_shared_search_slice(tmp_path, monkeypatch):
    from app.workflow_campaign import CampaignBudgetLedger
    from app.workflow_operations import CAMPAIGN_LIMITS_ENV, _campaign_provider_search_limit

    (
        request,
        _grant,
        _grant_path,
        campaign_path,
        operations,
        directory,
    ) = _authorized_campaign_fixture(tmp_path, monkeypatch, max_openalex_searches=3)
    monkeypatch.setenv(CAMPAIGN_LIMITS_ENV, json.dumps(FRESH_CAMPAIGN_LIMITS))
    operations.authorize(request, directory)

    snapshot = CampaignBudgetLedger(
        campaign_path,
        authorization_id="scientra-recovery-campaign",
        limits=FRESH_CAMPAIGN_LIMITS,
    ).snapshot()
    assert snapshot.outstanding["public_search"] == request.limits.max_searches
    assert "parallel" not in snapshot.outstanding
    assert (
        _campaign_provider_search_limit(
            request.limits.max_searches,
            3,
            provider_neutral=True,
        )
        == request.limits.max_searches - 3
    )
    assert (
        _campaign_provider_search_limit(
            request.limits.max_searches,
            0,
            provider_neutral=False,
        )
        is None
    )


def test_provider_neutral_campaign_rejects_paid_provider_route(tmp_path, monkeypatch):
    from app.workflow_execution import MissingAuthorization
    from app.workflow_operations import CAMPAIGN_LIMITS_ENV

    request, _grant, _grant_path, _campaign_path, operations, directory = (
        _authorized_campaign_fixture(tmp_path, monkeypatch, provider="exa")
    )
    monkeypatch.setenv(CAMPAIGN_LIMITS_ENV, json.dumps(FRESH_CAMPAIGN_LIMITS))

    with pytest.raises(MissingAuthorization, match="Parallel public search only"):
        operations.authorize(request, directory)


def test_new_campaign_reservation_releases_on_verified_pre_dispatch_failure(tmp_path, monkeypatch):
    from app.workflow_campaign import CampaignBudgetLedger

    request, _grant, _grant_path, campaign_path, operations, directory = (
        _authorized_campaign_fixture(tmp_path, monkeypatch)
    )
    approval = operations.authorize(request, directory)
    assert campaign_path.exists()
    assert campaign_path.stat().st_mode & 0o777 == 0o600

    assert (
        operations.release_pre_dispatch_campaign_reservation(request, approval, directory) is True
    )
    snapshot = CampaignBudgetLedger(
        campaign_path, authorization_id="scientra-recovery-campaign"
    ).snapshot()
    assert snapshot.consumed == ZERO
    assert snapshot.outstanding == ZERO


def test_new_campaign_reservation_is_released_when_authorization_binding_fails(
    tmp_path, monkeypatch
):
    from app.workflow_campaign import CampaignBudgetLedger
    from app.workflow_execution import MissingAuthorization

    request, _grant, _grant_path, campaign_path, operations, directory = (
        _authorized_campaign_fixture(tmp_path, monkeypatch)
    )
    (directory / "authorization.json").write_text('{"different": true}')

    with pytest.raises(MissingAuthorization, match="different grant"):
        operations.authorize(request, directory)

    snapshot = CampaignBudgetLedger(
        campaign_path, authorization_id="scientra-recovery-campaign"
    ).snapshot()
    assert snapshot.consumed == ZERO
    assert snapshot.outstanding == ZERO


def test_existing_same_run_reservation_with_interpretation_usage_is_not_released(
    tmp_path, monkeypatch
):
    from app.workflow_campaign import CampaignBudgetLedger

    request, _grant, _grant_path, campaign_path, operations, directory = (
        _authorized_campaign_fixture(tmp_path, monkeypatch)
    )
    first_approval = operations.authorize(request, directory)
    budget = operations._budget(request, first_approval)
    budget.reserve()
    operations.forget_pre_dispatch_campaign_reservation(request.run_id)

    repeated_approval = operations.authorize(request, directory)
    assert (
        operations.release_pre_dispatch_campaign_reservation(request, repeated_approval, directory)
        is False
    )
    snapshot = CampaignBudgetLedger(
        campaign_path, authorization_id="scientra-recovery-campaign"
    ).snapshot()
    assert snapshot.outstanding["luna"] == request.limits.max_model_attempts
    assert snapshot.consumed == ZERO


def test_distinct_runs_under_one_campaign_use_independent_budgets_and_dispatch_markers(
    tmp_path, monkeypatch
):
    from app.appserver_chat import DurableInferenceBudget
    from app.workflow_campaign import CampaignBudgetLedger
    from app.workflow_operations import (
        _claim_research_dispatch,
        _has_research_dispatch_marker,
        _run_inference_ledger_path,
        _run_research_dispatch_path,
    )

    first = _authorized_campaign_fixture(tmp_path, monkeypatch)
    first_request, first_grant, first_grant_path, campaign_path, first_operations, first_dir = first
    first_approval = first_operations.authorize(first_request, first_dir)

    legacy_ledger = first_grant_path.parent / f"{first_grant.authorization_id}.inference.json"
    historical_foreign_budget = DurableInferenceBudget(
        legacy_ledger,
        maximum_attempts=first_request.limits.max_model_attempts,
        budget_id=f"{first_grant.authorization_id}:{'0' * 32}",
    )
    historical_foreign_budget.reserve()
    legacy_bytes = legacy_ledger.read_bytes()
    first_budget = first_operations._budget(first_request, first_approval)
    assert first_budget.path == _run_inference_ledger_path(
        first_request, first_grant, first_grant_path
    )
    first_budget.reserve()

    second = _authorized_campaign_fixture(tmp_path, monkeypatch, document_id="b" * 64)
    (
        second_request,
        _second_grant,
        second_grant_path,
        second_campaign_path,
        second_operations,
        second_dir,
    ) = second
    assert second_campaign_path == campaign_path
    assert second_request.run_id != first_request.run_id
    second_approval = second_operations.authorize(second_request, second_dir)
    second_budget = second_operations._budget(second_request, second_approval)
    assert first_budget.path != second_budget.path
    second_budget.reserve()
    assert first_budget.summary()["total_attempts_used"] == 1
    assert second_budget.summary()["total_attempts_used"] == 1

    legacy_marker = first_grant_path.parent / f"{first_grant.authorization_id}.research-dispatch"
    legacy_marker.write_text(first_request.run_id + "\n")
    legacy_marker.chmod(0o600)
    assert _has_research_dispatch_marker(first_request, first_grant, first_grant_path) is True
    assert _has_research_dispatch_marker(second_request, _second_grant, second_grant_path) is False
    legacy_marker.unlink()

    first_marker = _claim_research_dispatch(first_request, first_grant, first_grant_path)
    second_marker = _claim_research_dispatch(second_request, _second_grant, second_grant_path)
    assert first_marker == _run_research_dispatch_path(first_request, first_grant_path)
    assert second_marker == _run_research_dispatch_path(second_request, second_grant_path)
    assert first_marker != second_marker
    assert first_marker.read_text() == first_request.run_id + "\n"
    assert second_marker.read_text() == second_request.run_id + "\n"
    with pytest.raises(FileExistsError):
        _claim_research_dispatch(first_request, first_grant, first_grant_path)

    assert legacy_ledger.read_bytes() == legacy_bytes
    snapshot = CampaignBudgetLedger(
        campaign_path, authorization_id="scientra-recovery-campaign"
    ).snapshot()
    assert snapshot.outstanding["luna"] == (
        first_request.limits.max_model_attempts + second_request.limits.max_model_attempts
    )


def test_same_run_reuses_matching_legacy_inference_attempts(tmp_path, monkeypatch):
    from app.appserver_chat import AppServerError, DurableInferenceBudget

    request, grant, grant_path, _campaign_path, operations, directory = (
        _authorized_campaign_fixture(tmp_path, monkeypatch)
    )
    approval = operations.authorize(request, directory)
    legacy_ledger = grant_path.parent / f"{grant.authorization_id}.inference.json"
    historical_budget = DurableInferenceBudget(
        legacy_ledger,
        maximum_attempts=request.limits.max_model_attempts,
        budget_id=f"{grant.authorization_id}:{request.run_id[-32:]}",
    )
    for _ in range(request.limits.max_model_attempts):
        historical_budget.reserve()

    recovered_budget = operations._budget(request, approval)
    assert recovered_budget.path == legacy_ledger
    assert recovered_budget.summary()["total_attempts_used"] == request.limits.max_model_attempts
    with pytest.raises(AppServerError, match="limit reached"):
        recovered_budget.reserve()
    assert not (grant_path.parent / f"{request.run_id}.inference.json").exists()


def test_cancelled_assignment_settles_exact_bound_luna_attempts(tmp_path, monkeypatch):
    from app.appserver_chat import DurableInferenceBudget
    from app.workflow_campaign import CampaignBudgetLedger

    request, grant, grant_path, campaign_path, operations, directory = _authorized_campaign_fixture(
        tmp_path, monkeypatch
    )
    operations.authorize(request, directory)
    interpretation_path = directory / "interpretation.json"
    interpretation_path.write_text(json.dumps({"assignments": [{"product_family": "Fixture"}]}))
    interpretation_path.chmod(0o600)
    budget = DurableInferenceBudget(
        grant_path.parent / f"{request.run_id}.inference.json",
        maximum_attempts=request.limits.max_model_attempts,
        budget_id=f"{grant.authorization_id}:{request.run_id[-32:]}",
    )
    for _ in range(3):
        budget.reserve()

    assert operations.cancel_unstarted_research(request, directory) is True

    snapshot = CampaignBudgetLedger(
        campaign_path, authorization_id="scientra-recovery-campaign"
    ).snapshot()
    assert snapshot.consumed == _bounds(luna=3)
    assert snapshot.outstanding == ZERO


def test_failed_pre_dispatch_interpretation_settles_exact_bound_luna_attempts(
    tmp_path, monkeypatch
):
    from app.appserver_chat import DurableInferenceBudget
    from app.workflow_campaign import CampaignBudgetLedger

    request, grant, grant_path, campaign_path, operations, directory = _authorized_campaign_fixture(
        tmp_path, monkeypatch
    )
    operations.authorize(request, directory)
    state_path = directory / "state.json"
    state_path.write_text(
        json.dumps(
            {
                "run_id": request.run_id,
                "status": "failed",
                "pending_step": "interpret",
                "interpretation_started": True,
                "research_started": False,
                "failure_type": "ProductInterpretationError",
            }
        )
    )
    state_path.chmod(0o600)
    budget = DurableInferenceBudget(
        grant_path.parent / f"{request.run_id}.inference.json",
        maximum_attempts=request.limits.max_model_attempts,
        budget_id=f"{grant.authorization_id}:{request.run_id[-32:]}",
    )
    budget.reserve()

    assert operations.cancel_unstarted_research(request, directory) is True

    snapshot = CampaignBudgetLedger(
        campaign_path, authorization_id="scientra-recovery-campaign"
    ).snapshot()
    assert snapshot.consumed == _bounds(luna=1)
    assert snapshot.outstanding == ZERO


def test_failed_pre_dispatch_interpretation_requires_verified_failure_state(tmp_path, monkeypatch):
    from app.workflow_campaign import CampaignBudgetLedger

    request, _grant, _grant_path, campaign_path, operations, directory = (
        _authorized_campaign_fixture(tmp_path, monkeypatch)
    )
    operations.authorize(request, directory)
    (directory / "state.json").write_text(
        json.dumps(
            {
                "run_id": request.run_id,
                "status": "failed",
                "pending_step": "interpret",
                "interpretation_started": True,
                "research_started": False,
                "failure_type": "UnexpectedError",
            }
        )
    )
    (directory / "state.json").chmod(0o600)

    assert operations.cancel_unstarted_research(request, directory) is False

    snapshot = CampaignBudgetLedger(
        campaign_path, authorization_id="scientra-recovery-campaign"
    ).snapshot()
    assert snapshot.consumed == ZERO
    assert snapshot.outstanding["luna"] == request.limits.max_model_attempts


def test_blocked_empty_interpretation_settles_exact_bound_luna_attempts(tmp_path, monkeypatch):
    from app.appserver_chat import DurableInferenceBudget
    from app.workflow_campaign import CampaignBudgetLedger

    request, grant, grant_path, campaign_path, operations, directory = _authorized_campaign_fixture(
        tmp_path, monkeypatch
    )
    operations.authorize(request, directory)
    state_path = directory / "state.json"
    state_path.write_text(
        json.dumps(
            {
                "run_id": request.run_id,
                "status": "blocked",
                "pending_step": "interpret",
                "interpretation_started": True,
                "research_started": False,
            }
        )
    )
    state_path.chmod(0o600)
    interpretation_path = directory / "interpretation.json"
    interpretation_path.write_text(json.dumps({"assignments": []}))
    interpretation_path.chmod(0o600)
    budget = DurableInferenceBudget(
        grant_path.parent / f"{request.run_id}.inference.json",
        maximum_attempts=request.limits.max_model_attempts,
        budget_id=f"{grant.authorization_id}:{request.run_id[-32:]}",
    )
    budget.reserve()

    assert operations.cancel_unstarted_research(request, directory) is True

    snapshot = CampaignBudgetLedger(
        campaign_path, authorization_id="scientra-recovery-campaign"
    ).snapshot()
    assert snapshot.consumed == _bounds(luna=1)
    assert snapshot.outstanding == ZERO


def test_unstarted_assignment_cancellation_keeps_reservation_when_ledger_is_missing(
    tmp_path, monkeypatch
):
    from app.workflow_campaign import CampaignBudgetLedger

    request, _grant, _grant_path, campaign_path, operations, directory = (
        _authorized_campaign_fixture(tmp_path, monkeypatch)
    )
    operations.authorize(request, directory)
    interpretation_path = directory / "interpretation.json"
    interpretation_path.write_text(json.dumps({"assignments": [{"product_family": "Fixture"}]}))
    interpretation_path.chmod(0o600)

    assert operations.cancel_unstarted_research(request, directory) is False

    snapshot = CampaignBudgetLedger(
        campaign_path, authorization_id="scientra-recovery-campaign"
    ).snapshot()
    assert snapshot.consumed == ZERO
    assert snapshot.outstanding["luna"] == request.limits.max_model_attempts


def test_unstarted_assignment_cancellation_rejects_research_dispatch_marker(tmp_path, monkeypatch):
    from app.appserver_chat import DurableInferenceBudget
    from app.workflow_campaign import CampaignBudgetLedger

    request, grant, grant_path, campaign_path, operations, directory = _authorized_campaign_fixture(
        tmp_path, monkeypatch
    )
    operations.authorize(request, directory)
    interpretation_path = directory / "interpretation.json"
    interpretation_path.write_text(json.dumps({"assignments": [{"product_family": "Fixture"}]}))
    interpretation_path.chmod(0o600)
    DurableInferenceBudget(
        grant_path.parent / f"{request.run_id}.inference.json",
        maximum_attempts=request.limits.max_model_attempts,
        budget_id=f"{grant.authorization_id}:{request.run_id[-32:]}",
    )
    (grant_path.parent / f"{request.run_id}.research-dispatch").write_text(request.run_id)

    assert operations.cancel_unstarted_research(request, directory) is False

    snapshot = CampaignBudgetLedger(
        campaign_path, authorization_id="scientra-recovery-campaign"
    ).snapshot()
    assert snapshot.consumed == ZERO
    assert snapshot.outstanding["luna"] == request.limits.max_model_attempts
