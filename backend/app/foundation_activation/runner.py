"""Reproducible, explicitly invoked live foundation activation session."""

from __future__ import annotations

import hashlib
import json
import os
import re
import tempfile
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any
from uuid import uuid4

from app.discovery.budget import SharedCallBudget
from app.discovery.fetch import DirectFetcher
from app.discovery.models import (
    ExtractRequest,
    OpenAlexWorksRequest,
    SearchRequest,
)
from app.discovery.providers import OpenAlexClient, ParallelClient
from app.foundation_activation.budget import ActivationBudget, ProviderLimit
from app.foundation_activation.documents import (
    DocumentExtraction,
    DocumentPage,
    extract_document,
)
from app.foundation_activation.llm import AzureLLMConfig, AzureStructuredOutputAdapter
from app.foundation_activation.parameter_candidates import generate_parameter_candidates
from app.foundation_activation.persistence import redact_contact_fields
from app.foundation_activation.product import (
    ProductExtractionResult,
    compare_product_requirement,
    extract_product_candidates_from_document,
    validate_product_sentence,
)
from app.foundation_activation.research import (
    ResearchActivationPlan,
    ResearchActivationResult,
    run_research_activation,
)
from app.product_intelligence.models import ParameterObservation

WORKTREE_ROOT = Path(__file__).resolve().parents[3]
PROJECT_ROOT = WORKTREE_ROOT
AJA_PRODUCT_URL = "https://www.ajaint.com/system-atcflagship"
AJA_BROCHURE_URL = "https://www.ajaint.com/s/ATC-Series-Brochure.pdf"
IIT_EQUIPMENT_URL = (
    "https://www.iitbnf.iitb.ac.in/iitbnf/infrastructure/equipment_details.php?machid=196"
)


def _dotenv(path: Path) -> dict[str, str]:
    values: dict[str, str] = {}
    for line in path.read_text(encoding="utf-8").splitlines():
        stripped = line.strip()
        if not stripped or stripped.startswith("#") or "=" not in stripped:
            continue
        key, value = stripped.split("=", 1)
        value = value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in {"'", '"'}:
            value = value[1:-1]
        values[key.strip()] = value
    return values


def _safe_json(path: Path, value: Any) -> None:
    def sanitize(item: Any) -> Any:
        if isinstance(item, str):
            return redact_contact_fields(item)[0]
        if isinstance(item, list):
            return [sanitize(value) for value in item]
        if isinstance(item, dict):
            return {key: sanitize(value) for key, value in item.items()}
        return item

    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps(sanitize(value), ensure_ascii=False, sort_keys=True, indent=2, default=str)
        + "\n",
        encoding="utf-8",
    )


def _redact_document_payload(value: Any) -> tuple[Any, bool]:
    changed = False
    if isinstance(value, str):
        return redact_contact_fields(value)
    if isinstance(value, list):
        result = []
        for item in value:
            sanitized, redacted = _redact_document_payload(item)
            result.append(sanitized)
            changed = changed or redacted
        return result, changed
    if isinstance(value, dict):
        result = {}
        for key, item in value.items():
            sanitized, redacted = _redact_document_payload(item)
            result[key] = sanitized
            changed = changed or redacted
        return result, changed
    return value, False


def _load_sanitized_document(path: Path) -> DocumentExtraction:
    payload = json.loads(path.read_text(encoding="utf-8"))
    return DocumentExtraction.model_validate(payload["document"])


def _cp4_product_absence_scan(root_dir: Path = WORKTREE_ROOT) -> dict[str, Any]:
    """Search the scoped frozen CP4 text corpus and retain exact matching locators."""
    scope = (
        root_dir / "experiments/integration_inputs/cp4",
        root_dir / "experiments/integration_results",
    )
    extensions = {".json", ".jsonl", ".csv", ".md", ".txt"}
    pattern = re.compile(
        r"\bAJA\b.{0,120}\b(?:ATC|PVD|sputter(?:ing)?)\b|"
        r"\bATC\s*(?:Flagship|[- ]?1800|[- ]?2000|[- ]?2200)\b",
        re.IGNORECASE,
    )
    files_scanned = 0
    matches: list[dict[str, Any]] = []
    for root in scope:
        if not root.exists():
            continue
        for path in sorted(root.rglob("*")):
            if not path.is_file() or path.is_symlink() or path.suffix.casefold() not in extensions:
                continue
            try:
                content = path.read_text(encoding="utf-8")
            except (OSError, UnicodeError):
                continue
            files_scanned += 1
            for line_no, line in enumerate(content.splitlines(), start=1):
                if pattern.search(line):
                    matches.append(
                        {
                            "path": str(path.relative_to(root_dir)),
                            "line": line_no,
                            "matched_text": line[:240],
                        }
                    )
    return {
        "scope": [str(path.relative_to(root_dir)) for path in scope],
        "files_scanned": files_scanned,
        "matches": matches,
        "result": "matches_found" if matches else "no_matching_AJA_ATC_product_records",
    }


