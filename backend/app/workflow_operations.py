"""Connect an authorized local workflow to brochure interpretation, research and PostgreSQL."""

from __future__ import annotations

import json
import os
import re
import stat
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from threading import Lock
from typing import TYPE_CHECKING, Any

import psycopg

from app.appserver_chat import CodexAppServerChatModel, DurableInferenceBudget
from app.config import Settings
from app.cp5.evidence import Journal
from app.foundation_activation.documents import DocumentExtraction
from app.product_intelligence.assignment import ProductResearchAssignment
from app.product_intelligence.interpretation import interpret_product_documents
from app.workflow_execution import (
    AUTHORIZATION_ENV,
    InvestigationGrant,
    InvestigationRequest,
    JobCancelled,
    MissingAuthorization,
    Progress,
    _read,
    _write,
)

if TYPE_CHECKING:
    from app.workflow_campaign import CampaignBudgetLedger

DocumentLoader = Callable[[str], tuple[DocumentExtraction, datetime]]
MAX_JOURNAL_BYTES = 60_000_000
CAMPAIGN_LEDGER_ENV = "SCIENTRA_INVESTIGATION_CAMPAIGN_LEDGER"
CAMPAIGN_ID_ENV = "SCIENTRA_INVESTIGATION_CAMPAIGN_ID"
CAMPAIGN_LIMITS_ENV = "SCIENTRA_INVESTIGATION_CAMPAIGN_LIMITS"
SOURCE_DENIALS_ENV = "SCIENTRA_INVESTIGATION_SOURCE_DENIALS"
_RUN_ID = re.compile(r"^investigation-[a-f0-9]{64}$")


