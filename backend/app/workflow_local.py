"""Local-only workflow APIs for real Scientra run artifacts and intake drafts.

This module does not start model inference or public web research. Research run
requests are recorded as blocked until a fresh owner-authorized Luna/provider
budget and an execution path are supplied.
"""

from __future__ import annotations

import hashlib
import hmac
import ipaddress
import json
import os
import re
import tempfile
from datetime import UTC, datetime
from pathlib import Path
from typing import Annotated, Any
from urllib.parse import unquote

import fitz
from fastapi import APIRouter, Header, HTTPException, Request
from pydantic import BaseModel, ConfigDict, Field, ValidationError
from starlette.concurrency import run_in_threadpool

from app.commercial.showcase import _validate_artifacts, load_run
from app.foundation_activation.documents import (
    DocumentExtraction,
    DocumentExtractionError,
    extract_document,
)
from app.product_intelligence.assignment import (
    ProductResearchAssignment,
    ReviewedProductClaim,
    build_product_research_assignment_from_documents,
)
from app.workflow_execution import (
    RUN_ID as INVESTIGATION_ID,
)
from app.workflow_execution import (
    ExecutionConflict,
    InvestigationAction,
    InvestigationRequest,
    InvestigationStore,
)
from app.workflow_operations import LiveWorkflowOperations

router = APIRouter(prefix="/v1/workflow", tags=["local-workflow"])

ROOT = Path(__file__).resolve().parents[2]
TOKEN_ENV = "SCIENTRA_SHOWCASE_TOKEN"
DATA_ENV = "SCIENTRA_WORKFLOW_DATA_DIR"
RUNS_ENV = "SCIENTRA_WORKFLOW_RUNS_ROOT"
MAX_DOCUMENT_BYTES = 10 * 1024 * 1024
MAX_DOCUMENT_PAGES = 250
MAX_DOCUMENTS_PER_ASSIGNMENT = 5
MAX_STORED_DOCUMENTS = 100
MAX_TOTAL_STORAGE_BYTES = 100_000_000
MAX_ASSIGNMENT_TEXT_CHARS = 24_000
MAX_JSON_REQUEST_BYTES = 256_000
MAX_ARTIFACT_BYTES = 16_000_000
RUN_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$")
SHA256_RE = re.compile(r"^[a-f0-9]{64}$")