class ActivationSession:
    """One process and one atomic ledger for all bounded calls in an activation."""

    def __init__(
        self,
        *,
        output_root: Path | None = None,
        resume_run_id: str | None = None,
        prior_direct_attempts: int = 0,
        bounded_brochure_validation: bool = False,
    ) -> None:
        # Historical activation predates the Luna-only research workflow.
        # It is not the application runtime and requires explicit opt-in.
        legacy_env = os.environ.get("SCIENTRA_LEGACY_ACTIVATION_ENV")
        if not legacy_env:
            raise ValueError("Historical activation disabled; use the Luna research workflow")
        legacy_path = Path(legacy_env)
        credentials = _dotenv(legacy_path)
        self.source_run_id = resume_run_id if bounded_brochure_validation else None
        self.run_id = (None if bounded_brochure_validation else resume_run_id) or (
            f"activation-{datetime.now(UTC).strftime('%Y%m%dT%H%M%SZ')}-{uuid4().hex[:8]}"
        )
        self.output_root = output_root or WORKTREE_ROOT / "experiments" / "foundation_activation"
        self.run_dir = self.output_root / "runs" / self.run_id
        self.sources_dir = self.output_root / "sources" / self.run_id
        self.run_dir.mkdir(parents=True, exist_ok=True)
        self.sources_dir.mkdir(parents=True, exist_ok=True)
        self.bounded_brochure_validation = bounded_brochure_validation
        self.product_extraction_max_requests = 48 if bounded_brochure_validation else 12
        self.parameter_proposal_calls = 0
        self.budget = ActivationBudget(
            ceiling_usd=Decimal("0.07") if bounded_brochure_validation else Decimal("0.25"),
            limits={
                "parallel_search": ProviderLimit(calls=3, units=3),
                "parallel_extract": ProviderLimit(calls=5, units=5),
                "openalex": ProviderLimit(calls=6, units=6),
                "azure_llm": ProviderLimit(
                    calls=self.product_extraction_max_requests,
                    units=self.product_extraction_max_requests,
                ),
                "direct_http": ProviderLimit(calls=15, units=15),
            },
        )
        if prior_direct_attempts:
            if bounded_brochure_validation:
                raise ValueError(
                    "bounded validation uses a new run ledger; prior source calls are not replayed"
                )
            self.budget.record_prior_usage(
                "direct_http",
                calls=prior_direct_attempts,
                units=prior_direct_attempts,
                amount_usd=Decimal("0"),
                source="source_manifest.json direct_http_calls",
            )
        if bounded_brochure_validation:
            self.parallel = None
            self.openalex = None
            self.direct_fetcher = None
        else:
            provider_budget = SharedCallBudget(14)
            self.parallel = ParallelClient(
                api_key=credentials["PARALLEL_API_KEY"],
                budget=provider_budget,
                max_retries=0,
            )
            self.openalex = OpenAlexClient(
                api_key=credentials.get("OPENALEX_API_KEY"),
                budget=provider_budget,
                max_retries=0,
            )
            self.direct_fetcher = DirectFetcher(
                budget=SharedCallBudget(15),
                max_bytes=25_000_000,
                max_redirects=5,
            )
        self.azure_config = AzureLLMConfig.from_environment(dotenv_path=legacy_path, environ={})
        self.azure = AzureStructuredOutputAdapter(self.azure_config, self.budget)
        self.staged_documents: dict[str, DocumentExtraction] = {}
        self.research_result: ResearchActivationResult | None = None
        self.product_result: ProductExtractionResult | None = None
        self.product_provider_extract: ResearchActivationResult | None = None
        self._source_results: dict[str, Any] = {}
        if resume_run_id:
            self._load_frozen_sources()

    def _load_frozen_sources(self) -> None:
        source_run_id = self.source_run_id or self.run_id
        manifest_path = self.output_root / "runs" / source_run_id / "source_manifest.json"
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        copied_sources: list[dict[str, Any]] = []
        for index, source in enumerate(manifest.get("sources", [])):
            snapshot = source.get("snapshot_file")
            if not source.get("accepted_as_evidence") or not snapshot:
                copied_sources.append(source)
                continue
            source_path = self.output_root / snapshot
            if source_path.suffix == ".json":
                stored_hash = hashlib.sha256(source_path.read_bytes()).hexdigest()
                if source.get("stored_snapshot_sha256") != stored_hash:
                    raise ValueError(f"saved sanitized source hash mismatch: {snapshot}")
                document = _load_sanitized_document(source_path)
                if document.sha256 != source.get("sha256"):
                    raise ValueError(f"saved source original hash mismatch: {snapshot}")
            else:
                # Legacy source files are decoded locally, redacted, then retained as
                # page JSON before they can be sent to any extraction adapter.
                if source_path.suffix.casefold() in {".txt", ".md"}:
                    text = source_path.read_text(encoding="utf-8", errors="replace")
                    pages = _markdown_pages(text)
                    document = DocumentExtraction(
                        source_url=source.get("final_url"),
                        local_path=str(source_path.resolve()),
                        media_type=(
                            "text/markdown"
                            if source_path.suffix.casefold() == ".md"
                            else "text/plain"
                        ),
                        sha256=str(source.get("sha256") or ""),
                        byte_length=int(source.get("byte_length") or source_path.stat().st_size),
                        status="extracted_from_sanitized_text_snapshot",
                        pages=pages,
                        page_count=len(pages),
                    )
                else:
                    document = extract_document(source_path, source_url=source.get("final_url"))
                safe_pages, redacted = _redact_document_payload(
                    [page.model_dump(mode="json") for page in document.pages]
                )
                if self.bounded_brochure_validation:
                    sanitized_path = self.sources_dir / f"frozen-source-{index}.pages.json"
                    document = document.model_copy(
                        update={
                            "local_path": str(sanitized_path.resolve()),
                            "pages": tuple(
                                DocumentPage.model_validate(page) for page in safe_pages
                            ),
                        }
                    )
                    _safe_json(
                        sanitized_path,
                        {
                            "document": document.model_dump(mode="json"),
                            "original_sha256": source.get("sha256"),
                            "redaction_applied": redacted,
                            "snapshot_kind": "sanitized_extracted_pages",
                            "source_run_id": source_run_id,
                        },
                    )
                    copied_source = dict(source)
                    copied_source["snapshot_file"] = str(
                        sanitized_path.relative_to(self.output_root)
                    )
                    copied_source["stored_snapshot_sha256"] = hashlib.sha256(
                        sanitized_path.read_bytes()
                    ).hexdigest()
                    copied_source["redaction_applied"] = redacted
                    copied_source["snapshot_kind"] = "sanitized_extracted_pages"
                    copied_sources.append(copied_source)
            self.staged_documents[source["requested_url"]] = document
        if self.bounded_brochure_validation:
            _safe_json(
                self.run_dir / "source_manifest.json",
                {
                    **manifest,
                    "run_id": self.run_id,
                    "source_run_id": source_run_id,
                    "sources": copied_sources,
                },
            )

    def _require_saved_source_validation_mode(self, action: str) -> None:
        if self.bounded_brochure_validation:
            raise RuntimeError(
                f"{action} is disabled in bounded brochure validation; "
                "resume frozen sources and use only full-document extraction or capped alignment"
            )

    def retry_public_brochure_with_bounded_size(self) -> dict[str, Any]:
        """Retry only the public brochure whose first response exceeded the 2 MB cap."""
        self._require_saved_source_validation_mode("live source retrieval")
        local_fetcher = DirectFetcher(
            budget=SharedCallBudget(11), max_bytes=25_000_000, max_redirects=5
        )
        fetched = run_research_activation(
            ResearchActivationPlan(direct_urls=(AJA_BROCHURE_URL,)),
            openalex_client=self.openalex,
            parallel_client=self.parallel,
            direct_fetcher=local_fetcher,
            budget=self.budget,
        )
        if not fetched.direct_results:
            raise RuntimeError("the public brochure retry produced no HTTP result")
        result = fetched.direct_results[0]
        if not result.accepted_as_evidence or not result.body:
            return {
                "accepted_as_evidence": False,
                "status_code": result.status_code,
                "reason": result.reason,
                "final_url": result.final_url,
            }
        with tempfile.TemporaryDirectory(prefix="scientra-source-stage-") as scratch:
            temp_path = Path(scratch) / "brochure.pdf"
            temp_path.write_bytes(result.body)
            extracted = extract_document(temp_path, source_url=result.final_url)
        path = self.sources_dir / "brochure-bounded-retry.pages.json"
        safe_pages, redacted = _redact_document_payload(
            [page.model_dump(mode="json") for page in extracted.pages]
        )
        document = extracted.model_copy(
            update={
                "local_path": str(path.resolve()),
                "pages": tuple(DocumentPage.model_validate(page) for page in safe_pages),
            }
        )
        _safe_json(
            path,
            {
                "document": document.model_dump(mode="json"),
                "original_sha256": extracted.sha256,
                "original_byte_length": extracted.byte_length,
                "redaction_applied": redacted,
                "snapshot_kind": "sanitized_extracted_pages",
            },
        )
        stored_sha256 = hashlib.sha256(path.read_bytes()).hexdigest()
        self.staged_documents[AJA_BROCHURE_URL] = document
        manifest_path = self.run_dir / "source_manifest.json"
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        manifest["sources"].append(
            {
                "requested_url": AJA_BROCHURE_URL,
                "final_url": result.final_url,
                "status_code": result.status_code,
                "accepted_as_evidence": True,
                "byte_length": len(result.body),
                "sha256": document.sha256,
                "stored_snapshot_sha256": stored_sha256,
                "redaction_applied": redacted,
                "snapshot_file": str(path.relative_to(self.output_root)),
                "media_type": document.media_type,
                "page_count": document.page_count,
                "extraction_status": document.status,
                "retrieval_label": "direct_http_retry_after_size_cap_increase",
            }
        )
        manifest["direct_http_calls"] = self.budget.snapshot().provider_calls["direct_http"]
        _safe_json(manifest_path, manifest)
        return {
            "accepted_as_evidence": True,
            "final_url": result.final_url,
            "byte_length": len(result.body),
            "sha256": extracted.sha256,
            "stored_snapshot_sha256": stored_sha256,
            "redaction_applied": redacted,
            "page_count": document.page_count,
            "snapshot_file": str(path.relative_to(self.output_root)),
        }

    def extract_official_source_text(self) -> dict[str, Any]:
        """Snapshot the official source through Parallel if direct retrieval is blocked."""
        self._require_saved_source_validation_mode("provider extraction")
        urls = tuple(
            url for url in (AJA_PRODUCT_URL, AJA_BROCHURE_URL) if url not in self.staged_documents
        )
        if not urls:
            return {"status": "direct_snapshots_available", "urls": []}
        plan = ResearchActivationPlan(
            parallel_extract=(
                ExtractRequest(
                    urls=urls,
                    objective=(
                        "Return the original AJA ATC Flagship product specifications, exact model "
                        "assignments, numerical ranges, optional modules, and stated dependencies."
                    ),
                    max_chars_total=30_000,
                    advanced_settings={"full_content": True},
                ),
            )
        )
        extracted = run_research_activation(
            plan,
            openalex_client=self.openalex,
            parallel_client=self.parallel,
            direct_fetcher=self.direct_fetcher,
            budget=self.budget,
        )
        rows: list[dict[str, Any]] = []
        for response in extracted.provider_responses:
            for hit in response.hits:
                full = hit.provider_metadata.get("full_content")
                if not isinstance(full, str) or not full.strip():
                    rows.append(
                        {"url": hit.url, "title": hit.title, "full_content_available": False}
                    )
                    continue
                original_text = full
                digest = hashlib.sha256(original_text.encode("utf-8")).hexdigest()
                text, redacted = redact_contact_fields(original_text)
                source_key = hashlib.sha256(hit.url.encode("utf-8")).hexdigest()[:12]
                text_path = self.sources_dir / f"parallel-extract-{source_key}.md"
                text_path.write_text(text, encoding="utf-8")
                stored_digest = hashlib.sha256(text_path.read_bytes()).hexdigest()
                pages = _markdown_pages(text)
                document = DocumentExtraction(
                    source_url=hit.url,
                    local_path=str(text_path.resolve()),
                    media_type="text/markdown; retrieval=parallel_extract",
                    sha256=digest,
                    byte_length=len(original_text.encode("utf-8")),
                    status="provider_extracted_full_content",
                    pages=pages,
                    page_count=len(pages),
                )
                if hit.url == AJA_BROCHURE_URL:
                    self.staged_documents[AJA_BROCHURE_URL] = document
                elif hit.url == AJA_PRODUCT_URL:
                    self.staged_documents[AJA_PRODUCT_URL] = document
                rows.append(
                    {
                        "url": hit.url,
                        "title": hit.title,
                        "full_content_available": True,
                        "retrieval_route": "parallel_extract",
                        "content_sha256": digest,
                        "original_byte_length": len(original_text.encode("utf-8")),
                        "stored_byte_length": len(text.encode("utf-8")),
                        "stored_content_sha256": stored_digest,
                        "contact_fields_redacted": redacted,
                        "snapshot_file": str(text_path.relative_to(self.output_root)),
                        "locators": [page.locator for page in pages],
                    }
                )
        _safe_json(self.run_dir / "provider_source_snapshots.json", rows)
        self.product_provider_extract = extracted
        return {"status": "provider_extracted", "sources": rows}

    def stage_official_sources(self) -> dict[str, Any]:
        """Directly retrieve and hash the two manufacturer sources and IIT control."""
        self._require_saved_source_validation_mode("source staging")
        if self._source_results:
            raise RuntimeError("official sources were already staged in this session")
        plan = ResearchActivationPlan(
            direct_urls=(AJA_PRODUCT_URL, AJA_BROCHURE_URL, IIT_EQUIPMENT_URL)
        )
        result = run_research_activation(
            plan,
            openalex_client=self.openalex,
            parallel_client=self.parallel,
            direct_fetcher=self.direct_fetcher,
            budget=self.budget,
        )
        rows: list[dict[str, Any]] = []
        for index, fetched in enumerate(result.direct_results, start=1):
            if not fetched.accepted_as_evidence or not fetched.body:
                rows.append(
                    {
                        "requested_url": fetched.requested_url,
                        "final_url": fetched.final_url,
                        "status_code": fetched.status_code,
                        "reason": fetched.reason,
                        "accepted_as_evidence": False,
                    }
                )
                continue
            extension = ".pdf" if fetched.body.startswith(b"%PDF-") else ".html"
            with tempfile.TemporaryDirectory(prefix="scientra-source-stage-") as scratch:
                temp_path = Path(scratch) / f"source{extension}"
                temp_path.write_bytes(fetched.body)
                extracted = extract_document(temp_path, source_url=fetched.final_url)
            raw_pages = [page.model_dump(mode="json") for page in extracted.pages]
            safe_pages, redacted = _redact_document_payload(raw_pages)
            source_path = self.sources_dir / f"source-{index}.pages.json"
            document = extracted.model_copy(
                update={
                    "local_path": str(source_path.resolve()),
                    "pages": tuple(DocumentPage.model_validate(page) for page in safe_pages),
                }
            )
            serialized_document = document.model_dump(mode="json")
            snapshot_payload = {
                "document": serialized_document,
                "original_sha256": extracted.sha256,
                "original_byte_length": extracted.byte_length,
                "redaction_applied": redacted,
                "snapshot_kind": "sanitized_extracted_pages",
            }
            _safe_json(source_path, snapshot_payload)
            stored_sha256 = hashlib.sha256(source_path.read_bytes()).hexdigest()
            self.staged_documents[fetched.requested_url] = document
            rows.append(
                {
                    "requested_url": fetched.requested_url,
                    "final_url": fetched.final_url,
                    "status_code": fetched.status_code,
                    "accepted_as_evidence": True,
                    "content_type": fetched.headers.get("Content-Type")
                    or fetched.headers.get("content-type"),
                    "byte_length": len(fetched.body),
                    "sha256": extracted.sha256,
                    "stored_snapshot_sha256": stored_sha256,
                    "redaction_applied": redacted,
                    "snapshot_kind": "sanitized_extracted_pages",
                    "snapshot_file": str(source_path.relative_to(self.output_root)),
                    "media_type": document.media_type,
                    "page_count": document.page_count,
                    "extraction_status": document.status,
                    "pages": [
                        {
                            "page_number": page.page_number,
                            "locator": page.locator,
                            "title": page.title,
                            "text": page.text,
                        }
                        for page in document.pages
                    ],
                }
            )
            self._source_results[fetched.requested_url] = fetched
        manifest = {
            "run_id": self.run_id,
            "status": "live_source_snapshot",
            "retrieved_at": datetime.now(UTC).isoformat(),
            "cp4_absence_check": _cp4_product_absence_scan(),
            "sources": rows,
            "direct_http_calls": self.budget.snapshot().provider_calls["direct_http"],
        }
        _safe_json(self.run_dir / "source_manifest.json", manifest)
        return manifest

    def document(self, source_url: str) -> DocumentExtraction:
        try:
            return self.staged_documents[source_url]
        except KeyError:
            raise ValueError("source URL is not a successfully staged document") from None

    def extract_product_profile(self, *, model_name: str = "ATC-1800") -> ProductExtractionResult:
        if self.product_result is not None and self.product_result.candidates:
            raise RuntimeError("product extraction already ran in this session")
        document = self.staged_documents.get(AJA_BROCHURE_URL)
        if document is None:
            document = self.document(AJA_PRODUCT_URL)
        if not document.pages:
            raise ValueError("the official source has no extractable text pages")
        self.product_result = extract_product_candidates_from_document(
            document,
            manufacturer="AJA International",
            model_name=model_name,
            adapter=self.azure,
            max_requests=self.product_extraction_max_requests,
        )
        _safe_json(
            self.run_dir / "product_extraction.json",
            self.product_result.model_dump(mode="json"),
        )
        return self.product_result

    def extract_product_profile_pages(self) -> tuple[ProductExtractionResult, ...]:
        """Extract from the complete frozen brochure with a bounded request cap."""
        document = self.document(AJA_BROCHURE_URL)
        if not document.pages:
            raise ValueError("the official source has no extractable text pages")
        # Process every positioned block once. The extractor can identify model names
        # from each block; slicing pages by target used to drop tables and later pages.
        result = extract_product_candidates_from_document(
            document,
            manufacturer="AJA International",
            model_name="ATC Flagship Series",
            adapter=self.azure,
            max_requests=self.product_extraction_max_requests,
        )
        results = [result]
        self.product_result = result
        _safe_json(
            self.run_dir / "product_extraction_pages.json",
            [item.model_dump(mode="json") for item in results],
        )
        return tuple(results)

    def run_discovery(self) -> dict[str, Any]:
        """Issue capped live Search, OpenAlex and Extract requests from the new profile."""
        self._require_saved_source_validation_mode("discovery")
        if self.product_result is None:
            raise RuntimeError("extract the new product profile before research discovery")
        if self.research_result is not None:
            raise RuntimeError("research discovery already ran in this session")
        search_plan = (
            SearchRequest(
                objective=(
                    "Find original experimental thin film work relevant to AJA ATC vacuum "
                    "deposition capabilities."
                ),
                search_queries=("ATC Flagship thin film research",),
                mode="fast",
            ),
            SearchRequest(
                objective=(
                    "Find original studies using electron beam and thermal evaporation for thin "
                    "film deposition."
                ),
                search_queries=("electron beam evaporation thin films",),
                mode="fast",
            ),
            SearchRequest(
                objective=(
                    "Find official IIT Bombay nanofabrication facility or researcher pages "
                    "connected to thin film research."
                ),
                search_queries=("IIT Bombay nanofabrication thin films",),
                mode="fast",
            ),
        )
        openalex_plan = tuple(
            OpenAlexWorksRequest(search=query, per_page=25)
            for query in (
                "electron beam evaporation thin films",
                "thermal evaporation semiconductor thin films",
                "vacuum evaporation thin film deposition",
                "RF sputtering thin films",
                "sputtered oxide semiconductor films",
                "IIT Bombay thin film deposition",
            )
        )
        discovery_plan = ResearchActivationPlan(
            parallel_search=search_plan,
            openalex=openalex_plan,
        )
        discovery = run_research_activation(
            discovery_plan,
            openalex_client=self.openalex,
            parallel_client=self.parallel,
            direct_fetcher=self.direct_fetcher,
            budget=self.budget,
        )
        unique_urls: list[str] = []
        hit_rows: list[dict[str, Any]] = []
        for response in discovery.provider_responses:
            for hit in response.hits:
                metadata = {
                    key: value
                    for key, value in hit.provider_metadata.items()
                    if key != "full_content"
                }
                full_content = hit.provider_metadata.get("full_content")
                if isinstance(full_content, str) and full_content.strip():
                    digest = hashlib.sha256(full_content.encode("utf-8")).hexdigest()
                    safe_content, redacted = redact_contact_fields(full_content)
                    content_path = self.sources_dir / f"provider-full-{digest[:16]}.md"
                    content_path.write_text(safe_content, encoding="utf-8")
                    stored_digest = hashlib.sha256(content_path.read_bytes()).hexdigest()
                    metadata["full_content_sha256"] = digest
                    metadata["full_content_snapshot"] = str(
                        content_path.relative_to(self.output_root)
                    )
                    metadata["stored_content_sha256"] = stored_digest
                    metadata["contact_fields_redacted"] = redacted
                    metadata["stored_content_sha256"] = stored_digest
                    metadata["contact_fields_redacted"] = redacted
                hit_rows.append(
                    {
                        "provider": response.provider,
                        "url": hit.url,
                        "title": hit.title,
                        "published_at": hit.published_at,
                        "excerpts": list(hit.excerpts),
                        "provider_metadata": metadata,
                    }
                )
                if hit.url.startswith("https://") and hit.url not in unique_urls:
                    unique_urls.append(hit.url)
        extracts: tuple[Any, ...] = ()
        if unique_urls:
            selected_urls = tuple(unique_urls[:3])
            extract_plan = ResearchActivationPlan(
                parallel_extract=(
                    ExtractRequest(
                        urls=selected_urls,
                        objective=(
                            "Extract the original experimental methods, performed deposition "
                            "technique, materials, sample dimensions, temperature, pressure and "
                            "source power. Do not infer equipment ownership or purchase intent."
                        ),
                        max_chars_total=20_000,
                        advanced_settings={"full_content": True},
                    ),
                )
            )
            extracted = run_research_activation(
                extract_plan,
                openalex_client=self.openalex,
                parallel_client=self.parallel,
                direct_fetcher=self.direct_fetcher,
                budget=self.budget,
            )
            extracts = extracted.provider_responses
            discovery = ResearchActivationResult(
                observations=discovery.observations + extracted.observations,
                provider_responses=discovery.provider_responses + extracted.provider_responses,
                direct_results=discovery.direct_results,
                failures=discovery.failures + extracted.failures,
                replay=False,
                provider_call_counts={
                    key: discovery.provider_call_counts.get(key, 0)
                    + extracted.provider_call_counts.get(key, 0)
                    for key in (
                        "parallel_search",
                        "parallel_extract",
                        "openalex",
                        "direct_http",
                    )
                },
                extract_url_units=extracted.extract_url_units,
            )
        self.research_result = discovery
        _safe_json(
            self.run_dir / "discovery_candidates.json",
            {
                "run_id": self.run_id,
                "status": "candidate_results_before_sample_freeze",
                "provider_hits": hit_rows,
                "provider_response_count": len(discovery.provider_responses),
                "parallel_extract_response_count": len(extracts),
                "failures": [item.model_dump(mode="json") for item in discovery.failures],
                "candidate_urls_for_human_sample_freeze": unique_urls,
            },
        )
        return json.loads((self.run_dir / "discovery_candidates.json").read_text())

    def fetch_selected_originals(self, urls: tuple[str, ...]) -> ResearchActivationResult:
        self._require_saved_source_validation_mode("original-source retrieval")
        if not 1 <= len(urls) <= 5:
            raise ValueError("freeze between one and five original-source URLs")
        if self.research_result is None:
            raise RuntimeError("run discovery and freeze the sample first")
        plan = ResearchActivationPlan(direct_urls=urls)
        fetched = run_research_activation(
            plan,
            openalex_client=self.openalex,
            parallel_client=self.parallel,
            direct_fetcher=self.direct_fetcher,
            budget=self.budget,
        )
        self.research_result = ResearchActivationResult(
            observations=self.research_result.observations + fetched.observations,
            provider_responses=self.research_result.provider_responses,
            direct_results=self.research_result.direct_results + fetched.direct_results,
            failures=self.research_result.failures + fetched.failures,
            replay=False,
            provider_call_counts={
                key: self.research_result.provider_call_counts.get(key, 0)
                + fetched.provider_call_counts.get(key, 0)
                for key in ("parallel_search", "parallel_extract", "openalex", "direct_http")
            },
            extract_url_units=self.research_result.extract_url_units,
        )
        return fetched

    def freeze_work_sample(self, selected_urls: tuple[str, ...]) -> dict[str, Any]:
        """Freeze unique provider-discovered works before methodology or alignment review."""
        self._require_saved_source_validation_mode("provider-discovery sample freeze")
        if self.research_result is None:
            raise RuntimeError("run discovery before freezing the scientific sample")
        if len(selected_urls) != 5 or len(set(selected_urls)) != 5:
            raise ValueError("the frozen activation sample must contain five unique URLs")
        candidate_rows = {
            hit.url: (response.provider, hit)
            for response in self.research_result.provider_responses
            for hit in response.hits
        }
        unknown = sorted(set(selected_urls) - set(candidate_rows))
        if unknown:
            raise ValueError("sample URLs must come from the retained live discovery candidates")
        cp4_path = WORKTREE_ROOT / "experiments/integration_inputs/cp4/evidence/research.json"
        cp4_rows = json.loads(cp4_path.read_text(encoding="utf-8"))
        historical_dois = {
            str(row.get("doi", "")).casefold().rstrip("/")
            for row in cp4_rows
            if isinstance(row, dict) and row.get("doi")
        }
        sample: list[dict[str, Any]] = []
        for url in selected_urls:
            provider, hit = candidate_rows[url]
            doi = str(hit.provider_metadata.get("doi") or url)
            sample.append(
                {
                    "provider": provider,
                    "url": url,
                    "doi": doi,
                    "title": hit.title,
                    "published_at": hit.published_at,
                    "historical_cp4_match": doi.casefold().rstrip("/") in historical_dois,
                    "selection_status": "frozen_candidate",
                }
            )
        frozen = {
            "run_id": self.run_id,
            "frozen_at": datetime.now(UTC).isoformat(),
            "selection_rule": (
                "Human-selected unique works from retained live search/OpenAlex candidates."
            ),
            "historical_cp4_doi_count": len(historical_dois),
            "selected_count": len(sample),
            "new_to_cp4_count": sum(not row["historical_cp4_match"] for row in sample),
            "sample": sample,
            "scoring_started": False,
        }
        _safe_json(self.run_dir / "frozen_work_sample.json", frozen)
        return frozen

    def validate_claim(self, *, sentence: str, source_excerpt: str, locator: str) -> dict[str, Any]:
        self._require_saved_source_validation_mode("claim validation")
        result = validate_product_sentence(
            claim_sentence=sentence,
            evidence_excerpt=source_excerpt,
            evidence_locator=locator,
            adapter=self.azure,
        )
        return result.model_dump(mode="json")

    def generate_parameter_candidates(
        self,
        research_parameters: tuple[ParameterObservation, ...],
        product_parameters: tuple[ParameterObservation, ...],
        *,
        manually_reviewed_pairs: frozenset[tuple[str, str]] = frozenset(),
    ) -> dict[str, Any]:
        """Generate offline plausible parameter pairs; never creates alignments."""
        result = generate_parameter_candidates(
            research_parameters,
            product_parameters,
            manually_reviewed_pairs=manually_reviewed_pairs,
        )
        return result.model_dump(mode="json")

    def propose_alignment(
        self,
        research: ParameterObservation,
        product: ParameterObservation,
        *,
        configuration_available: bool | None = None,
    ) -> dict[str, Any]:
        """Require an offline same-quantity candidate before any bounded Azure call.

        Pair submission is available only in the separate approved brochure mode and
        is capped at four submissions within the session's shared $0.07 ceiling.
        """
        generated = generate_parameter_candidates((research,), (product,))
        candidate = generated.candidates[0] if generated.candidates else None
        if candidate is None:
            return {
                "generated": generated.model_dump(mode="json"),
                "submitted": False,
                "reason": "pair excluded by offline canonical, subject, unit, or context gates",
            }
        if not self.bounded_brochure_validation:
            return {
                "generated": generated.model_dump(mode="json"),
                "submitted": False,
                "reason": "Azure alignment requires --approve-bounded-brochure-validation",
            }
        if self.parameter_proposal_calls >= 4:
            raise RuntimeError("approved parameter proposal limit of four submissions is exhausted")
        self.parameter_proposal_calls += 1
        result = compare_product_requirement(
            research,
            product,
            adapter=self.azure,
            configuration_available=configuration_available,
        )
        return {
            "generated": generated.model_dump(mode="json"),
            "submitted": True,
            "submission_number": self.parameter_proposal_calls,
            "comparison": result.model_dump(mode="json"),
        }

    def save_usage(self) -> dict[str, Any]:
        snapshot = self.budget.snapshot()
        report = {
            "run_id": self.run_id,
            "source_run_id": self.source_run_id,
            "ceiling_usd": snapshot.ceiling_usd,
            "conservatively_settled_usd": snapshot.actual_usd,
            "outstanding_usd": snapshot.outstanding_usd,
            "provider_calls": snapshot.provider_calls,
            "provider_units": snapshot.provider_units,
            "provider_conservative_cost_usd": snapshot.provider_actual_usd,
            "reservation_history": self.budget.history(),
            "provider_retry_limits": {"parallel": 0, "openalex": 0},
            "azure_llm_call_limit": self.product_extraction_max_requests,
            "bounded_brochure_validation": self.bounded_brochure_validation,
            "replay": False,
        }
        _safe_json(self.run_dir / "usage_ledger.json", report)
        return report

    def session_summary(self) -> dict[str, Any]:
        return {
            "run_id": self.run_id,
            "source_run_id": self.source_run_id,
            "run_dir": str(self.run_dir),
            "source_manifest": str(self.run_dir / "source_manifest.json"),
            "provider_calls": self.budget.snapshot().provider_calls,
            "conservatively_settled_usd": self.budget.snapshot().actual_usd,
        }


