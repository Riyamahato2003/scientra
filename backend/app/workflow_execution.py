"""Durable local investigation jobs. Owner grants are installed outside the HTTP API."""

from __future__ import annotations

import fcntl
import hashlib
import json
import os
import re
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path
from tempfile import NamedTemporaryFile
from threading import Thread
from typing import Any, Literal, Protocol

from pydantic import BaseModel, ConfigDict, Field, field_validator

from app.cp5.evidence import canonical

AUTHORIZATION_ENV = "SCIENTRA_INVESTIGATION_AUTHORIZATION"
RUN_ID = re.compile(r"investigation-[a-f0-9]{64}\Z")
DIGEST = r"^[a-f0-9]{64}$"
ACTIVE = frozenset(
    {
        "queued",
        "product_interpretation",
        "research_running",
        "candidate_investigation",
        "independent_validation",
        "persistence",
    }
)
Step = Literal["interpret", "research", "persist"]
Progress = Callable[[str, dict[str, Any]], None]


class WorkflowRecord(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)


class InvestigationLimits(WorkflowRecord):
    max_candidates: int = Field(default=5, ge=1, le=12)
    max_model_attempts: int = Field(default=12, ge=2, le=40)
    max_searches: int = Field(default=8, ge=0, le=20)
    max_source_fetches: int = Field(default=12, ge=0, le=25)


class InvestigationRequest(WorkflowRecord):
    document_ids: tuple[str, ...] = Field(min_length=1, max_length=5)
    limits: InvestigationLimits = Field(default_factory=InvestigationLimits)
    attempt_nonce: str | None = Field(default=None, pattern=r"^[A-Fa-f0-9-]{16,64}$")

    @field_validator("document_ids")
    @classmethod
    def valid_document_ids(cls, values: tuple[str, ...]) -> tuple[str, ...]:
        if any(not re.fullmatch(DIGEST, value) for value in values):
            raise ValueError("invalid document identifier")
        if len(set(values)) != len(values):
            raise ValueError("duplicate document identifier")
        return tuple(sorted(values))

    @property
    def run_id(self) -> str:
        encoded = self.model_dump_json()
        return f"investigation-{hashlib.sha256(encoded.encode()).hexdigest()}"


class InvestigationAction(WorkflowRecord):
    action: Literal["interpret", "research", "cancel", "resume"]
    assignment_index: int | None = Field(default=None, ge=0, lt=20)
    acknowledge_assignment_warnings: bool = False


class InvestigationGrant(WorkflowRecord):
    run_id: str = Field(pattern=r"^investigation-[a-f0-9]{64}$")
    authorization_id: str = Field(pattern=r"^[a-zA-Z0-9][a-zA-Z0-9_-]{7,79}$")
    expires_at: datetime
    provider: Literal["exa", "parallel"]
    hermes_root: str = Field(min_length=1, max_length=4096)
    max_interpretation_attempts: int = Field(default=4, ge=1, le=12)
    max_provider_extracts: int = Field(default=0, ge=0, le=10)
    max_openalex_searches: int = Field(default=0, ge=0, le=20)
    public_documents_only: Literal[True]
    public_source_access: Literal[True]

    @field_validator("expires_at")
    @classmethod
    def timezone_required(cls, value: datetime) -> datetime:
        if value.utcoffset() is None:
            raise ValueError("expiry requires a time zone")
        return value


class ExecutionConflict(ValueError):
    pass


class MissingAuthorization(ExecutionConflict):
    pass


class JobCancelled(Exception):
    pass


class Operations(Protocol):
    def authorize(self, request: InvestigationRequest, directory: Path) -> Any: ...

    def interpret(
        self, request: InvestigationRequest, approval: Any, cancelled: Callable[[], bool]
    ) -> dict[str, Any]: ...

    def research(
        self,
        request: InvestigationRequest,
        approval: Any,
        assignment: dict[str, Any],
        journal_dir: Path,
        progress: Progress,
        cancelled: Callable[[], bool],
    ) -> None: ...

    def persist(self, run_id: str, journal_dir: Path) -> dict[str, Any]: ...


def _now() -> str:
    return datetime.now(UTC).isoformat()


@contextmanager
def _lock(path: Path, *, wait: bool = True) -> Iterator[int]:
    flags = os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW
    fd = os.open(path, flags, 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | (0 if wait else fcntl.LOCK_NB))
        yield fd
    finally:
        os.close(fd)