class WorkflowModel(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class ResearchRunLimits(WorkflowModel):
    max_candidates: int = Field(ge=1, le=12)
    max_model_attempts: int = Field(ge=1, le=12)
    max_searches: int = Field(ge=0, le=20)
    max_source_fetches: int = Field(ge=0, le=25)


class ResearchRunRequest(WorkflowModel):
    assignment_id: str = Field(pattern=SHA256_RE.pattern)
    limits: ResearchRunLimits


class ProductIntake(WorkflowModel):
    manufacturer: str = Field(min_length=1, max_length=120)
    family: str = Field(min_length=1, max_length=200)
    category: str = Field(min_length=1, max_length=160)


class AssignmentPreviewRequest(WorkflowModel):
    document_ids: tuple[str, ...] = Field(min_length=1, max_length=MAX_DOCUMENTS_PER_ASSIGNMENT)
    product: ProductIntake
    claims: tuple[ReviewedProductClaim, ...] = Field(max_length=60)


def _now() -> str:
    return datetime.now(UTC).isoformat()


def _authorize(request: Request, token: str | None) -> None:
    peer = request.client.host if request.client else None
    try:
        is_loopback = peer is not None and ipaddress.ip_address(peer).is_loopback
    except ValueError:
        is_loopback = False
    if not is_loopback:
        raise HTTPException(status_code=403, detail="Local workflow is loopback-only")
    expected = os.environ.get(TOKEN_ENV, "")
    if len(expected) < 24:
        raise HTTPException(status_code=404, detail="Local workflow disabled")
    if token is None or not hmac.compare_digest(token.encode(), expected.encode()):
        raise HTTPException(status_code=403, detail="Local workflow access denied")


def _configured_root(variable: str, default: Path | None = None, *, create: bool = False) -> Path:
    raw = os.environ.get(variable)
    if not raw:
        if default is None:
            raise HTTPException(status_code=404, detail="Local workflow storage is not configured")
        path = default
    else:
        path = Path(raw).expanduser()
        if not path.is_absolute():
            raise HTTPException(status_code=503, detail="Local workflow path must be absolute")
    if path.is_symlink():
        raise HTTPException(status_code=503, detail="Invalid local workflow path")
    if create:
        try:
            path.mkdir(parents=True, exist_ok=True, mode=0o700)
        except OSError:
            raise HTTPException(
                status_code=503, detail="Local workflow storage is unavailable"
            ) from None
    if not path.exists():
        return path
    try:
        resolved = path.resolve(strict=True)
    except OSError:
        raise HTTPException(status_code=503, detail="Invalid local workflow path") from None
    if not resolved.is_dir():
        raise HTTPException(status_code=503, detail="Invalid local workflow path")
    return resolved


def _data_root(*, create: bool = False) -> Path:
    return _configured_root(DATA_ENV, create=create)


def _storage_subdirectory(root: Path, name: str, *, create: bool = False) -> Path:
    if name not in {"documents", "assignments", "jobs"}:
        raise ValueError("unknown local workflow storage directory")
    directory = root / name
    if directory.is_symlink():
        raise HTTPException(status_code=503, detail="Invalid local workflow storage")
    if create:
        try:
            directory.mkdir(parents=False, exist_ok=True, mode=0o700)
        except OSError:
            raise HTTPException(
                status_code=503, detail="Local workflow storage is unavailable"
            ) from None
    if not directory.exists():
        return directory
    try:
        resolved = directory.resolve(strict=True)
    except OSError:
        raise HTTPException(status_code=503, detail="Invalid local workflow storage") from None
    if not resolved.is_relative_to(root) or not resolved.is_dir():
        raise HTTPException(status_code=503, detail="Invalid local workflow storage")
    return resolved


def _runs_root() -> Path:
    return _configured_root(RUNS_ENV, ROOT / "experiments" / "scientific_research_runs")


def _atomic_json(path: Path, payload: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    temp_path: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w",
            encoding="utf-8",
            dir=path.parent,
            prefix=f".{path.name}.",
            suffix=".tmp",
            delete=False,
        ) as stream:
            temp_path = Path(stream.name)
            stream.write(
                json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
            )
            stream.flush()
            os.fsync(stream.fileno())
        os.chmod(temp_path, 0o600)
        os.replace(temp_path, path)
    except OSError:
        if temp_path is not None:
            temp_path.unlink(missing_ok=True)
        raise HTTPException(status_code=503, detail="Local workflow write failed") from None


def _read_json(path: Path, *, maximum: int = MAX_ARTIFACT_BYTES) -> dict[str, Any]:
    if path.is_symlink() or not path.is_file() or path.stat().st_size > maximum:
        raise ValueError("missing, symlinked, or oversized local artifact")
    value = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(value, dict):
        raise ValueError("invalid local artifact")
    return value


def _run_path(run_id: str) -> tuple[Path, Path]:
    if not RUN_ID_RE.fullmatch(run_id) or ".." in run_id:
        raise HTTPException(status_code=404, detail="Research run not found")
    root = _runs_root()
    path = root / run_id
    if path.is_symlink():
        raise HTTPException(status_code=404, detail="Research run not found")
    try:
        resolved = path.resolve(strict=True)
    except OSError:
        raise HTTPException(status_code=404, detail="Research run not found") from None
    if not resolved.is_relative_to(root) or not resolved.is_dir():
        raise HTTPException(status_code=404, detail="Research run not found")
    return root, resolved


def _created_at(events: list[dict[str, Any]]) -> str | None:
    for event in events:
        value = event.get("at")
        if isinstance(value, str):
            return value
    return None


def _progress(events: list[dict[str, Any]]) -> list[dict[str, Any]]:
    stages = {
        "manufacturer_source": "product_understanding",
        "product_plan": "product_understanding",
        "research_brief": "assignment",
        "web_search_result": "discovery",
        "web_fetch_receipt": "source_review",
        "web_source": "evidence_capture",
        "direct_fetch_attempt": "source_access",
        "research_round": "discovery",
        "candidate_finding": "candidate_review",
        "independent_lead_review": "independent_validation",
        "verification": "independent_validation",
        "blocked": "blocked",
    }
    progress: list[dict[str, Any]] = []
    for event in events[-200:]:
        kind = event.get("kind")
        if kind not in stages:
            continue
        data = event.get("data") if isinstance(event.get("data"), dict) else {}
        message = {
            "manufacturer_source": "Manufacturer source recorded",
            "product_plan": "Product plan recorded",
            "research_brief": "Research assignment recorded",
            "web_search_result": "Search attempt recorded",
            "web_fetch_receipt": "Source retrieval recorded",
            "web_source": "Source evidence captured",
            "direct_fetch_attempt": "Direct source access attempted",
            "candidate_finding": "Candidate finding captured",
            "independent_lead_review": "Independent review decision recorded",
            "verification": "Independent review decision recorded",
            "blocked": "Run blocked",
        }.get(kind, "Research round completed")
        if kind == "research_round":
            dispatched = data.get("actions_dispatched", data.get("actions"))
            captured = data.get("captured")
            message = f"Research round recorded; dispatched={dispatched}, candidates={captured}"
        elif kind == "blocked":
            message = f"Run blocked at {data.get('stage', 'unknown stage')}"
        progress.append(
            {
                "stage": stages[kind],
                "status": str(data.get("verdict") or data.get("status") or "recorded"),
                "message": message,
                "occurred_at": event.get("at"),
            }
        )
    return progress


def _validation_summary(result: dict[str, Any], events: list[dict[str, Any]]) -> dict[str, Any]:
    candidate_index: dict[str, dict[str, Any]] = {}
    for event in events:
        if event.get("kind") != "candidate_index" or not isinstance(event.get("data"), list):
            continue
        for candidate in event["data"]:
            if isinstance(candidate, dict) and isinstance(candidate.get("case_id"), str):
                candidate_index[candidate["case_id"]] = candidate
    captured: list[dict[str, Any]] = []
    for event in events:
        if event.get("kind") not in {"candidate_finding", "lead_candidate"}:
            continue
        row = event.get("data")
        if not isinstance(row, dict):
            continue
        case_id = row.get("case_id")
        candidate = candidate_index.get(case_id, {}) if isinstance(case_id, str) else {}
        captured.append(
            {
                "finding_id": row.get("finding_id"),
                "lead_id": row.get("lead_id"),
                "case_id": case_id,
                "candidate_id": candidate.get("candidate_id"),
                "work_id": candidate.get("work_id"),
                "name": candidate.get("name"),
                "institutions": candidate.get("institutions", []),
                "lane": candidate.get("lane"),
                "status": "captured",
            }
        )
    reviews = [
        event.get("data", {})
        for event in events
        if event.get("kind") in {"verification", "independent_lead_review"}
        and isinstance(event.get("data"), dict)
    ]
    accepted = result.get("accepted", []) if isinstance(result.get("accepted"), list) else []
    withheld = result.get("withheld", []) if isinstance(result.get("withheld"), list) else []
    supported: list[dict[str, Any]] = []
    provisional: list[dict[str, Any]] = []
    rejected: list[dict[str, Any]] = []
    blocked: list[dict[str, Any]] = []
    for row in accepted:
        if isinstance(row, dict):
            supported.append({"finding_id": row.get("finding_id"), "status": "supported"})
    for row in withheld:
        if not isinstance(row, dict):
            continue
        review = row.get("review") or {}
        status = str(row.get("status") or review.get("verdict") or "unresolved")
        summary = {"finding_id": row.get("finding_id"), "status": status}
        if (
            status in {"contradicted", "rejected", "no_match"}
            or review.get("verdict") == "contradicted"
        ):
            rejected.append(summary)
        else:
            provisional.append(summary)
    verified_ids = {
        row.get("finding_id") for row in reviews if isinstance(row.get("finding_id"), str)
    }
    captured_ids = {
        row.get("finding_id") or row.get("lead_id")
        for row in captured
        if isinstance(row.get("finding_id") or row.get("lead_id"), str)
    }
    unresolved_review_ids = sorted(captured_ids - verified_ids)
    if unresolved_review_ids:
        provisional.extend(
            {"finding_id": item, "status": "not_independently_reviewed"}
            for item in unresolved_review_ids
        )
    run_status = result.get("status")
    if run_status in {"blocked", "failed", "cancelled"}:
        blocked.append({"status": str(run_status), "stage": result.get("blocked_stage")})
    if captured_ids and not unresolved_review_ids:
        review_status = "complete_model_review"
    elif run_status in {"blocked", "failed", "cancelled"}:
        review_status = "blocked_or_incomplete"
    elif not captured_ids:
        review_status = "no_candidates_reported"
    else:
        review_status = "incomplete"
    unknowns: list[str] = []
    for value in (
        result.get("limitations", []) if isinstance(result.get("limitations"), list) else []
    ):
        if isinstance(value, str) and value not in unknowns:
            unknowns.append(value)
    return {
        "captured": captured,
        "supported": supported,
        "provisional": provisional,
        "rejected": rejected,
        "blocked": blocked,
        "independent_review_status": review_status,
        "decision_source": "saved_report_and_journal",
        "unknowns": unknowns,
    }


async def _limited_body(request: Request, maximum: int, *, label: str = "Document") -> bytes:
    length = request.headers.get("content-length")
    if length:
        try:
            if int(length) > maximum:
                raise HTTPException(status_code=413, detail=f"{label} exceeds size limit")
        except ValueError:
            raise HTTPException(status_code=400, detail="Invalid content length") from None
    chunks: list[bytes] = []
    size = 0
    async for chunk in request.stream():
        size += len(chunk)
        if size > maximum:
            raise HTTPException(status_code=413, detail=f"{label} exceeds size limit")
        chunks.append(chunk)
    if not size:
        raise HTTPException(status_code=422, detail=f"Empty {label.casefold()}")
    return b"".join(chunks)


def _document_paths(document_id: str) -> tuple[Path, Path, Path]:
    if not SHA256_RE.fullmatch(document_id):
        raise HTTPException(status_code=404, detail="Document not found")
    root = _data_root()
    directory = _storage_subdirectory(root, "documents")
    return root, directory / f"{document_id}.pdf", directory / f"{document_id}.json"


def _manifest_retrieved_at(manifest: dict[str, Any]) -> datetime:
    value = manifest.get("retrieved_at")
    if not isinstance(value, str):
        raise HTTPException(status_code=503, detail="Document retrieval timestamp is missing")
    try:
        timestamp = datetime.fromisoformat(value)
    except ValueError:
        raise HTTPException(
            status_code=503, detail="Document retrieval timestamp is invalid"
        ) from None
    if timestamp.tzinfo is None or timestamp.utcoffset() is None:
        raise HTTPException(
            status_code=503, detail="Document retrieval timestamp must include a timezone"
        )
    return timestamp


def _load_document(document_id: str) -> tuple[dict[str, Any], Path]:
    _root, pdf_path, manifest_path = _document_paths(document_id)
    try:
        manifest = _read_json(manifest_path, maximum=64_000)
    except (OSError, ValueError, json.JSONDecodeError):
        raise HTTPException(status_code=404, detail="Document not found") from None
    if manifest.get("document_id") != document_id or manifest.get("sha256") != document_id:
        raise HTTPException(status_code=503, detail="Document manifest is invalid")
    if (
        pdf_path.is_symlink()
        or not pdf_path.is_file()
        or pdf_path.stat().st_size > MAX_DOCUMENT_BYTES
    ):
        raise HTTPException(status_code=503, detail="Stored PDF is missing or invalid")
    stored_digest = _sha256_file(pdf_path)
    if stored_digest != document_id:
        raise HTTPException(
            status_code=503, detail="Stored PDF hash does not match its document ID"
        )
    return manifest, pdf_path


def _sha256_file(path: Path) -> str:
    try:
        with path.open("rb") as stream:
            return hashlib.file_digest(stream, "sha256").hexdigest()
    except OSError:
        raise HTTPException(status_code=503, detail="Stored PDF is unavailable") from None


def _assignment_response(
    assignment_id: str,
    saved: dict[str, Any],
) -> dict[str, Any]:
    return {
        "assignment_id": assignment_id,
        "status": saved["status"],
        "assignment": saved["assignment"],
        "assignment_text": saved["assignment_text"],
        "product": saved["product"],
        "cited_sources": saved["cited_sources"],
        "unknowns": saved["unknowns"],
        "documents": saved["documents"],
        "created_at": saved["created_at"],
        "model_calls": 0,
        "external_provider_calls": 0,
    }


@router.get("/runs")
def list_runs(
    request: Request,
    x_workflow_token: Annotated[str | None, Header(alias="X-Showcase-Token")] = None,
) -> dict[str, Any]:
    _authorize(request, x_workflow_token)
    root = _runs_root()
    rows: list[dict[str, Any]] = []
    invalid_artifacts = 0
    if root.is_dir():
        for path in sorted(root.iterdir(), key=lambda item: item.name, reverse=True)[:500]:
            if path.is_symlink() or not path.is_dir() or not RUN_ID_RE.fullmatch(path.name):
                continue
            try:
                result, events, _index, _reviewed, integrity = _validate_artifacts(path)
            except (ValueError, KeyError, TypeError, OSError, AttributeError, json.JSONDecodeError):
                invalid_artifacts += 1
                continue
            product = result.get("product_plan") or {}
            rows.append(
                {
                    "run_id": path.name,
                    "status": result.get("status", "unknown"),
                    "mode": result.get("mode", "unknown"),
                    "manufacturer": product.get("manufacturer"),
                    "family": product.get("family"),
                    "created_at": _created_at(events),
                    "artifact_integrity": integrity,
                    "kind": "research_run",
                }
            )

    data_root = None
    if os.environ.get(DATA_ENV):
        data_root = _configured_root(DATA_ENV)
    jobs_directory = (
        _storage_subdirectory(data_root, "jobs") if data_root and data_root.exists() else None
    )
    if jobs_directory and jobs_directory.is_dir() and not jobs_directory.is_symlink():
        for path in sorted(jobs_directory.glob("*.json"), key=lambda item: item.name, reverse=True)[
            :200
        ]:
            if path.is_symlink() or not RUN_ID_RE.fullmatch(path.stem):
                continue
            try:
                job = _read_json(path, maximum=256_000)
            except (ValueError, OSError, json.JSONDecodeError):
                invalid_artifacts += 1
                continue
            rows.append(
                {
                    "run_id": path.stem,
                    "status": job.get("status", "unknown"),
                    "mode": "local_request_only",
                    "manufacturer": job.get("manufacturer"),
                    "family": job.get("family"),
                    "created_at": job.get("created_at"),
                    "artifact_integrity": "local_request_record",
                    "kind": "research_request",
                }
            )
    if data_root and data_root.is_dir():
        try:
            rows.extend(_investigation_store(request, create=False).list())
        except (OSError, ValueError):
            invalid_artifacts += 1
    rows.sort(key=lambda item: item.get("created_at") or "", reverse=True)
    return {"runs": rows, "invalid_artifact_count": invalid_artifacts}


@router.get("/runs/{run_id}")
def read_run(
    run_id: str,
    request: Request,
    x_workflow_token: Annotated[str | None, Header(alias="X-Showcase-Token")] = None,
) -> dict[str, Any]:
    _authorize(request, x_workflow_token)
    if INVESTIGATION_ID.fullmatch(run_id):
        try:
            return _investigation_store(request, create=False).read(run_id)
        except FileNotFoundError:
            raise HTTPException(status_code=404, detail="Investigation not found") from None
        except (OSError, ValueError):
            raise HTTPException(status_code=503, detail="Investigation record is invalid") from None
    if RUN_ID_RE.fullmatch(run_id) and ".." not in run_id and os.environ.get(DATA_ENV):
        data_root = _configured_root(DATA_ENV)
        job_path = _storage_subdirectory(data_root, "jobs") / f"{run_id}.json"
        if job_path.is_file() and not job_path.is_symlink():
            try:
                return _read_json(job_path, maximum=256_000)
            except (ValueError, OSError, json.JSONDecodeError):
                raise HTTPException(
                    status_code=503, detail="Research request record is invalid"
                ) from None
    _root, run_path = _run_path(run_id)
    try:
        result, events, _index, _reviewed, _integrity = _validate_artifacts(run_path)
        payload = load_run(run_path)
    except (ValueError, KeyError, TypeError, OSError, AttributeError, json.JSONDecodeError):
        raise HTTPException(status_code=503, detail="Research run artifact is invalid") from None
    return {
        "run_id": run_path.name,
        **payload,
        "progress": _progress(events),
        "validation": _validation_summary(result, events),
    }


@router.post("/documents")
async def upload_document(
    request: Request,
    x_workflow_token: Annotated[str | None, Header(alias="X-Showcase-Token")] = None,
    x_filename: Annotated[str | None, Header()] = None,
) -> dict[str, Any]:
    _authorize(request, x_workflow_token)
    if (
        request.headers.get("content-type", "").split(";", 1)[0].strip().casefold()
        != "application/pdf"
    ):
        raise HTTPException(status_code=415, detail="Only PDF manufacturer documents are supported")
    raw = await _limited_body(request, MAX_DOCUMENT_BYTES)
    if not raw.startswith(b"%PDF-"):
        raise HTTPException(status_code=422, detail="Uploaded content is not a PDF")

    def _page_count(payload: bytes) -> int:
        with fitz.open(stream=payload, filetype="pdf") as pdf:
            return pdf.page_count

    try:
        page_count = await run_in_threadpool(_page_count, raw)
    except Exception:
        raise HTTPException(status_code=422, detail="Uploaded PDF cannot be opened") from None
    if page_count > MAX_DOCUMENT_PAGES:
        raise HTTPException(status_code=413, detail="PDF has too many pages")
    provided_name = (
        unquote(x_filename or "manufacturer-document.pdf").replace("\\", "/").split("/")[-1]
    )
    safe_name = "".join(char for char in provided_name if char >= " " and char not in '<>:"|?*')[
        :160
    ]
    if not safe_name.casefold().endswith(".pdf"):
        safe_name = f"{safe_name[:150] or 'manufacturer-document'}.pdf"
    document_id = hashlib.sha256(raw).hexdigest()
    data_root = _data_root(create=True)
    directory = _storage_subdirectory(data_root, "documents", create=True)
    pdf_path = directory / f"{document_id}.pdf"
    manifest_path = directory / f"{document_id}.json"
    if pdf_path.is_symlink() or manifest_path.is_symlink():
        raise HTTPException(status_code=503, detail="Invalid document storage")
    if not pdf_path.exists():
        existing_files = [
            item for item in directory.glob("*.pdf") if item.is_file() and not item.is_symlink()
        ]
        stored_bytes = sum(item.stat().st_size for item in existing_files)
        if (
            len(existing_files) >= MAX_STORED_DOCUMENTS
            or stored_bytes + len(raw) > MAX_TOTAL_STORAGE_BYTES
        ):
            raise HTTPException(status_code=413, detail="Local document storage limit reached")
    if not pdf_path.exists():
        temp_path: Path | None = None
        try:
            with tempfile.NamedTemporaryFile(
                dir=directory, prefix=".upload-", suffix=".tmp", delete=False
            ) as stream:
                temp_path = Path(stream.name)
                stream.write(raw)
                stream.flush()
                os.fsync(stream.fileno())
            os.chmod(temp_path, 0o600)
            os.replace(temp_path, pdf_path)
        except OSError:
            if temp_path is not None:
                temp_path.unlink(missing_ok=True)
            raise HTTPException(status_code=503, detail="Document storage failed") from None
    if _sha256_file(pdf_path) != document_id:
        raise HTTPException(status_code=503, detail="Stored PDF hash does not match its content ID")
    try:
        extraction = await run_in_threadpool(
            extract_document, pdf_path, max_bytes=MAX_DOCUMENT_BYTES
        )
    except DocumentExtractionError as exc:
        pdf_path.unlink(missing_ok=True)
        raise HTTPException(status_code=422, detail=f"PDF extraction failed: {exc.code}") from None
    if extraction.page_count > MAX_DOCUMENT_PAGES:
        pdf_path.unlink(missing_ok=True)
        raise HTTPException(status_code=413, detail="PDF has too many pages")
    manifest = {
        "document_id": document_id,
        "filename": safe_name,
        "sha256": extraction.sha256,
        "byte_length": extraction.byte_length,
        "page_count": extraction.page_count,
        "extraction_status": extraction.status,
        "warnings": list(extraction.warnings),
        "retrieved_at": _now(),
        "source_date": None,
        "source_date_precision": None,
    }
    if not manifest_path.exists():
        _atomic_json(manifest_path, manifest)
    else:
        try:
            manifest = _read_json(manifest_path, maximum=64_000)
        except (ValueError, OSError, json.JSONDecodeError):
            raise HTTPException(status_code=503, detail="Document manifest is invalid") from None
    return {
        "document_id": document_id,
        "filename": manifest.get("filename", safe_name),
        "sha256": document_id,
        "page_count": manifest.get("page_count", extraction.page_count),
        "extraction_status": manifest.get("extraction_status", extraction.status),
        "retrieved_at": manifest.get("retrieved_at"),
        "source_date": None,
        "source_date_precision": None,
        "warnings": manifest.get("warnings", []),
    }


@router.get("/documents/{document_id}")
def read_document(
    document_id: str,
    request: Request,
    x_workflow_token: Annotated[str | None, Header(alias="X-Showcase-Token")] = None,
) -> dict[str, Any]:
    _authorize(request, x_workflow_token)
    manifest, pdf_path = _load_document(document_id)
    try:
        extraction = extract_document(pdf_path, max_bytes=MAX_DOCUMENT_BYTES)
    except DocumentExtractionError as exc:
        raise HTTPException(
            status_code=503, detail=f"Stored PDF extraction failed: {exc.code}"
        ) from None
    remaining = MAX_ASSIGNMENT_TEXT_CHARS
    pages: list[dict[str, Any]] = []
    for page in extraction.pages:
        if remaining <= 0:
            break
        text = page.text[: min(5000, remaining)]
        remaining -= len(text)
        pages.append(
            {
                "page_number": page.page_number,
                "locator": page.locator,
                "text": text,
                "truncated": len(text) < len(page.text),
            }
        )
    return {
        "document_id": document_id,
        "filename": manifest.get("filename"),
        "sha256": manifest.get("sha256"),
        "extraction_status": extraction.status,
        "retrieved_at": manifest.get("retrieved_at"),
        "source_date": manifest.get("source_date"),
        "source_date_precision": manifest.get("source_date_precision"),
        "pages": pages,
        "warnings": manifest.get("warnings", []),
    }


@router.post("/assignments/preview")
async def preview_assignment(
    request: Request,
    x_workflow_token: Annotated[str | None, Header(alias="X-Showcase-Token")] = None,
) -> dict[str, Any]:
    _authorize(request, x_workflow_token)
    raw = await _limited_body(request, MAX_JSON_REQUEST_BYTES, label="Request body")
    try:
        body = AssignmentPreviewRequest.model_validate_json(raw)
    except ValidationError:
        raise HTTPException(status_code=422, detail="Invalid assignment request") from None
    return await run_in_threadpool(_preview_assignment, body)


def _preview_assignment(body: AssignmentPreviewRequest) -> dict[str, Any]:
    if len(set(body.document_ids)) != len(body.document_ids):
        raise HTTPException(status_code=422, detail="Duplicate document IDs are not allowed")
    documents = {}
    manifest_by_id: dict[str, dict[str, Any]] = {}
    for document_id in body.document_ids:
        manifest, pdf_path = _load_document(document_id)
        try:
            extraction = extract_document(pdf_path, max_bytes=MAX_DOCUMENT_BYTES)
        except DocumentExtractionError as exc:
            raise HTTPException(
                status_code=422, detail=f"PDF extraction failed: {exc.code}"
            ) from None
        if extraction.sha256 != document_id:
            raise HTTPException(
                status_code=503, detail="Stored PDF hash does not match its document ID"
            )
        if extraction.page_count > MAX_DOCUMENT_PAGES:
            raise HTTPException(status_code=413, detail="PDF has too many pages")
        documents[document_id] = extraction
        manifest_by_id[document_id] = manifest
    if any(claim.document_id not in documents for claim in body.claims):
        raise HTTPException(
            status_code=422, detail="A product claim references an unselected document"
        )
    retrieved_at_by_document = {
        document_id: _manifest_retrieved_at(manifest)
        for document_id, manifest in manifest_by_id.items()
    }
    try:
        assignment: ProductResearchAssignment = build_product_research_assignment_from_documents(
            documents,
            body.claims,
            manufacturer=body.product.manufacturer,
            product_family=body.product.family,
            instrument_category=body.product.category,
            retrieved_at_by_document=retrieved_at_by_document,
        )
    except (TypeError, ValueError) as exc:
        raise HTTPException(
            status_code=422, detail=f"Assignment validation failed: {exc}"
        ) from None

    cited_sources: list[dict[str, Any]] = []
    for term in (*assignment.terms, *assignment.explicitly_excluded_capabilities):
        citation = term.source
        document_id = citation.local_document_id
        manifest = manifest_by_id.get(document_id or "", {})
        cited_sources.append(
            {
                "document_id": document_id,
                "filename": manifest.get("filename"),
                "page_number": citation.page_number,
                "locator": citation.locator,
                "excerpt": citation.excerpt,
                "term": term.term,
                "kind": term.kind,
                "status": term.status.value,
                "configuration_dependency": term.configuration_dependency,
                "retrieved_at": manifest.get("retrieved_at"),
                "source_date": None,
                "source_date_precision": None,
            }
        )
    assignment_json = assignment.model_dump(mode="json")
    assignment_input = {
        "product": body.product.model_dump(mode="json"),
        "document_ids": list(body.document_ids),
        "claims": [claim.model_dump(mode="json") for claim in body.claims],
        "assignment": assignment_json,
    }
    assignment_id = hashlib.sha256(
        json.dumps(
            assignment_input, sort_keys=True, ensure_ascii=False, separators=(",", ":")
        ).encode()
    ).hexdigest()
    data_root = _data_root(create=True)
    status = "draft_needs_source_terms" if not assignment.terms else "draft_operator_input"
    saved = {
        "assignment_id": assignment_id,
        "status": status,
        "product": body.product.model_dump(mode="json"),
        "document_ids": list(body.document_ids),
        "assignment": assignment_json,
        "assignment_text": assignment.render(),
        "cited_sources": cited_sources,
        "unknowns": [
            *(["No source-backed research terms were supplied."] if not assignment.terms else []),
            *[
                f"Unknown product characteristic: {field}"
                for field in assignment.unknown_capabilities
            ],
            *[
                f"Disputed product characteristic: {field}"
                for field in assignment.disputed_capabilities
            ],
        ],
        "documents": [
            {
                "document_id": document_id,
                "filename": manifest_by_id[document_id]["filename"],
                "sha256": manifest_by_id[document_id]["sha256"],
                "page_count": manifest_by_id[document_id]["page_count"],
                "extraction_status": manifest_by_id[document_id]["extraction_status"],
                "retrieved_at": manifest_by_id[document_id]["retrieved_at"],
                "source_date": None,
                "source_date_precision": None,
            }
            for document_id in body.document_ids
        ],
        "created_at": _now(),
        "inference_calls": 0,
        "external_provider_calls": 0,
    }
    assignment_directory = _storage_subdirectory(data_root, "assignments", create=True)
    assignment_path = assignment_directory / f"{assignment_id}.json"
    if assignment_path.exists():
        try:
            saved = _read_json(assignment_path, maximum=1_000_000)
        except (OSError, ValueError, json.JSONDecodeError):
            raise HTTPException(status_code=503, detail="Saved assignment is invalid") from None
    else:
        _atomic_json(assignment_path, saved)
    return _assignment_response(assignment_id, saved)


@router.get("/assignments/{assignment_id}")
def read_assignment(
    assignment_id: str,
    request: Request,
    x_workflow_token: Annotated[str | None, Header(alias="X-Showcase-Token")] = None,
) -> dict[str, Any]:
    _authorize(request, x_workflow_token)
    if not SHA256_RE.fullmatch(assignment_id):
        raise HTTPException(status_code=404, detail="Research assignment not found")
    data_root = _data_root()
    path = _storage_subdirectory(data_root, "assignments") / f"{assignment_id}.json"
    try:
        saved = _read_json(path, maximum=1_000_000)
    except (OSError, ValueError, json.JSONDecodeError):
        raise HTTPException(status_code=404, detail="Research assignment not found") from None
    if saved.get("assignment_id") != assignment_id:
        raise HTTPException(status_code=503, detail="Saved assignment is invalid")
    return _assignment_response(assignment_id, saved)


@router.post("/research-runs")
async def request_research_run(
    request: Request,
    x_workflow_token: Annotated[str | None, Header(alias="X-Showcase-Token")] = None,
) -> dict[str, Any]:
    _authorize(request, x_workflow_token)
    raw = await _limited_body(request, 16_384, label="Request body")
    try:
        body = ResearchRunRequest.model_validate_json(raw)
    except ValidationError:
        raise HTTPException(status_code=422, detail="Invalid research request") from None
    return await run_in_threadpool(_record_research_request, body)


def _record_research_request(body: ResearchRunRequest) -> dict[str, Any]:
    assignment_id = body.assignment_id
    normalized_limits = body.limits.model_dump(mode="json")
    data_root = _data_root(create=True)
    assignment_path = _storage_subdirectory(data_root, "assignments") / f"{assignment_id}.json"
    try:
        assignment = _read_json(assignment_path, maximum=1_000_000)
    except (OSError, ValueError, json.JSONDecodeError):
        raise HTTPException(status_code=404, detail="Research assignment not found") from None
    identity = hashlib.sha256(
        json.dumps(
            {"assignment_id": assignment_id, "limits": normalized_limits},
            sort_keys=True,
            separators=(",", ":"),
        ).encode()
    ).hexdigest()
    job_id = f"request-{identity}"
    created_at = _now()
    jobs_directory = _storage_subdirectory(data_root, "jobs", create=True)
    job_path = jobs_directory / f"{job_id}.json"
    if job_path.exists():
        try:
            return _read_json(job_path, maximum=256_000)
        except (ValueError, OSError, json.JSONDecodeError):
            raise HTTPException(
                status_code=503, detail="Research request record is invalid"
            ) from None
    product = assignment.get("product", {})
    incomplete_assignment = assignment.get("status") == "draft_needs_source_terms"
    blocked_status = (
        "blocked_assignment_incomplete"
        if incomplete_assignment
        else "blocked_authorization_required"
    )
    blocked_reason = (
        "Add source-backed research terms before starting an investigation."
        if incomplete_assignment
        else "Fresh owner-authorized GPT-6 Luna and public-source budgets are not configured."
    )
    job = {
        "run_id": job_id,
        "assignment_id": assignment_id,
        "status": blocked_status,
        "mode": "local_request_only",
        "manufacturer": product.get("manufacturer"),
        "family": product.get("family"),
        "created_at": created_at,
        "requested_limits": normalized_limits,
        "execution_started": False,
        "resource_usage": {"model_attempts": 0, "external_provider_calls": 0},
        "blocked_reason": blocked_reason,
        "progress": [
            {
                "stage": "authorization",
                "status": "blocked",
                "message": blocked_reason,
                "occurred_at": created_at,
            }
        ],
        "validation": {
            "captured": [],
            "supported": [],
            "provisional": [],
            "rejected": [],
            "blocked": [{"status": blocked_status}],
            "independent_review_status": "not_started",
            "decision_source": "no_research_execution",
            "unknowns": ["Scientific discovery and independent validation have not run."],
        },
    }
    _atomic_json(job_path, job)
    return job


def _load_for_interpretation(document_id: str) -> tuple[DocumentExtraction, datetime]:
    manifest, path = _load_document(document_id)
    extraction = extract_document(path, max_bytes=MAX_DOCUMENT_BYTES)
    if extraction.sha256 != document_id or extraction.page_count > MAX_DOCUMENT_PAGES:
        raise ValueError("stored document changed")
    return extraction, _manifest_retrieved_at(manifest)


def _investigation_store(request: Request, *, create: bool) -> InvestigationStore:
    operations = getattr(request.app.state, "investigation_operations", None)
    if operations is None:
        operations = LiveWorkflowOperations(_load_for_interpretation)
    return InvestigationStore(_data_root(create=create), operations, create=create)


@router.post("/investigations", status_code=201)
async def create_investigation(
    request: Request,
    x_workflow_token: Annotated[str | None, Header(alias="X-Showcase-Token")] = None,
) -> dict[str, Any]:
    _authorize(request, x_workflow_token)
    raw = await _limited_body(request, 16_384, label="Request body")
    try:
        body = InvestigationRequest.model_validate_json(raw)
    except ValidationError:
        raise HTTPException(status_code=422, detail="Invalid investigation request") from None

    def create() -> dict[str, Any]:
        for document_id in body.document_ids:
            _load_document(document_id)
        return _investigation_store(request, create=True).create(body)

    try:
        return await run_in_threadpool(create)
    except (OSError, ValueError):
        raise HTTPException(status_code=503, detail="Investigation storage unavailable") from None


@router.post("/investigations/{run_id}/actions")
async def act_on_investigation(
    run_id: str,
    request: Request,
    x_workflow_token: Annotated[str | None, Header(alias="X-Showcase-Token")] = None,
) -> dict[str, Any]:
    _authorize(request, x_workflow_token)
    raw = await _limited_body(request, 4096, label="Request body")
    try:
        body = InvestigationAction.model_validate_json(raw)
    except ValidationError:
        raise HTTPException(status_code=422, detail="Invalid investigation action") from None

    def act() -> dict[str, Any]:
        return _investigation_store(request, create=False).action(run_id, body)

    try:
        return await run_in_threadpool(act)
    except FileNotFoundError:
        raise HTTPException(status_code=404, detail="Investigation not found") from None
    except ExecutionConflict as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from None
    except (OSError, ValueError):
        raise HTTPException(status_code=503, detail="Investigation record is invalid") from None
