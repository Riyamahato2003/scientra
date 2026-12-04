"""Retrieval tool wrappers and brochure profile loader for Scientra V2.

Wraps the existing ScientraRetrievalGateway and ProductCapabilityProfile
extraction so source metadata and retrieved evidence persist automatically.
"""

from __future__ import annotations

import copy
import hashlib
import json
import re
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any, Protocol

from app.foundation_activation.documents import extract_document
from app.research_harness.product_profile import (
    _BROCHURE_EXTRACT_PROMPT,
    ProductCapabilityProfile,
    _select_brochure_windows,
    build_product_profile_from_brochure,
)
from app.scientra_v2.budget import BudgetExceeded, V2ExecutionBudget
from app.scientra_v2.models import CoordinatorAction, EvidenceItem, ToolReceipt


class V2ToolPort(Protocol):
    def execute(
        self,
        action: CoordinatorAction,
        *,
        deadline: float | None = None,
        cancelled: Callable[[], bool] | None = None,
    ) -> ToolReceipt: ...


class ScientraV2Tools:
    """Thread-safe tool adapter over ScientraRetrievalGateway with per-call isolation."""

    def __init__(self, gateway: Any, *, budget: V2ExecutionBudget | None = None) -> None:
        self.gateway = gateway
        self.budget = budget

    def _scoped_gateway(self, opportunity_id: str) -> Any:
        """Return a shallow per-call gateway view with isolated current_opportunity_id."""
        scoped = copy.copy(self.gateway)
        scoped.current_opportunity_id = opportunity_id
        return scoped

    def execute(
        self,
        action: CoordinatorAction,
        *,
        deadline: float | None = None,
        cancelled: Callable[[], bool] | None = None,
    ) -> ToolReceipt:
        if cancelled and cancelled():
            return ToolReceipt(
                operation=action.operation,
                opportunity_id=action.opportunity_id,
                status="failed",
                error_category="cancelled_before_tool",
                result_summary="Execution cancelled before tool dispatch.",
            )
        if deadline is not None and time.monotonic() >= deadline:
            return ToolReceipt(
                operation=action.operation,
                opportunity_id=action.opportunity_id,
                status="failed",
                error_category="deadline_exceeded",
                result_summary="Execution deadline reached before tool dispatch.",
            )
        if self.budget is not None:
            self.budget.reserve_tool_call(action.operation)

        gw = self._scoped_gateway(action.opportunity_id)
        if action.operation == "search_web":
            result = gw.web_search(action.query)
        elif action.operation == "search_openalex":
            result = gw.openalex_search(action.query)
        elif action.operation == "search_author_publications":
            result = gw.search_author_publications(
                action.researcher,
                action.institution,
                action.author_id,
                action.query,
            )
        elif action.operation == "fetch_source":
            result = gw.fetch_source(action.url)
        elif action.operation == "read_source":
            result = gw.read_source(action.source_id, length=2500)
        else:
            return ToolReceipt(
                operation=action.operation,
                opportunity_id=action.opportunity_id,
                status="failed",
                error_category="unsupported_tool_action",
            )

        return self._receipt_from_gateway_result(action, result)

    def _receipt_from_gateway_result(
        self, action: CoordinatorAction, result: dict[str, Any]
    ) -> ToolReceipt:
        status = str(result.get("status") or "unavailable")
        status_map = {
            "ok": "ok",
            "partial": "partial",
            "restricted_or_challenge": "blocked",
            "http_error": "blocked",
            "timeout": "failed",
            "unavailable": "unavailable",
        }
        receipt_status = status_map.get(status, "failed")
        evidence: list[EvidenceItem] = []

        source_id = str(result.get("source_id") or "")
        if source_id and hasattr(self.gateway, "web"):
            src = self.gateway.web.sources.get(source_id) or {}
            text = str(result.get("preview") or result.get("text") or src.get("text") or "")
            sha = str(src.get("content_sha256") or "")
            if not sha and text:
                sha = hashlib.sha256(text.encode("utf-8")).hexdigest()
            evidence.append(
                EvidenceItem(
                    evidence_id=source_id,
                    source_id=source_id,
                    source_url=str(src.get("url") or result.get("url") or ""),
                    source_title=str(src.get("title") or ""),
                    source_date=src.get("source_date") or src.get("public_availability_date"),
                    retrieved_at=str(src.get("retrieved_at") or result.get("retrieved_at") or ""),
                    evidence_scope="partial_text" if src.get("truncated") else "full_text",
                    status="verified" if receipt_status == "ok" else "partial",
                    excerpt=text[:1200],
                    content=text[:12000],
                    content_sha256=sha,
                    provider=str(src.get("route") or result.get("provider") or "gateway"),
                )
            )
        elif action.operation == "search_author_publications" and isinstance(
            result.get("works"), list
        ):
            for work in result["works"]:
                work_id = str(work.get("work_id") or work.get("doi") or work.get("title") or "")
                if not work_id:
                    continue
                excerpt = str(work.get("abstract_excerpt") or "")
                evidence.append(
                    EvidenceItem(
                        evidence_id=work_id,
                        source_id=work_id,
                        source_url=str(work.get("url") or ""),
                        source_title=str(work.get("title") or ""),
                        source_date=str(work.get("publication_date") or "") or None,
                        retrieved_at=str(work.get("retrieved_at") or ""),
                        evidence_scope="abstract_only",
                        status="verified" if receipt_status == "ok" else "unresolved",
                        excerpt=excerpt[:1200],
                        content=excerpt[:12000],
                        provider="openalex",
                    )
                )
        elif isinstance(result.get("hits") or result.get("results"), list):
            items = result.get("hits") or result.get("results") or []
            for idx, item in enumerate(items[:8]):
                if not isinstance(item, dict):
                    continue
                url = str(item.get("url") or "")
                sid = str(
                    item.get("source_id") or f"search_{hashlib.sha1(url.encode()).hexdigest()[:10]}"
                    if url
                    else f"search_{idx}"
                )
                snippet = str(item.get("snippet") or item.get("excerpt") or "")
                evidence.append(
                    EvidenceItem(
                        evidence_id=sid,
                        source_id=sid,
                        source_url=url,
                        source_title=str(item.get("title") or ""),
                        source_date=item.get("published_at") or item.get("source_date"),
                        retrieved_at=str(item.get("retrieved_at") or ""),
                        evidence_scope="snippet",
                        status="partial",
                        excerpt=snippet[:1200],
                        content=snippet[:4000],
                        provider=str(result.get("provider") or "web_search"),
                    )
                )
        elif isinstance(result.get("works"), list):
            for work in result["works"][:10]:
                if not isinstance(work, dict):
                    continue
                wid = str(work.get("work_id") or work.get("doi") or work.get("title") or "")
                if not wid:
                    continue
                excerpt = str(work.get("abstract_excerpt") or "")
                evidence.append(
                    EvidenceItem(
                        evidence_id=wid,
                        source_id=wid,
                        source_url=str(work.get("url") or ""),
                        source_title=str(work.get("title") or ""),
                        source_date=str(work.get("publication_date") or "") or None,
                        evidence_scope="abstract_only",
                        status="verified" if receipt_status == "ok" else "unresolved",
                        excerpt=excerpt[:1200],
                        content=excerpt[:12000],
                        provider="openalex",
                    )
                )

        return ToolReceipt(
            operation=action.operation,
            opportunity_id=action.opportunity_id,
            status=receipt_status,  # type: ignore[arg-type]
            evidence=evidence,
            result_summary=json.dumps(result, ensure_ascii=False, default=str)[:3000],
            source_ids=[item.evidence_id for item in evidence],
            error_category="" if receipt_status == "ok" else status,
        )