def start_interactive_live_session(
    *, bounded_brochure_validation: bool = False
) -> ActivationSession:
    """Start the approved, budgeted source snapshot phase for the local CLI."""
    if os.environ.get("SCIENTRA_ACTIVATION_LIVE") != "1":
        raise RuntimeError("set SCIENTRA_ACTIVATION_LIVE=1 and pass --live to enable calls")
    if bounded_brochure_validation:
        raise RuntimeError(
            "bounded brochure validation requires --resume-run-id and saved sanitized sources"
        )
    session = ActivationSession(bounded_brochure_validation=bounded_brochure_validation)
    session.stage_official_sources()
    return session


def resume_interactive_live_session(
    *,
    run_id: str,
    prior_direct_attempts: int,
    bounded_brochure_validation: bool = False,
) -> ActivationSession:
    """Resume one artifact run while preserving its prior direct HTTP call count."""
    if os.environ.get("SCIENTRA_ACTIVATION_LIVE") != "1":
        raise RuntimeError("set SCIENTRA_ACTIVATION_LIVE=1 and pass --live to enable calls")
    return ActivationSession(
        resume_run_id=run_id,
        prior_direct_attempts=prior_direct_attempts,
        bounded_brochure_validation=bounded_brochure_validation,
    )


def _markdown_pages(text: str) -> tuple[DocumentPage, ...]:
    pages: list[DocumentPage] = []
    title = "Provider extracted content"
    current: list[str] = []
    for line in text.splitlines():
        if line.startswith("#"):
            if current:
                pages.append(
                    DocumentPage(
                        page_number=len(pages) + 1,
                        locator=f"Parallel Extract section {len(pages) + 1}",
                        title=title,
                        text="\n".join(current).strip(),
                    )
                )
                current = []
            title = line.lstrip("# ").strip()[:200] or title
        else:
            current.append(line)
    if current:
        pages.append(
            DocumentPage(
                page_number=len(pages) + 1,
                locator=f"Parallel Extract section {len(pages) + 1}",
                title=title,
                text="\n".join(current).strip(),
            )
        )
    if not pages and text.strip():
        pages.append(
            DocumentPage(page_number=1, locator="Parallel Extract full content", text=text)
        )
    return tuple(pages)
