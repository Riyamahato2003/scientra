"""Retrieval tool wrappers and brochure profile loader for Scientra V2.

Wraps the existing ScientraRetrievalGateway and ProductCapabilityProfile
extraction so source metadata and retrieved evidence persist automatically.
"""

from __future__ import annotations

import copy
import hashlib
import json
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any, Protocol

from app.foundation_activation.documents import extract_document
from app.research_harness.product_profile import (
    CapabilityItem,
    ProductCapabilityProfile,
    ProfileEvidence,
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

    def _scoped_gateway(self, opportunity_id: str, *, timeout_s: float | None = None) -> Any:
        """Return a shallow per-call gateway view with isolated current_opportunity_id."""
        scoped = copy.copy(self.gateway)
        scoped.current_opportunity_id = opportunity_id
        if timeout_s is not None and getattr(scoped, "web", None) is not None:
            web = copy.copy(scoped.web)
            scoped.web = web
            if getattr(web, "provider", None) is not None:
                web.provider = copy.copy(web.provider)
                if hasattr(web.provider, "_timeout"):
                    web.provider._timeout = min(float(web.provider._timeout), timeout_s)
            if getattr(web, "direct", None) is not None:
                web.direct = copy.copy(web.direct)
                if hasattr(web.direct, "_timeout"):
                    web.direct._timeout = min(float(web.direct._timeout), timeout_s)
            owner = getattr(web.openalex_search, "__self__", None)
            if owner is not None and hasattr(owner, "_timeout"):
                bounded_owner = copy.copy(owner)
                bounded_owner._timeout = min(float(owner._timeout), timeout_s)
                web.openalex_search = getattr(bounded_owner, web.openalex_search.__name__)
                if getattr(scoped, "openalex_client", None) is owner:
                    scoped.openalex_client = bounded_owner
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

        timeout_s = None
        if deadline is not None:
            timeout_s = max(0.05, deadline - time.monotonic())
        gw = self._scoped_gateway(action.opportunity_id, timeout_s=timeout_s)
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
    deadline: float | None = None,
    cancelled: Callable[[], bool] | None = None,
) -> ProductCapabilityProfile:
    """Build a page-grounded profile; live research must reject inadequate profiles."""
    if not use_llm or transport is None:
        profile = build_product_profile_from_brochure(
            brochure_path,
            product_key=product_key,
            cache_dir=cache_dir,
            use_llm=False,
        )
        if use_llm:
            profile.extraction_usage_status = "unknown"
            profile.extraction_usage = {"failure_type": "model_transport_unavailable"}
        return profile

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
                if cached.is_usable_for_research():
                    cached.extraction_usage_status = "cached_reused"
                    return cached
            except Exception:
                pass

    calls = 0
    evidence: list[ProfileEvidence] = []
    reported_usage = {"prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0}
    unknown_usage_calls = 0
    try:
        doc = extract_document(path, source_url=path.as_uri(), max_bytes=60_000_000)
        chunks = _profile_page_chunks(doc.pages)
        if not chunks:
            raise ValueError("brochure has no extractable page text")
        identities: dict[str, set[str]] = {"manufacturer": set(), "product_family": set()}
        models: list[str] = []
        for locators, source_text in chunks:
            if cancelled and cancelled():
                raise InterruptedError("product profile extraction cancelled")
            if deadline is not None and time.monotonic() >= deadline:
                raise TimeoutError("product profile extraction deadline exhausted")
            calls += 1
            raw = transport.invoke(
                _profile_chunk_prompt(path.name, locators, source_text),
                role="brochure_profile",
                deadline=deadline,
                cancelled=cancelled,
            )
            usage = getattr(transport, "last_usage", None)
            if isinstance(usage, dict) and all(
                isinstance(usage.get(key), int)
                for key in ("prompt_tokens", "completion_tokens", "total_tokens")
            ):
                for key in reported_usage:
                    reported_usage[key] += int(usage[key])
            else:
                unknown_usage_calls += 1
            data = json.loads(raw.strip())
            if not isinstance(data, dict) or not isinstance(data.get("evidence"), list):
                raise ValueError("brochure extraction response did not match its JSON contract")
            for field in identities:
                value = str(data.get(field) or "").strip()
                if value:
                    identities[field].add(value)
            if len(identities["manufacturer"]) > 1:
                raise ValueError("brochure chunks returned conflicting manufacturer identity")
            for model_name in data.get("models", []):
                if isinstance(model_name, str) and model_name.strip():
                    _append_unique(models, model_name)
            for raw_item in data["evidence"]:
                item = ProfileEvidence.model_validate(raw_item)
                if item.source_locator not in locators:
                    continue
                page_text = _page_text_for_locator(locators, source_text, item.source_locator)
                if not _quote_is_present(item.source_quote, page_text):
                    continue
                item.category = _normalize_profile_category(item)
                evidence.append(item)

        evidence = _dedupe_profile_evidence(evidence)
        if len(evidence) < 3:
            raise ValueError("brochure extraction did not produce three grounded capability claims")
        manufacturer = next(iter(identities["manufacturer"]), "")
        if not manufacturer:
            raise ValueError("brochure extraction did not identify the manufacturer")
        # A brochure can contain several named product lines. Use its document title
        # as the stable family label when page-level extraction returns variants.
        family_names = identities["product_family"]
        family = next(iter(family_names)) if len(family_names) == 1 else path.stem
        profile = _assemble_product_profile(
            product_key=product_key,
            manufacturer=manufacturer,
            product_family=family,
            models=models,
            brochure_path=str(path),
            brochure_sha256=sha,
            evidence=evidence,
            extraction_usage={
                "attempted_calls": calls,
                "usage_status": "unknown" if unknown_usage_calls else "reported",
                "unknown_usage_calls": unknown_usage_calls,
                **reported_usage,
            },
        )
        if not profile.is_usable_for_research():
            raise ValueError("brochure profile failed the product intelligence quality gate")
        if cache_dir is not None:
            cache_file = cache_dir / f"{product_key}_{sha[:12]}.profile.json"
            cache_file.write_text(profile.model_dump_json(indent=2), encoding="utf-8")
        return profile
    except BudgetExceeded:
        raise
    except Exception as exc:
        profile = build_product_profile_from_brochure(
            brochure_path, product_key=product_key, cache_dir=None, use_llm=False
        )
        profile.extraction_usage_status = "unknown"
        profile.extraction_usage = {
            "attempted_calls": calls,
            "usage_status": "unknown",
            "failure_type": type(exc).__name__,
            "failure_reason": str(exc)[:300],
        }
        profile.source_evidence = _dedupe_profile_evidence(evidence)
        return profile


def _profile_page_chunks(pages: Any, *, max_chars: int = 6000) -> list[tuple[list[str], str]]:
    chunks: list[tuple[list[str], str]] = []
    locators: list[str] = []
    texts: list[str] = []
    used = 0
    for page in pages:
        text = (getattr(page, "text", "") or "").strip()
        if not text:
            continue
        locator = str(getattr(page, "locator", "") or f"PDF page {page.page_number}")
        # Split unusually long HTML sections while preserving the section/page locator.
        parts = [text[index : index + max_chars] for index in range(0, len(text), max_chars)]
        for part in parts:
            if texts and used + len(part) > max_chars:
                chunks.append((locators, "\n\n".join(texts)))
                locators, texts, used = [], [], 0
            locators.append(locator)
            texts.append(f"[{locator}]\n{part}")
            used += len(part)
    if texts:
        chunks.append((locators, "\n\n".join(texts)))
    return chunks


def _profile_chunk_prompt(name: str, locators: list[str], source_text: str) -> str:
    categories = (
        "standard|optional|custom_engineering|unsupported_or_uncertain|technique|material|"
        "mechanism|application|specification|compatibility|limitation|capability"
    )
    return f"""Extract only manufacturer-stated product information from these brochure pages.
Do not infer unstated specifications, compatibility, performance, or limitations. A capability is
optional or standard only when the source says so. Use short exact source quotes and the exact
page locator shown in brackets. `unsupported_or_uncertain` is only for explicit source statements;
silence in this excerpt is not evidence of lack. Omit claims you cannot quote exactly. Return at
most 8 distinct, commercially informative evidence items for this chunk. Keep each claim to one
sentence and each source quote to at most 24 words; prefer configurations, scientific techniques,
applications, specifications, constraints, and stated limitations over repetition.
Classify a technique as a system capability only when the brochure says the system performs it.
If the excerpt only says a sample or substrate holder is used with a technique, classify that as
compatibility evidence, not a system capability. Use `capability` for control, automation, or
configuration features that are not a deposition/scientific technique and are not explicitly
identified as standard, optional, or custom.

Return one JSON object only with fields:
{{
  "manufacturer": "", "product_family": "", "models": [],
  "evidence": [{{
    "category": "{categories}",
    "claim": "concise factual claim",
    "source_locator": "exact page locator",
    "source_quote": "exact short quote from that page"
  }}]
}}
Allowed source locators: {json.dumps(locators, ensure_ascii=False)}

Brochure: {name}
{source_text}"""


def _page_text_for_locator(locators: list[str], source_text: str, locator: str) -> str:
    if locator not in locators:
        return ""
    marker = f"[{locator}]\n"
    sections = source_text.split("\n\n")
    return next((part[len(marker) :] for part in sections if part.startswith(marker)), "")


def _quote_is_present(quote: str, text: str) -> bool:
    def normalize(value: str) -> str:
        return " ".join(value.split()).casefold()

    return bool(quote.strip()) and normalize(quote) in normalize(text)


def _normalize_profile_category(item: ProfileEvidence) -> str:
    text = f"{item.claim} {item.source_quote}".casefold()
    if (
        item.category == "technique"
        and "holder" in text
        and "technique" in text
        and ("dedicated" in text or "used" in text or "suitable" in text)
    ):
        return "compatibility"
    if item.category == "technique" and (
        "automated control" in text or "manual control" in text or "configuration allows" in text
    ):
        return "capability"
    return item.category


def _append_unique(items: list[str], value: str) -> None:
    if value.casefold() not in {item.casefold() for item in items}:
        items.append(value.strip())


def _dedupe_profile_evidence(items: list[ProfileEvidence]) -> list[ProfileEvidence]:
    seen: set[tuple[str, str, str]] = set()
    result = []
    for item in items:
        key = (item.category, item.claim.casefold(), item.source_locator)
        if key not in seen:
            seen.add(key)
            result.append(item)
    return result


def _assemble_product_profile(
    *,
    product_key: str,
    manufacturer: str,
    product_family: str,
    models: list[str],
    brochure_path: str,
    brochure_sha256: str,
    evidence: list[ProfileEvidence],
    extraction_usage: dict[str, Any],
) -> ProductCapabilityProfile:
    item_categories = (
        "standard",
        "optional",
        "custom_engineering",
        "unsupported_or_uncertain",
    )
    items: dict[str, list[CapabilityItem]] = {key: [] for key in item_categories}
    fields: dict[str, list[str]] = {
        key: []
        for key in (
            "supported_techniques",
            "materials_compatibility",
            "deposition_growth_or_measurement_mechanisms",
            "vacuum_requirements",
            "temperature_ranges",
            "sample_dimensions",
            "available_sources_and_configurations",
            "optional_modules",
            "environmental_requirements",
            "compatibility_constraints",
            "technical_specifications",
            "performance_limitations",
            "scientific_applications",
            "addressable_experimental_problems",
            "discovery_keywords",
            "experimental_method_terms",
        )
    }
    for item in evidence:
        claim = item.claim.strip()
        if item.category in items:
            items[item.category].append(
                CapabilityItem(
                    name=claim,
                    category=item.category,  # type: ignore[arg-type]
                    source_locator=item.source_locator,
                    source_quote=item.source_quote,
                )
            )
        field_map = {
            "technique": "supported_techniques",
            "material": "materials_compatibility",
            "mechanism": "deposition_growth_or_measurement_mechanisms",
            "application": "scientific_applications",
            "compatibility": "compatibility_constraints",
            "capability": "available_sources_and_configurations",
            "limitation": "performance_limitations",
            "specification": "technical_specifications",
        }
        if item.category in field_map:
            _append_unique(fields[field_map[item.category]], claim)
        if item.category in {"standard", "optional", "custom_engineering"}:
            _append_unique(fields["available_sources_and_configurations"], claim)
        if item.category == "optional":
            _append_unique(fields["optional_modules"], claim)
        lower = claim.casefold()
        if any(term in lower for term in ("mbar", "torr", "vacuum", "pressure")):
            _append_unique(fields["vacuum_requirements"], claim)
        if "°c" in lower or "temperature" in lower or "heating" in lower:
            _append_unique(fields["temperature_ranges"], claim)
        if any(term in lower for term in ("sample", "substrate", "wafer", "target size")):
            _append_unique(fields["sample_dimensions"], claim)
    fields["experimental_method_terms"] = list(fields["supported_techniques"])
    fields["discovery_keywords"] = list(
        dict.fromkeys(fields["supported_techniques"] + fields["scientific_applications"])
    )[:20]
    summary = "Manufacturer brochure documents: " + "; ".join(item.claim for item in evidence[:5])
    return ProductCapabilityProfile(
        product_key=product_key,
        manufacturer=manufacturer,
        product_family=product_family,
        models=models,
        brochure_path=brochure_path,
        brochure_sha256=brochure_sha256,
        summary=summary,
        source_evidence=evidence,
        **fields,
        standard_capabilities=items["standard"],
        optional_configurations=items["optional"],
        custom_engineering_possibilities=items["custom_engineering"],
        unsupported_or_uncertain_capabilities=items["unsupported_or_uncertain"],
        extraction_source="brochure_llm",
        extraction_usage_status="reported",
        extraction_usage=extraction_usage,
    )