def load_product_profile(
    brochure_path: str | Path,
    *,
    product_key: str,
    cache_dir: Path | None = None,
    use_llm: bool = True,
    transport: Any | None = None,
) -> ProductCapabilityProfile:
    """Build or load cached ProductCapabilityProfile, routing LLM calls via transport."""
    if not use_llm or transport is None:
        return build_product_profile_from_brochure(
            brochure_path,
            product_key=product_key,
            cache_dir=cache_dir,
            use_llm=False,
        )

    path = Path(brochure_path).resolve()
    sha = hashlib.sha256(path.read_bytes()).hexdigest()
    if cache_dir is not None:
        cache_dir.mkdir(parents=True, exist_ok=True)
        cache_file = cache_dir / f"{product_key}_{sha[:12]}.profile.json"
        if cache_file.exists():
            try:
                cached = ProductCapabilityProfile.model_validate_json(
                    cache_file.read_text(encoding="utf-8")
                )
                cached.extraction_usage_status = "cached_reused"
                return cached
            except Exception:
                pass

    doc = extract_document(path, source_url=path.as_uri(), max_bytes=60_000_000)
    brochure_text = _select_brochure_windows(list(doc.pages))
    if not brochure_text:
        return build_product_profile_from_brochure(
            brochure_path,
            product_key=product_key,
            cache_dir=cache_dir,
            use_llm=False,
        )

    try:
        prompt = _BROCHURE_EXTRACT_PROMPT.format(
            brochure_name=path.name, brochure_text=brochure_text
        )
        raw = transport.invoke(prompt, role="brochure_profile")
        match = re.search(r"\{.*\}", raw, re.DOTALL)
        if not match:
            raise ValueError("brochure extraction returned non-JSON")
        data = json.loads(match.group(0))
        data["product_key"] = product_key
        data["brochure_path"] = str(path)
        data["brochure_sha256"] = sha
        data["extraction_source"] = "brochure_llm"
        profile = ProductCapabilityProfile.model_validate(data)
        profile.extraction_usage_status = "reported"
        if cache_dir is not None:
            cache_file = cache_dir / f"{product_key}_{sha[:12]}.profile.json"
            cache_file.write_text(profile.model_dump_json(indent=2), encoding="utf-8")
        return profile
    except BudgetExceeded:
        raise
    except Exception:
        return build_product_profile_from_brochure(
            brochure_path,
            product_key=product_key,
            cache_dir=cache_dir,
            use_llm=False,
        )