def _run_inference_ledger_path(
    request: InvestigationRequest,
    grant: InvestigationGrant,
    grant_path: Path,
) -> Path:
    """Resolve this run's ledger, retaining matching historical attempt state."""
    run_id = request.run_id
    if not _RUN_ID.fullmatch(run_id) or grant.run_id != run_id:
        raise ValueError("invalid workflow run ID")
    run_ledger = grant_path.parent / f"{run_id}.inference.json"
    legacy_ledger = grant_path.parent / f"{grant.authorization_id}.inference.json"
    if legacy_ledger == run_ledger:
        return run_ledger

    try:
        metadata = legacy_ledger.lstat()
    except FileNotFoundError:
        return run_ledger
    except OSError:
        raise ValueError("legacy inference ledger cannot be inspected") from None
    if (
        not stat.S_ISREG(metadata.st_mode)
        or metadata.st_uid != os.getuid()
        or metadata.st_mode & 0o077
        or metadata.st_size > 1_000_000
    ):
        raise ValueError("legacy inference ledger is not a private regular file")
    try:
        fd = os.open(legacy_ledger, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        with os.fdopen(fd, "rb") as stream:
            raw = stream.read(1_000_001)
        legacy_state = json.loads(raw.decode("utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError):
        raise ValueError("legacy inference ledger is unreadable") from None
    if not isinstance(legacy_state, dict) or not isinstance(legacy_state.get("budget_id"), str):
        raise ValueError("legacy inference ledger has no run binding")

    expected_budget_id = f"{grant.authorization_id}:{request.run_id[-32:]}"
    if legacy_state["budget_id"] != expected_budget_id:
        return run_ledger
    if run_ledger.exists() or run_ledger.is_symlink():
        raise ValueError("matching legacy and run-bound inference ledgers conflict")
    return legacy_ledger


def _run_research_dispatch_path(request: InvestigationRequest, grant_path: Path) -> Path:
    """Return the exclusive research-dispatch marker bound to this workflow run."""
    run_id = request.run_id
    if not _RUN_ID.fullmatch(run_id):
        raise ValueError("invalid workflow run ID")
    return grant_path.parent / f"{run_id}.research-dispatch"


def _claim_research_dispatch(
    request: InvestigationRequest,
    grant: InvestigationGrant,
    grant_path: Path,
) -> Path:
    """Create this run's durable dispatch marker, rejecting duplicate dispatch."""
    if _has_research_dispatch_marker(request, grant, grant_path):
        raise FileExistsError("research dispatch was already claimed")
    claim = _run_research_dispatch_path(request, grant_path)
    fd = os.open(claim, os.O_CREAT | os.O_EXCL | os.O_WRONLY | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, "w") as stream:
        stream.write(request.run_id + "\n")
        stream.flush()
        os.fsync(stream.fileno())
    parent = os.open(claim.parent, os.O_RDONLY)
    try:
        os.fsync(parent)
    finally:
        os.close(parent)
    return claim


def _has_research_dispatch_marker(
    request: InvestigationRequest,
    grant: InvestigationGrant,
    grant_path: Path,
) -> bool:
    """Check this run's marker and safely recognize an old campaign marker."""
    if grant.run_id != request.run_id:
        raise ValueError("grant is not bound to this workflow run")
    marker = _run_research_dispatch_path(request, grant_path)
    if marker.exists() or marker.is_symlink():
        return True

    legacy_marker = grant_path.parent / f"{grant.authorization_id}.research-dispatch"
    if legacy_marker == marker:
        return False
    try:
        metadata = legacy_marker.lstat()
    except FileNotFoundError:
        return False
    except OSError:
        return True
    if (
        not stat.S_ISREG(metadata.st_mode)
        or metadata.st_uid != os.getuid()
        or metadata.st_mode & 0o077
        or metadata.st_size > 256
    ):
        return True
    try:
        fd = os.open(legacy_marker, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        with os.fdopen(fd, "rb") as stream:
            raw = stream.read(257)
        stored_run_id = raw.decode("ascii").strip()
    except (OSError, UnicodeDecodeError):
        return True
    if not _RUN_ID.fullmatch(stored_run_id):
        return True
    return stored_run_id == request.run_id


def _campaign() -> CampaignBudgetLedger | None:
    ledger_path = os.environ.get(CAMPAIGN_LEDGER_ENV)
    campaign_id = os.environ.get(CAMPAIGN_ID_ENV)
    if ledger_path is None and campaign_id is None:
        return None
    if not ledger_path or not campaign_id or not Path(ledger_path).is_absolute():
        raise MissingAuthorization("The cumulative research budget is not configured.")
    from app.workflow_campaign import CampaignBudgetLedger, parse_campaign_limits

    raw_limits = os.environ.get(CAMPAIGN_LIMITS_ENV)
    try:
        limits = parse_campaign_limits(raw_limits) if raw_limits is not None else None
    except ValueError:
        raise MissingAuthorization("The cumulative research limits are invalid.") from None

    path = Path(ledger_path)
    if path.exists() and (not path.is_file() or path.is_symlink()):
        raise MissingAuthorization("The cumulative research ledger is unavailable.")
    return CampaignBudgetLedger(path, authorization_id=campaign_id, limits=limits)


def _source_denials() -> tuple[str, ...]:
    path = os.environ.get(SOURCE_DENIALS_ENV)
    if path is None:
        return ()
    rows = _read(Path(path), maximum=512_000).get("urls")
    if not isinstance(rows, list) or any(not isinstance(url, str) for url in rows):
        raise ValueError("Invalid source restriction register.")
    return tuple(rows)


def _campaign_provider_search_limit(
    max_searches: int, max_openalex_searches: int, *, provider_neutral: bool
) -> int | None:
    """Allocate one run's shared search cap between provider search and OpenAlex."""
    return max_searches - max_openalex_searches if provider_neutral else None


def settle_campaign_research(
    campaign: CampaignBudgetLedger, run_id: str, result: dict[str, Any]
) -> None:
    from app.workflow_campaign import CampaignTerminalReceipt

    model = result.get("model_usage") or {}
    web = result.get("web_usage") or {}
    search_attempts = web.get("search_attempts")
    openalex_attempts = web.get("openalex_search_attempts")
    if "public_search" in campaign.resource_names:
        public_search_attempts = (
            search_attempts + openalex_attempts
            if type(search_attempts) is int and type(openalex_attempts) is int
            else None
        )
        search_resource = ("public_search", public_search_attempts)
    else:
        search_resource = ("parallel", search_attempts)
    actuals = {
        "luna": (model.get("run_wide_budget") or {}).get("total_attempts_used"),
        search_resource[0]: search_resource[1],
        "public_extract": web.get("extract_url_attempts"),
        "direct_http": web.get("direct_http_attempts"),
    }
    # An unknown or incomplete report keeps the entire slice reserved.
    if not all(type(value) is int for value in actuals.values()) or (
        "public_search" not in campaign.resource_names and openalex_attempts != 0
    ):
        return
    match result.get("status"):
        case "cancelled":
            terminal = "cancelled"
        case "failed" | "blocked":
            terminal = "failed"
        case "completed" | "partial_supported" | "no_supported_leads":
            terminal = "completed"
        case _:
            return
    campaign.settle_run(CampaignTerminalReceipt(run_id=run_id, status=terminal, actuals=actuals))


class LiveWorkflowOperations:
    def __init__(self, load_document: DocumentLoader) -> None:
        self.load_document = load_document
        self._campaign_reservation_lock = Lock()
        self._new_campaign_reservations: dict[str, str] = {}

    def forget_pre_dispatch_campaign_reservation(self, run_id: str) -> None:
        with self._campaign_reservation_lock:
            self._new_campaign_reservations.pop(run_id, None)

    def release_pre_dispatch_campaign_reservation(
        self,
        request: InvestigationRequest,
        approval: tuple[InvestigationGrant, Path],
        directory: Path,
    ) -> bool:
        """Release only a reservation created by this stage if no model/tool could run."""
        with self._campaign_reservation_lock:
            campaign_id = self._new_campaign_reservations.pop(request.run_id, None)
        if campaign_id is None:
            return False
        grant, grant_path = approval
        try:
            campaign = _campaign()
            if campaign is None or campaign.authorization_id != campaign_id:
                return False
            if (
                _has_research_dispatch_marker(request, grant, grant_path)
                or (directory / "interpretation.json").exists()
                or (directory / "interpretation.json").is_symlink()
                or (directory / "journal" / "events.jsonl").exists()
                or (directory / "journal" / "events.jsonl").is_symlink()
                or (directory / "journal" / "result.json").exists()
                or (directory / "journal" / "result.json").is_symlink()
            ):
                return False
            usage = self._budget(request, approval).summary()
            if usage["total_attempts_used"] != 0:
                return False
            from app.workflow_campaign import CampaignTerminalReceipt

            campaign.settle_run(
                CampaignTerminalReceipt(
                    run_id=request.run_id,
                    status="failed_setup",
                    no_dispatch_proven=True,
                )
            )
            return True
        except (OSError, ValueError, RuntimeError):
            # Unverifiable state keeps the reservation charged.
            return False

    def cancel_unstarted_research(self, request: InvestigationRequest, directory: Path) -> bool:
        """Settle an interpreted run only when its bound ledger proves safe pre-dispatch."""
        try:
            from app.workflow_campaign import CampaignTerminalReceipt

            if directory.is_symlink():
                return False
            binding_path = directory / "authorization.json"
            metadata = binding_path.lstat()
            if (
                not stat.S_ISREG(metadata.st_mode)
                or metadata.st_uid != os.getuid()
                or metadata.st_mode & 0o077
                or metadata.st_size > 16_384
            ):
                return False
            binding = _read(binding_path, maximum=16_384)
            grant_path_value = binding.get("grant_path")
            if not isinstance(grant_path_value, str) or not Path(grant_path_value).is_absolute():
                return False
            grant_path = Path(grant_path_value)
            grant_metadata = grant_path.lstat()
            if (
                not stat.S_ISREG(grant_metadata.st_mode)
                or grant_metadata.st_uid != os.getuid()
                or grant_metadata.st_mode & 0o077
                or grant_metadata.st_size > 16_384
            ):
                return False
            grant = InvestigationGrant.model_validate_json(
                json.dumps(_read(grant_path, maximum=16_384))
            )
            if grant.run_id != request.run_id or binding.get("grant") != grant.model_dump(
                mode="json", exclude={"expires_at"}
            ):
                return False

            campaign = _campaign()
            if (
                campaign is None
                or binding.get("campaign_authorization_id") != campaign.authorization_id
            ):
                return False
            journal = directory / "journal"
            interpretation_path = directory / "interpretation.json"
            if (
                _has_research_dispatch_marker(request, grant, grant_path)
                or journal.exists()
                or journal.is_symlink()
                or interpretation_path.is_symlink()
            ):
                return False
            if interpretation_path.exists():
                interpretation_metadata = interpretation_path.lstat()
                if (
                    not stat.S_ISREG(interpretation_metadata.st_mode)
                    or interpretation_metadata.st_uid != os.getuid()
                    or interpretation_metadata.st_mode & 0o077
                    or interpretation_metadata.st_size > 16_000_000
                ):
                    return False
                interpretation = _read(interpretation_path)
                assignments = interpretation.get("assignments")
                if not isinstance(assignments, list):
                    return False
                if not assignments:
                    state_path = directory / "state.json"
                    state_metadata = state_path.lstat()
                    if (
                        not stat.S_ISREG(state_metadata.st_mode)
                        or state_metadata.st_uid != os.getuid()
                        or state_metadata.st_mode & 0o077
                        or state_metadata.st_size > 256_000
                    ):
                        return False
                    state = _read(state_path, maximum=256_000)
                    if not (
                        state.get("run_id") == request.run_id
                        and state.get("status") == "blocked"
                        and state.get("pending_step") == "interpret"
                        and state.get("interpretation_started") is True
                        and state.get("research_started") is not True
                    ):
                        return False
            else:
                state_path = directory / "state.json"
                state_metadata = state_path.lstat()
                if (
                    not stat.S_ISREG(state_metadata.st_mode)
                    or state_metadata.st_uid != os.getuid()
                    or state_metadata.st_mode & 0o077
                    or state_metadata.st_size > 256_000
                ):
                    return False
                state = _read(state_path, maximum=256_000)
                if not (
                    state.get("run_id") == request.run_id
                    and state.get("status") == "failed"
                    and state.get("pending_step") == "interpret"
                    and state.get("interpretation_started") is True
                    and state.get("research_started") is not True
                    and state.get("failure_type") == "ProductInterpretationError"
                ):
                    return False

            ledger_path = _run_inference_ledger_path(request, grant, grant_path)
            ledger_metadata = ledger_path.lstat()
            lock_path = ledger_path.with_name(ledger_path.name + ".lock")
            lock_metadata = lock_path.lstat()
            if (
                not stat.S_ISREG(ledger_metadata.st_mode)
                or ledger_metadata.st_uid != os.getuid()
                or ledger_metadata.st_mode & 0o077
                or not stat.S_ISREG(lock_metadata.st_mode)
                or lock_metadata.st_uid != os.getuid()
            ):
                return False
            usage = self._budget(request, (grant, grant_path)).summary()
            luna_attempts = usage.get("total_attempts_used")
            if (
                type(luna_attempts) is not int
                or not 0 <= luna_attempts <= request.limits.max_model_attempts
            ):
                return False

            actuals = dict.fromkeys(campaign.resource_names, 0)
            actuals["luna"] = luna_attempts
            campaign.settle_run(
                CampaignTerminalReceipt(
                    run_id=request.run_id,
                    status="cancelled",
                    actuals=actuals,
                )
            )
            return True
        except (OSError, ValueError, RuntimeError, KeyError, TypeError):
            # Missing, malformed, or conflicting evidence keeps the reservation outstanding.
            return False

    def authorize(
        self, request: InvestigationRequest, directory: Path
    ) -> tuple[InvestigationGrant, Path]:
        setting = os.environ.get(AUTHORIZATION_ENV)
        if not setting:
            raise MissingAuthorization(
                "Fresh owner authorization is required for this investigation."
            )
        grant_path = Path(setting)
        try:
            if not grant_path.is_absolute():
                raise ValueError("grant path must be absolute")
            metadata = grant_path.lstat()
            if (
                not stat.S_ISREG(metadata.st_mode)
                or metadata.st_uid != os.getuid()
                or metadata.st_mode & 0o077
                or metadata.st_size > 16_384
            ):
                raise ValueError("grant is not a private regular file")
            grant = InvestigationGrant.model_validate_json(
                json.dumps(_read(grant_path, maximum=16_384))
            )
        except (OSError, ValueError):
            raise MissingAuthorization(
                "The configured owner authorization could not be verified."
            ) from None
        if grant.run_id != request.run_id or grant.expires_at <= datetime.now(UTC):
            raise MissingAuthorization(
                "This investigation has no matching unexpired owner authorization."
            )
        if grant.max_interpretation_attempts >= request.limits.max_model_attempts:
            raise MissingAuthorization(
                "The shared grant must leave at least one attempt for research."
            )
        if grant.max_openalex_searches > request.limits.max_searches:
            raise MissingAuthorization("OpenAlex requests must fit inside the shared search cap.")
        hermes_root = Path(grant.hermes_root)
        if not hermes_root.is_absolute() or not hermes_root.is_dir():
            raise MissingAuthorization("The authorized local Hermes installation is unavailable.")
        if not self._graph_ready():
            raise MissingAuthorization(
                "Configure the local knowledge graph before authorizing research."
            )
        campaign = _campaign()
        if campaign is not None:
            provider_neutral_search = "public_search" in campaign.resource_names
            if provider_neutral_search:
                if grant.provider != "parallel":
                    raise MissingAuthorization(
                        "This campaign authorizes Parallel public search only."
                    )
                if grant.max_provider_extracts:
                    raise MissingAuthorization(
                        "This campaign configuration does not authorize provider extracts."
                    )
            elif grant.provider != "parallel" or grant.max_openalex_searches:
                raise MissingAuthorization("This campaign authorizes anonymous Parallel only.")
            limits = request.limits
            search_resource = "public_search" if provider_neutral_search else "parallel"
            try:
                reservation = campaign.reserve_run(
                    request.run_id,
                    upper_bounds={
                        "luna": limits.max_model_attempts,
                        search_resource: limits.max_searches,
                        "public_extract": grant.max_provider_extracts,
                        "direct_http": limits.max_source_fetches,
                    },
                )
            except (OSError, ValueError, RuntimeError):
                raise MissingAuthorization(
                    "The cumulative research budget rejected the run."
                ) from None
            if reservation.status != "reserved":
                raise MissingAuthorization("This investigation's cumulative allocation is closed.")
            if reservation.newly_reserved:
                with self._campaign_reservation_lock:
                    self._new_campaign_reservations[request.run_id] = campaign.authorization_id
        # Binding the resolved path and scope prevents a second grant from replacing
        # the shared interpretation/research budget for the same investigation.
        binding = directory / "authorization.json"
        try:
            grant_path = grant_path.resolve(strict=True)
            scope = {
                "grant_path": str(grant_path),
                "grant": grant.model_dump(mode="json", exclude={"expires_at"}),
            }
            if campaign is not None:
                scope["campaign_authorization_id"] = campaign.authorization_id
            if binding.exists() or binding.is_symlink():
                if _read(binding, maximum=16_384) != scope:
                    raise MissingAuthorization("This investigation already has a different grant.")
            else:
                _write(binding, scope)
        except MissingAuthorization:
            self.release_pre_dispatch_campaign_reservation(request, (grant, grant_path), directory)
            raise
        except (OSError, ValueError):
            self.release_pre_dispatch_campaign_reservation(request, (grant, grant_path), directory)
            raise MissingAuthorization("The investigation grant binding is unavailable.") from None
        return grant, grant_path

    @staticmethod
    def _graph_ready() -> bool:
        url = Settings().database_url
        if not url:
            return False
        try:
            with psycopg.connect(url, connect_timeout=3) as conn, conn.cursor() as cursor:
                cursor.execute(
                    "SELECT to_regclass('ingestion_run') IS NOT NULL "
                    "AND to_regclass('match_assessment') IS NOT NULL "
                    "AND EXISTS (SELECT 1 FROM pg_extension WHERE extname='vector')"
                )
                return cursor.fetchone() == (True,)
        except psycopg.Error:
            return False

    @staticmethod
    def _budget(
        request: InvestigationRequest,
        approval: tuple[InvestigationGrant, Path],
    ) -> DurableInferenceBudget:
        grant, grant_path = approval
        ledger = _run_inference_ledger_path(request, grant, grant_path)
        if ledger.is_symlink() or ledger.with_name(ledger.name + ".lock").is_symlink():
            raise ValueError("authorization ledger cannot be a symlink")
        return DurableInferenceBudget(
            ledger,
            maximum_attempts=request.limits.max_model_attempts,
            budget_id=f"{grant.authorization_id}:{request.run_id[-32:]}",
        )

    def interpret(
        self,
        request: InvestigationRequest,
        approval: tuple[InvestigationGrant, Path],
        cancelled: Callable[[], bool],
    ) -> dict[str, Any]:
        grant, _ = approval
        documents: dict[str, DocumentExtraction] = {}
        retrieved_at: dict[str, datetime] = {}
        for document_id in request.document_ids:
            if cancelled():
                raise JobCancelled
            documents[document_id], retrieved_at[document_id] = self.load_document(document_id)
        model = CodexAppServerChatModel(
            model_id="gpt-6-luna",
            max_inference_turns=grant.max_interpretation_attempts,
            timeout_seconds=120,
            allowed_tool_names=(),
        )
        model.usage_ledger.durable_budget = self._budget(request, approval)
        if cancelled():
            raise JobCancelled
        if grant.expires_at <= datetime.now(UTC):
            raise MissingAuthorization("Owner authorization expired before interpretation.")
        result = interpret_product_documents(
            documents,
            model=model,
            retrieved_at_by_document=retrieved_at,
            max_attempts=grant.max_interpretation_attempts,
        )
        return {
            **result.model_dump(mode="json"),
            "assignment_texts": [assignment.render() for assignment in result.assignments],
            "model_usage": model.usage_ledger.summary(),
        }

    def research(
        self,
        request: InvestigationRequest,
        approval: tuple[InvestigationGrant, Path],
        assignment: dict[str, Any],
        journal_dir: Path,
        progress: Progress,
        cancelled: Callable[[], bool],
    ) -> None:
        from app.research_harness.runtime import LiveResearchOptions, live_research_engine

        grant, grant_path = approval
        campaign = _campaign()
        budget = self._budget(request, approval)
        parsed_assignment = ProductResearchAssignment.model_validate(assignment)
        if cancelled():
            raise JobCancelled
        if grant.expires_at <= datetime.now(UTC):
            raise MissingAuthorization("Owner authorization expired before research.")
        _claim_research_dispatch(request, grant, grant_path)
        journal = Journal(journal_dir)
        limits = request.limits
        provider_search_limit = _campaign_provider_search_limit(
            limits.max_searches,
            grant.max_openalex_searches,
            provider_neutral=campaign is not None and "public_search" in campaign.resource_names,
        )
        options = LiveResearchOptions(
            hermes_root=Path(grant.hermes_root),
            provider=grant.provider,
            inference_budget=budget,
            max_model_attempts=limits.max_model_attempts,
            max_searches=limits.max_searches,
            max_source_fetches=limits.max_source_fetches,
            max_provider_searches=provider_search_limit,
            max_provider_extracts=grant.max_provider_extracts,
            max_openalex_searches=grant.max_openalex_searches,
            followup_rounds=3,
            max_candidates=limits.max_candidates,
            prior_source_denials=_source_denials(),
        )

        def check_cancellation_or_expiry() -> bool:
            if cancelled():
                return True
            if grant.expires_at <= datetime.now(UTC):
                raise MissingAuthorization("Owner authorization expired during research.")
            return False

        try:
            with live_research_engine(
                journal=journal,
                options=options,
                progress=progress,
                cancelled=check_cancellation_or_expiry,
            ) as engine:
                result = engine.run(assignment=parsed_assignment)
        except (OSError, ValueError, RuntimeError) as exc:
            journal.event("blocked", {"stage": "research_setup", "error_type": type(exc).__name__})
            result = {
                "status": "blocked",
                "blocked_stage": "research_setup",
                "error_type": type(exc).__name__,
                "supported": [],
                "withheld": [],
            }
        journal.report(result)

    @staticmethod
    def _journal(journal_dir: Path) -> tuple[dict[str, Any], list[dict[str, Any]]]:
        if journal_dir.is_symlink():
            raise ValueError("invalid research journal directory")
        result = _read(journal_dir / "result.json")
        path = journal_dir / "events.jsonl"
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        with os.fdopen(fd, "rb") as stream:
            raw = stream.read(MAX_JOURNAL_BYTES + 1)
        if len(raw) > MAX_JOURNAL_BYTES:
            raise ValueError("research journal exceeds total retention limit")
        events = [json.loads(row) for row in raw.splitlines() if row.strip()]
        return result, events

    def persist(self, run_id: str, journal_dir: Path) -> dict[str, Any]:
        from app.knowledge_graph.adaptive_persistence import load_adaptive_run, persist_adaptive_run

        result, events = self._journal(journal_dir)
        url = Settings().database_url
        if not url:
            raise ValueError("local knowledge graph is not configured")
        with psycopg.connect(url, connect_timeout=5) as conn:
            receipt = persist_adaptive_run(
                conn,
                run_id=run_id,
                result=result,
                events=events,
            )
            stored = load_adaptive_run(conn, run_id)
            if stored is None:
                raise RuntimeError("Persisted research run was unavailable.")
        stored_result = stored["result"]
        campaign = _campaign()
        if campaign is not None:
            binding = journal_dir.parent / "authorization.json"
            if (
                binding.is_file()
                and _read(binding, maximum=16_384).get("campaign_authorization_id")
                == campaign.authorization_id
            ):
                settle_campaign_research(campaign, run_id, stored_result)
        return present_result(stored_result, receipt)


def present_result(result: dict[str, Any], receipt: dict[str, Any]) -> dict[str, Any]:
    research_status = result["status"]
    status = {
        "partial_supported": "partially_completed",
        "no_supported_leads": "completed",
        "cancelled": "cancelled",
        "blocked": "blocked",
        "failed": "failed",
        "completed": "completed",
    }.get(research_status, "partially_completed")
    message = {
        "completed": "Investigation completed. Review the evidence and candidate assessments.",
        "partially_completed": "The investigation saved results with unresolved checks.",
        "cancelled": "The investigation stopped at a cancellation boundary.",
        "blocked": "The research engine reached a blocker. Available evidence was saved.",
        "failed": "Research could not finish. Available evidence was saved.",
    }[status]
    conflicts = set(receipt.get("identity_conflict_lead_ids", ()))
    candidates = []
    for row in [*result.get("supported", []), *result.get("withheld", [])]:
        if row.get("lead_id") in conflicts:
            row = {
                **row,
                "disposition": "unresolved",
                "commercial_qualification": "unknown",
                "qualification": None,
                "publication_blocker": "Stable identity collides with distinct graph researchers.",
            }
        candidates.append(row)
    return {
        "status": status,
        "message": message,
        "research_status": research_status,
        "research_result": {
            "mode": result.get("mode", "unknown"),
            "candidates": candidates,
            "source_evidence": result.get("source_evidence", {}),
            "model_usage": result.get("model_usage", {}),
            "web_usage": result.get("web_usage", {}),
            "web_attempts": result.get("web_attempts"),
            "blocked_stage": result.get("blocked_stage"),
            "error_type": result.get("error_type"),
            "error_category": result.get("error_category"),
        },
        "persistence": receipt,
    }