def _read(path: Path, *, maximum: int = 16_000_000) -> dict[str, Any]:
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as stream:
        raw = stream.read(maximum + 1)
    if len(raw) > maximum:
        raise ValueError("investigation artifact exceeds its size limit")
    result = json.loads(raw)
    if not isinstance(result, dict):
        raise ValueError("invalid investigation artifact")
    return result


def _write(path: Path, data: dict[str, Any]) -> None:
    with NamedTemporaryFile(dir=path.parent, prefix=".job-", delete=False) as stream:
        temp = Path(stream.name)
        try:
            stream.write(canonical(data).encode())
            stream.flush()
            os.fsync(stream.fileno())
            os.replace(temp, path)
            directory_fd = os.open(path.parent, os.O_RDONLY)
            try:
                os.fsync(directory_fd)
            finally:
                os.close(directory_fd)
        finally:
            temp.unlink(missing_ok=True)


class InvestigationStore:
    """Keep the job state separate from immutable stage artifacts."""

    def __init__(self, root: Path, operations: Operations, *, create: bool = True) -> None:
        self.root = root / "investigations"
        if create:
            self.root.mkdir(exist_ok=True, mode=0o700)
        if self.root.is_symlink() or (self.root.exists() and not self.root.is_dir()):
            raise ValueError("invalid investigations directory")
        self.operations = operations

    def _directory(self, run_id: str, *, create: bool = False) -> Path:
        if not RUN_ID.fullmatch(run_id):
            raise FileNotFoundError(run_id)
        directory = self.root / run_id
        if create:
            directory.mkdir(mode=0o700, exist_ok=True)
        if directory.is_symlink() or not directory.is_dir():
            raise FileNotFoundError(run_id)
        return directory

    def _state(self, directory: Path) -> dict[str, Any]:
        state = _read(directory / "state.json", maximum=256_000)
        if state.get("run_id") != directory.name:
            raise ValueError("investigation ID mismatch")
        return state

    def _update(self, directory: Path, **fields: Any) -> dict[str, Any]:
        with _lock(directory / "state.lock"):
            state = self._state(directory)
            state.update(fields)
            _write(directory / "state.json", state)
            return state

    def _transition(
        self,
        directory: Path,
        status: str,
        message: str,
        **fields: Any,
    ) -> None:
        with _lock(directory / "state.lock"):
            state = self._state(directory)
            progress = state["progress"]
            if (
                not progress
                or progress[-1]["stage"] != status
                or progress[-1]["message"] != message
            ):
                progress.append(
                    {"stage": status, "status": status, "message": message, "occurred_at": _now()}
                )
            state["progress"] = progress[-100:]
            state.update(status=status, **fields)
            _write(directory / "state.json", state)

    def _begin_persistence(self, directory: Path) -> None:
        """Enter the atomic persistence boundary unless cancellation already won."""
        with _lock(directory / "state.lock"):
            state = self._state(directory)
            if state["cancel_requested"]:
                raise JobCancelled
            progress = state["progress"]
            status = "persistence"
            message = (
                "Saving the research evidence and independent assessment to the knowledge graph."
            )
            if (
                not progress
                or progress[-1]["stage"] != status
                or progress[-1]["message"] != message
            ):
                progress.append(
                    {"stage": status, "status": status, "message": message, "occurred_at": _now()}
                )
            state.update(status=status, pending_step="persist", progress=progress[-100:])
            _write(directory / "state.json", state)

    def _request_cancel(self, directory: Path) -> dict[str, Any]:
        """Set cancellation only before persistence starts, atomically with stage changes."""
        with _lock(directory / "state.lock"):
            state = self._state(directory)
            if state["status"] not in ACTIVE or state["status"] == "persistence":
                raise ExecutionConflict("investigation is not cancellable at this stage")
            state["cancel_requested"] = True
            _write(directory / "state.json", state)
            return state

    def create(self, request: InvestigationRequest) -> dict[str, Any]:
        directory = self._directory(request.run_id, create=True)
        with _lock(directory / "state.lock"):
            path = directory / "state.json"
            if not path.exists():
                created = _now()
                _write(
                    path,
                    {
                        "run_id": request.run_id,
                        "kind": "investigation",
                        "mode": "owner_authorized_investigation",
                        "status": "uploaded",
                        "created_at": created,
                        "request": request.model_dump(mode="json"),
                        "cancel_requested": False,
                        "execution_started": False,
                        "progress": [
                            {
                                "stage": "uploaded",
                                "status": "uploaded",
                                "message": "Manufacturer documents are ready for interpretation.",
                                "occurred_at": created,
                            }
                        ],
                    },
                )
        return self.read(request.run_id)

    def list(self) -> list[dict[str, Any]]:
        rows = []
        for path in sorted(self.root.glob("investigation-*"))[:200]:
            try:
                state = self._state(self._directory(path.name))
            except (FileNotFoundError, ValueError, OSError):
                continue
            rows.append(
                {
                    key: state.get(key)
                    for key in (
                        "run_id",
                        "kind",
                        "mode",
                        "status",
                        "created_at",
                        "manufacturer",
                        "family",
                    )
                }
            )
        return rows

    @staticmethod
    def _worker_active(directory: Path) -> bool:
        try:
            with _lock(directory / "worker.lock", wait=False):
                return False
        except BlockingIOError:
            return True

    def read(self, run_id: str) -> dict[str, Any]:
        directory = self._directory(run_id)
        state = self._state(directory)
        if state["status"] in ACTIVE and not self._worker_active(directory):
            # Process death releases its lease. The persisted stage remains available for resume.
            state["status"] = "interrupted"
        interpretation = directory / "interpretation.json"
        if interpretation.is_file():
            state["interpretation"] = _read(interpretation)
        output = directory / "presentation.json"
        if output.is_file():
            state.update(_read(output))
        return state

    def _cancelled(self, directory: Path) -> bool:
        return self._state(directory)["cancel_requested"]

    def _choose_step(
        self, directory: Path, state: dict[str, Any], action: InvestigationAction
    ) -> Step:
        if action.action in {"interpret", "research"}:
            return action.action
        if action.action != "resume":
            raise ExecutionConflict("invalid investigation action")
        if state["status"] in ACTIVE and self._worker_active(directory):
            raise ExecutionConflict("investigation is already running")
        pending = state.get("pending_step")
        if (directory / "journal" / "result.json").is_file() and pending in {"research", "persist"}:
            return "persist"
        if pending == "interpret" and (
            (directory / "interpretation.json").is_file() or not state.get("interpretation_started")
        ):
            return "interpret"
        if pending == "research" and not state.get("research_started"):
            return "research"
        raise ExecutionConflict(
            "There is no safe stage to resume. The unfinished stage may have used resources."
        )

    def action(self, run_id: str, action: InvestigationAction) -> dict[str, Any]:
        directory = self._directory(run_id)
        with _lock(directory / "action.lock"):
            state = self._state(directory)
            if action.action == "cancel":
                if not self._worker_active(directory):
                    failed_interpretation = (
                        state.get("status") == "failed"
                        and state.get("pending_step") == "interpret"
                        and state.get("interpretation_started") is True
                        and state.get("research_started") is not True
                        and state.get("failure_type") == "ProductInterpretationError"
                        and not (directory / "interpretation.json").exists()
                    )
                    blocked_interpretation = (
                        state.get("status") == "blocked"
                        and state.get("pending_step") == "interpret"
                        and state.get("interpretation_started") is True
                        and state.get("research_started") is not True
                        and (directory / "interpretation.json").is_file()
                    )
                    if (
                        state.get("status") != "assignment_generated"
                        and not failed_interpretation
                        and not blocked_interpretation
                    ):
                        raise ExecutionConflict("investigation is not running")
                    request = InvestigationRequest.model_validate_json(canonical(state["request"]))
                    if request.run_id != run_id:
                        raise ValueError("saved request does not match investigation")
                    interpretation_path = directory / "interpretation.json"
                    no_interpretation_artifact = not interpretation_path.exists()
                    if (
                        state.get("research_started") is True
                        or not state.get("interpretation_started")
                        or (no_interpretation_artifact and not failed_interpretation)
                        or (not no_interpretation_artifact and not interpretation_path.is_file())
                        or (directory / "journal").exists()
                        or (directory / "journal").is_symlink()
                    ):
                        raise ExecutionConflict(
                            "research dispatch cannot be ruled out; cancellation was not settled"
                        )
                    settle = getattr(self.operations, "cancel_unstarted_research", None)
                    if not callable(settle) or not settle(request, directory):
                        raise ExecutionConflict(
                            "research dispatch or exact campaign usage could not be verified"
                        )
                    self._transition(
                        directory,
                        "cancelled",
                        "Investigation cancelled before research dispatch.",
                        cancel_requested=True,
                        pending_step=None,
                    )
                    return self.read(run_id)
                self._request_cancel(directory)
                return self.read(run_id)
            if self._worker_active(directory):
                raise ExecutionConflict("investigation is already running")
            step = self._choose_step(directory, state, action)
            request = InvestigationRequest.model_validate_json(canonical(state["request"]))
            if request.run_id != run_id:
                raise ValueError("saved request does not match investigation")
            interpretation = directory / "interpretation.json"
            assignment = None
            index = None
            assignment_warning_acknowledgement = None
            if step == "interpret":
                if state.get("interpretation_started") and not interpretation.is_file():
                    raise ExecutionConflict(
                        "Interpretation stopped after dispatch. A new authorized job is required."
                    )
            elif step == "research":
                if state.get("research_started"):
                    raise ExecutionConflict(
                        "research has already started. Resume a saved result if available."
                    )
                if not interpretation.is_file():
                    raise ExecutionConflict("generate a research assignment first")
                interpretation_result = _read(interpretation)
                assignments = interpretation_result.get("assignments", [])
                index = action.assignment_index
                if action.action == "resume":
                    index = state.get("assignment_index")
                if index is None and len(assignments) == 1:
                    index = 0
                if index is None or index >= len(assignments):
                    raise ExecutionConflict("select an available research assignment")
                assignment = assignments[index]
                if not assignment.get("publication_queries") and not assignment.get(
                    "institution_queries"
                ):
                    raise ExecutionConflict(
                        "selected assignment has no grounded research directions"
                    )
                warnings = interpretation_result.get("warnings", [])
                if warnings is None:
                    warnings = []
                if not isinstance(warnings, list) or any(
                    not isinstance(warning, str) or not warning.strip() for warning in warnings
                ):
                    raise ExecutionConflict("assignment warnings could not be validated")
                coverage_blockers = interpretation_result.get("coverage_blockers", [])
                if coverage_blockers is None:
                    coverage_blockers = []
                if not isinstance(coverage_blockers, list) or any(
                    not isinstance(blocker, str) or not blocker.strip()
                    for blocker in coverage_blockers
                ):
                    raise ExecutionConflict("assignment coverage blockers could not be validated")
                # Preserve the hard stop for pre-schema assignments already stored on disk.
                legacy_coverage_blockers = [
                    warning
                    for warning in warnings
                    if "partial brochure coverage" in warning.casefold()
                    and "omitted source-listed topics" in warning.casefold()
                ]
                if coverage_blockers or legacy_coverage_blockers:
                    raise ExecutionConflict(
                        "research is blocked until required product coverage gaps are resolved"
                    )
                if warnings:
                    warning_digest = hashlib.sha256(canonical(warnings).encode()).hexdigest()
                    prior_acknowledgement = state.get("assignment_warning_acknowledgement")
                    acknowledgement_matches = (
                        isinstance(prior_acknowledgement, dict)
                        and prior_acknowledgement.get("assignment_index") == index
                        and prior_acknowledgement.get("warning_sha256") == warning_digest
                    )
                    if not action.acknowledge_assignment_warnings and not acknowledgement_matches:
                        raise ExecutionConflict(
                            "review and acknowledge assignment warnings before starting research"
                        )
                    assignment_warning_acknowledgement = (
                        prior_acknowledgement
                        if acknowledgement_matches and not action.acknowledge_assignment_warnings
                        else {
                            "assignment_index": index,
                            "acknowledged_at": _now(),
                            "warning_sha256": warning_digest,
                        }
                    )
            approval = None
            needs_approval = step == "research" or (
                step == "interpret" and not interpretation.is_file()
            )
            if needs_approval:
                try:
                    approval = self.operations.authorize(request, directory)
                except MissingAuthorization as exc:
                    self._transition(
                        directory, "blocked", str(exc), pending_step=step, blocker=str(exc)
                    )
                    return self.read(run_id)
            worker = self.root / "worker.lock"
            fd = os.open(worker, os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
            job_fd = None
            try:
                try:
                    fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                except BlockingIOError:
                    raise ExecutionConflict("another local investigation is running") from None
                job_fd = os.open(
                    directory / "worker.lock", os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600
                )
                fcntl.flock(job_fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                self._transition(
                    directory,
                    "queued",
                    "Investigation stage is ready to run.",
                    pending_step=step,
                    cancel_requested=False,
                    blocker=None,
                    assignment_index=index,
                    assignment_warning_acknowledgement=assignment_warning_acknowledgement,
                )
                thread = Thread(
                    target=self._execute,
                    args=(directory, request, step, approval, assignment, fd, job_fd),
                    name=f"scientra-{step}",
                    daemon=True,
                )
                thread.start()
            except BaseException:
                if approval is not None:
                    release = getattr(
                        self.operations, "release_pre_dispatch_campaign_reservation", None
                    )
                    if callable(release):
                        release(request, approval, directory)
                os.close(fd)
                if job_fd is not None:
                    os.close(job_fd)
                raise
        return self.read(run_id)

    def _execute(
        self,
        directory: Path,
        request: InvestigationRequest,
        step: Step,
        approval: Any,
        assignment: dict[str, Any] | None,
        fd: int,
        job_fd: int,
    ) -> None:
        def cancelled() -> bool:
            return self._cancelled(directory)

        def progress(stage: str, details: dict[str, Any]) -> None:
            messages = {
                "research_running": "Searching for relevant scientific evidence.",
                "candidate_investigation": "Investigating the evidence for individual candidates.",
                "independent_validation": "Independently checking candidates and contradictions.",
            }
            if stage in messages:
                self._transition(directory, stage, messages[stage], stage_details=details)

        try:
            if cancelled():
                raise JobCancelled
            if step == "interpret":
                path = directory / "interpretation.json"
                if path.is_file():
                    interpretation = _read(path)
                else:
                    self._transition(
                        directory,
                        "product_interpretation",
                        "Interpreting the uploaded manufacturer documents.",
                        interpretation_started=True,
                        execution_started=True,
                    )
                    interpretation = self.operations.interpret(request, approval, cancelled)
                    _write(path, interpretation)
                if cancelled():
                    raise JobCancelled
                assignments = interpretation.get("assignments", [])
                if not assignments:
                    self._transition(
                        directory,
                        "blocked",
                        "No grounded research assignment could be generated.",
                        blocker="Review document extraction and interpretation warnings.",
                    )
                    return
                product = assignments[0] if len(assignments) == 1 else {}
                self._transition(
                    directory,
                    "assignment_generated",
                    "Review the cited assignment before starting research.",
                    manufacturer=product.get("manufacturer"),
                    family=product.get("product_family"),
                    research_started=False,
                )
                return
            if step == "research":
                if assignment is None:
                    raise ValueError("missing selected assignment")
                self._transition(
                    directory,
                    "research_running",
                    "Starting the authorized scientific investigation.",
                    research_started=True,
                    execution_started=True,
                    manufacturer=assignment.get("manufacturer"),
                    family=assignment.get("product_family"),
                )
                self.operations.research(
                    request, approval, assignment, directory / "journal", progress, cancelled
                )
            self._begin_persistence(directory)
            output = self.operations.persist(request.run_id, directory / "journal")
            status = output.pop("status")
            message = output.pop("message")
            _write(directory / "presentation.json", output)
            self._transition(directory, status, message, pending_step=None)
        except JobCancelled:
            release = getattr(self.operations, "release_pre_dispatch_campaign_reservation", None)
            if callable(release) and approval is not None:
                release(request, approval, directory)
            self._transition(directory, "cancelled", "Investigation cancelled at a stage boundary.")
        except Exception as exc:
            release = getattr(self.operations, "release_pre_dispatch_campaign_reservation", None)
            if callable(release) and approval is not None:
                release(request, approval, directory)
            failure_code = getattr(exc, "failure_code", None)
            failure_fields = (
                {"failure_code": failure_code}
                if isinstance(failure_code, str)
                and re.fullmatch(r"[a-z][a-z0-9_]{2,63}", failure_code)
                else {}
            )
            self._transition(
                directory,
                "failed",
                "The investigation could not finish.",
                failure_type=type(exc).__name__,
                **failure_fields,
            )
        finally:
            forget = getattr(self.operations, "forget_pre_dispatch_campaign_reservation", None)
            if callable(forget):
                forget(request.run_id)
            os.close(job_fd)
            os.close(fd)
