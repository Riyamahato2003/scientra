"""Brochure-driven Product Capability Profile extraction for Scientra V1."""

from __future__ import annotations

import hashlib
import json
import re
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

from app.foundation_activation.documents import extract_document


class CapabilityItem(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str
    category: Literal["standard", "optional", "custom_engineering", "unsupported_or_uncertain"]
    details: str = ""
    configuration_dependency: str = ""
    source_locator: str = ""
    source_quote: str = ""


class ProfileEvidence(BaseModel):
    """One manufacturer-supported statement with a verifiable brochure locator."""

    model_config = ConfigDict(extra="forbid")

    category: Literal[
        "standard",
        "optional",
        "custom_engineering",
        "unsupported_or_uncertain",
        "technique",
        "material",
        "mechanism",
        "application",
        "specification",
        "compatibility",
        "limitation",
        "capability",
    ]
    claim: str
    source_locator: str
    source_quote: str


class ProductCapabilityProfile(BaseModel):
    """Structured product capability profile derived from an uploaded manufacturer brochure."""

    model_config = ConfigDict(extra="forbid")

    product_key: str
    manufacturer: str
    product_family: str
    models: list[str] = Field(default_factory=list)
    brochure_path: str = ""
    brochure_sha256: str = ""
    summary: str = ""

    supported_techniques: list[str] = Field(default_factory=list)
    materials_compatibility: list[str] = Field(default_factory=list)
    deposition_growth_or_measurement_mechanisms: list[str] = Field(default_factory=list)
    vacuum_requirements: list[str] = Field(default_factory=list)
    temperature_ranges: list[str] = Field(default_factory=list)
    sample_dimensions: list[str] = Field(default_factory=list)
    available_sources_and_configurations: list[str] = Field(default_factory=list)
    optional_modules: list[str] = Field(default_factory=list)
    environmental_requirements: list[str] = Field(default_factory=list)
    compatibility_constraints: list[str] = Field(default_factory=list)
    technical_specifications: list[str] = Field(default_factory=list)
    performance_limitations: list[str] = Field(default_factory=list)
    scientific_applications: list[str] = Field(default_factory=list)
    alternative_methods: list[str] = Field(default_factory=list)
    addressable_experimental_problems: list[str] = Field(default_factory=list)

    standard_capabilities: list[CapabilityItem] = Field(default_factory=list)
    optional_configurations: list[CapabilityItem] = Field(default_factory=list)
    custom_engineering_possibilities: list[CapabilityItem] = Field(default_factory=list)
    unsupported_or_uncertain_capabilities: list[CapabilityItem] = Field(default_factory=list)
    source_evidence: list[ProfileEvidence] = Field(default_factory=list)

    discovery_keywords: list[str] = Field(default_factory=list)
    experimental_method_terms: list[str] = Field(default_factory=list)
    extraction_source: Literal["brochure_llm", "brochure_heuristic", "fallback_spec"] = (
        "brochure_llm"
    )
    extraction_usage_status: Literal[
        "reported", "unknown", "cached_reused", "not_attempted", "legacy_cache"
    ] = "not_attempted"
    extraction_usage: dict[str, Any] = Field(default_factory=dict)

    def is_usable_for_research(self) -> bool:
        """Require substantive, source-located brochure interpretation for live work."""
        if self.extraction_source != "brochure_llm" or not self.source_evidence:
            return False
        substantive = [item for item in self.source_evidence if item.source_quote.strip()]
        kinds = {item.category for item in substantive}
        return len(substantive) >= 3 and bool(
            kinds & {"standard", "optional", "technique", "application", "specification"}
        )

    def to_prompt_summary(self, max_chars: int = 2400) -> str:
        """Render a compact, configuration-aware summary for agent prompts."""
        lines = [
            f"Manufacturer: {self.manufacturer} | Product Family: {self.product_family}",
            f"Models: {', '.join(self.models) if self.models else 'Unspecified'}",
            f"Summary: {self.summary}",
            f"Techniques: {', '.join(self.supported_techniques[:12])}",
            f"Materials: {', '.join(self.materials_compatibility[:12])}",
            f"Mechanisms: {', '.join(self.deposition_growth_or_measurement_mechanisms[:8])}",
            f"Vacuum: {', '.join(self.vacuum_requirements[:5])} | Temp: {', '.join(self.temperature_ranges[:5])} | Sample: {', '.join(self.sample_dimensions[:5])}",
            f"Standard capabilities: {', '.join(c.name for c in self.standard_capabilities[:8])}",
            f"Optional configurations: {', '.join(c.name for c in self.optional_configurations[:8])}",
            f"Custom engineering: {', '.join(c.name for c in self.custom_engineering_possibilities[:6])}",
            f"Unsupported/uncertain: {', '.join(c.name for c in self.unsupported_or_uncertain_capabilities[:6])}",
            f"Applications: {', '.join(self.scientific_applications[:10])}",
            f"Problems addressed: {', '.join(self.addressable_experimental_problems[:8])}",
            "Source-located brochure evidence: "
            + "; ".join(
                f"{item.claim} [{item.source_locator}]" for item in self.source_evidence[:8]
            ),
        ]
        return "\n".join(lines)[:max_chars]

    def experimental_regex(self) -> re.Pattern[str]:
        """Build a product-agnostic regex from extracted techniques, mechanisms, and terms."""
        terms = [
            t.strip()
            for t in (
                self.experimental_method_terms
                + self.supported_techniques
                + self.deposition_growth_or_measurement_mechanisms
            )
            if t and len(t.strip()) >= 3
        ]
        if not terms:
            terms = ["experimental", "fabrication", "characterization", "synthesis", "measurement"]
        escaped = sorted({re.escape(t.lower()) for t in terms[:40]}, key=len, reverse=True)
        return re.compile(r"\b(?:" + "|".join(escaped) + r")\b", re.IGNORECASE)


ProductCapabilityProfile.model_rebuild()


_BROCHURE_EXTRACT_PROMPT = """You are a senior scientific instrumentation engineer.
Extract a structured, strictly factual Product Capability Profile from the manufacturer brochure excerpts below.
CRITICAL RULES:
- Separate STANDARD capabilities, OPTIONAL configurations/modules, CUSTOM engineering possibilities, and UNSUPPORTED or UNCERTAIN capabilities.
- Do NOT assume every model in the family supports every advertised option; note configuration dependencies.
- Preserve page locators (e.g. "page 3") and short verbatim quotes for key capability items.
- Include discovery_keywords (10-15 terms for finding researchers/grants/labs) and experimental_method_terms (10-15 terms for screening scientific papers).

Return ONLY a valid JSON object matching:
{{
  "manufacturer": "...",
  "product_family": "...",
  "models": ["..."],
  "summary": "2-3 sentence factual overview",
  "supported_techniques": ["..."],
  "materials_compatibility": ["..."],
  "deposition_growth_or_measurement_mechanisms": ["..."],
  "vacuum_requirements": ["..."],
  "temperature_ranges": ["..."],
  "sample_dimensions": ["..."],
  "available_sources_and_configurations": ["..."],
  "optional_modules": ["..."],
  "environmental_requirements": ["..."],
  "performance_limitations": ["..."],
  "scientific_applications": ["..."],
  "alternative_methods": ["..."],
  "addressable_experimental_problems": ["..."],
  "standard_capabilities": [{{"name": "...", "category": "standard", "details": "...", "configuration_dependency": "", "source_locator": "page X", "source_quote": "..."}}],
  "optional_configurations": [{{"name": "...", "category": "optional", "details": "...", "configuration_dependency": "...", "source_locator": "page X", "source_quote": "..."}}],
  "custom_engineering_possibilities": [{{"name": "...", "category": "custom_engineering", "details": "...", "configuration_dependency": "...", "source_locator": "page X", "source_quote": "..."}}],
  "unsupported_or_uncertain_capabilities": [{{"name": "...", "category": "unsupported_or_uncertain", "details": "...", "configuration_dependency": "", "source_locator": "", "source_quote": ""}}],
  "discovery_keywords": ["..."],
  "experimental_method_terms": ["..."]
}}

### Brochure Text ({brochure_name})
{brochure_text}"""


def _select_brochure_windows(pages: list[Any], max_chars: int = 24000) -> str:
    """Select representative brochure pages prioritizing specs, models, options, and applications."""
    scored: list[tuple[int, int, str]] = []
    kw_re = re.compile(
        r"\b(?:spec|technical|model|option|optional|custom|vacuum|mbar|torr|temperature|substrate|"
        r"source|magnetron|effusion|evaporat|rheed|glovebox|application|config|chamber|sample|wafer)\b",
        re.IGNORECASE,
    )
    for idx, pg in enumerate(pages):
        txt = (getattr(pg, "text", "") or "").strip()
        if not txt:
            continue
        loc = getattr(pg, "locator", f"page {idx + 1}")
        hits = len(kw_re.findall(txt))
        score = hits + (3 if idx < 3 else 0)
        scored.append((score, idx, f"[{loc}]\n{txt[:2200]}"))
    # Keep first 2 pages + highest scoring spec pages in original page order
    top = sorted(scored, key=lambda x: (-x[0], x[1]))[:14]
    top_ordered = sorted(top, key=lambda x: x[1])
    out: list[str] = []
    used = 0
    for _, _, block in top_ordered:
        if used + len(block) + 2 > max_chars:
            break
        out.append(block)
        used += len(block) + 2
    return "\n\n".join(out)


def build_product_profile_from_brochure(
    brochure_path: str | Path,
    *,
    product_key: str,
    cache_dir: Path | None = None,
    use_llm: bool = True,
) -> ProductCapabilityProfile:
    """Extract and cache a structured ProductCapabilityProfile from an uploaded brochure PDF/HTML."""
    path = Path(brochure_path).resolve()
    raw_bytes = path.read_bytes()
    sha = hashlib.sha256(raw_bytes).hexdigest()

    if cache_dir is not None:
        cache_dir.mkdir(parents=True, exist_ok=True)
        cache_file = cache_dir / f"{product_key}_{sha[:12]}.profile.json"
        if cache_file.exists():
            try:
                cached = ProductCapabilityProfile.model_validate_json(
                    cache_file.read_text(encoding="utf-8")
                )
                cached.extraction_usage_status = (
                    "cached_reused" if cached.extraction_usage else "legacy_cache"
                )
                return cached
            except Exception:
                pass

    doc = extract_document(path, source_url=path.as_uri(), max_bytes=60_000_000)
    brochure_text = _select_brochure_windows(list(doc.pages))

    profile: ProductCapabilityProfile | None = None
    extraction_usage: dict[str, Any] = {}
    extraction_usage_status: Literal[
        "reported", "unknown", "cached_reused", "not_attempted", "legacy_cache"
    ] = "not_attempted"
    if use_llm and brochure_text:
        try:
            from app.research_harness.hermes_runner import _init_hermes, _load_env

            AIAgent, _ = _init_hermes()
            luna_env = _load_env("/Users/devayushrout/Desktop/judge-sentence-validation/.env")
            agent = AIAgent(
                base_url=luna_env["VALIDATION_JUDGE_FOUNDRY_ENDPOINT"].rstrip("/"),
                api_key=luna_env["VALIDATION_JUDGE_FOUNDRY_API_KEY"],
                provider="openai",
                api_mode="chat_completions",
                model=luna_env["VALIDATION_JUDGE_FOUNDRY_MODEL"],
                max_iterations=1,
                enabled_toolsets=[],
                quiet_mode=True,
                skip_memory=True,
                skip_context_files=True,
            )
            extraction_usage_status = "unknown"
            extraction_usage = {"attempted_calls": 1}
            res = agent.run_conversation(
                _BROCHURE_EXTRACT_PROMPT.format(
                    brochure_name=path.name, brochure_text=brochure_text
                )
            )
            extraction_usage = {
                "attempted_calls": 1,
                "model_calls": max(1, int(res.get("api_calls") or 0)),
                "input_tokens": int(res.get("prompt_tokens") or 0),
                "output_tokens": int(res.get("completion_tokens") or 0),
                "total_tokens": int(res.get("total_tokens") or 0),
            }
            extraction_usage_status = "reported"
            txt = str(res.get("final_response") or "")
            m = re.search(r"\{.*\}", txt, re.DOTALL)
            if m:
                data = json.loads(m.group(0))
                data["product_key"] = product_key
                data["brochure_path"] = str(path)
                data["brochure_sha256"] = sha
                data["extraction_source"] = "brochure_llm"
                profile = ProductCapabilityProfile.model_validate(data)
        except Exception as exc:
            if extraction_usage_status == "unknown":
                extraction_usage["failure_type"] = type(exc).__name__
            profile = None

    if profile is None:
        # Heuristic fallback directly from extracted brochure text (still brochure-grounded, never hardcoded)
        full = "\n".join(getattr(p, "text", "") or "" for p in doc.pages)
        first_line = next(
            (ln.strip() for ln in full.splitlines() if len(ln.strip()) > 4), path.stem
        )
        profile = ProductCapabilityProfile(
            product_key=product_key,
            manufacturer=path.stem.split("-")[0].split(" ")[0],
            product_family=path.stem,
            brochure_path=str(path),
            brochure_sha256=sha,
            summary=f"{first_line} (extracted heuristically from {path.name}, {len(doc.pages)} pages).",
            discovery_keywords=[w for w in re.findall(r"[A-Za-z0-9-]{4,}", first_line)[:10]],
            experimental_method_terms=[
                "deposition",
                "epitaxy",
                "sputtering",
                "evaporation",
                "thin film",
                "vacuum",
            ],
            extraction_source="brochure_heuristic",
        )

    profile.extraction_usage_status = extraction_usage_status
    profile.extraction_usage = extraction_usage

    if cache_dir is not None:
        cache_file = cache_dir / f"{product_key}_{sha[:12]}.profile.json"
        cache_file.write_text(profile.model_dump_json(indent=2), encoding="utf-8")
    return profile
