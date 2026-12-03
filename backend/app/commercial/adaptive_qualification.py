"""Conservative L1 qualification for independently reviewed adaptive candidates."""

from __future__ import annotations

import hashlib
import re
from datetime import date, datetime
from typing import TYPE_CHECKING, Any, Literal
from urllib.parse import unquote, urlsplit

from pydantic import BaseModel, ConfigDict, Field

from app.commercial.qualification import Qualification, ReviewedSignal, qualify
from app.cp5.evidence import exact_quote

if TYPE_CHECKING:
    from app.research_harness.engine import ResearchBrief


_OPTIONAL_SCOPE = re.compile(
    r"\b(?:optional|configuration[ -]dependent|configurable|subject to|available with|"
    r"requires? (?!no\b)|depending on|only with)\b",
    re.IGNORECASE,
)
_DOI_PREFIX = re.compile(r"^(?:https?://(?:dx\.)?doi\.org/|doi:\s*)", re.IGNORECASE)
_TITLE_PUNCTUATION = re.compile(r"[^\w\s]", re.UNICODE)


def _clean(value: object) -> str:
    return " ".join(str(value).split()) if isinstance(value, str) else ""


def _contains_phrase(phrase: str, text: str) -> bool:
    normalized_phrase = _clean(phrase).casefold()
    normalized_text = _clean(text).casefold()
    return (
        bool(normalized_phrase)
        and re.search(rf"(?<!\w){re.escape(normalized_phrase)}(?!\w)", normalized_text) is not None
    )


def _explicit_day_date(value: object, quote: str) -> date | None:
    if not isinstance(value, str):
        return None
    try:
        parsed = date.fromisoformat(value)
    except ValueError:
        return None
    text = _clean(quote).casefold()
    month = parsed.strftime("%B").casefold()
    abbreviated = parsed.strftime("%b").casefold().rstrip(".")
    forms = {
        parsed.isoformat(),
        f"{month} {parsed.day}, {parsed.year}",
        f"{month} {parsed.day:02d}, {parsed.year}",
        f"{parsed.day} {month} {parsed.year}",
        f"{parsed.day:02d} {month} {parsed.year}",
        f"{abbreviated} {parsed.day}, {parsed.year}",
        f"{parsed.day} {abbreviated} {parsed.year}",
    }
    return (
        parsed
        if any(re.search(rf"(?<!\w){re.escape(form)}(?!\w)", text) for form in forms)
        else None
    )


def _retrieved_at(source: dict[str, Any]) -> datetime | None:
    value = source.get("retrieved_at")
    if isinstance(value, datetime):
        parsed = value
    elif isinstance(value, str):
        try:
            parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
        except ValueError:
            return None
    else:
        return None
    return parsed if parsed.tzinfo is not None and parsed.utcoffset() is not None else None


def _source_for_claim(
    claim: dict[str, Any], sources: dict[str, dict[str, Any]], *, direct: bool
) -> tuple[str, dict[str, Any]] | None:
    citation = claim.get("citation")
    if not isinstance(citation, dict):
        return None
    source_id = citation.get("source_id")
    quote = citation.get("quote")
    source = sources.get(source_id) if isinstance(source_id, str) else None
    if not isinstance(source, dict) or not isinstance(quote, str):
        return None
    if not exact_quote(quote, str(source.get("text", ""))):
        return None
    if direct and source.get("route") != "direct_public_source":
        return None
    return source_id, source


def _publication_key(publication: object) -> tuple[str, str] | None:
    if not isinstance(publication, dict):
        return None
    title = _clean(publication.get("title"))
    doi = _clean(publication.get("doi"))
    if doi:
        normalized_doi = _normalized_doi(doi)
        if normalized_doi is None:
            return None
    else:
        normalized_doi = None
    normalized_title = _normalized_title(title)
    if normalized_doi is not None:
        return ("doi", normalized_doi)
    return ("title", normalized_title) if len(normalized_title) >= 12 else None


def _normalized_title(value: str) -> str:
    return " ".join(_TITLE_PUNCTUATION.sub(" ", value).casefold().split())


def _normalized_doi(value: str) -> str | None:
    doi = _DOI_PREFIX.sub("", value.strip(), count=1).rstrip(".,;:)").casefold()
    return doi if re.fullmatch(r"10\.\d{4,9}/\S+", doi) else None


def _source_has_doi(source: dict[str, Any], expected: str) -> bool:
    url = source.get("url")
    if isinstance(url, str):
        try:
            parsed = urlsplit(url)
        except ValueError:
            parsed = None
        if parsed and parsed.hostname and parsed.hostname.casefold() in {"doi.org", "dx.doi.org"}:
            if _normalized_doi(unquote(parsed.path).strip("/")) == expected:
                return True

    text = str(source.get("text", ""))
    for match in re.finditer(r"(?i)10\.\d{4,9}/[^\s<>\"']+", text):
        if _normalized_doi(match.group()) == expected:
            return True
    return False


def _source_supports_publication(publication: object, source: dict[str, Any]) -> bool:
    key = _publication_key(publication)
    if key is None:
        return False
    text = str(source.get("text", ""))
    if key[0] == "doi" and _source_has_doi(source, key[1]):
        return True
    title = publication.get("title") if isinstance(publication, dict) else None
    normalized_title = _normalized_title(title) if isinstance(title, str) else ""
    normalized_text = _normalized_title(text)
    return bool(len(normalized_title) >= 12 and f" {normalized_title} " in f" {normalized_text} ")


def _publication_linked(
    method: dict[str, Any],
    method_source: dict[str, Any],
    affiliation: dict[str, Any],
    affiliation_source: dict[str, Any],
) -> bool:
    left = method.get("publication")
    right = affiliation.get("publication")
    left_key = _publication_key(left)
    right_key = _publication_key(right)
    if left_key is None or right_key is None:
        return False
    # Conflicting explicit DOI identifiers are decisive even if titles happen to match.
    left_doi = (
        _publication_key({"doi": left.get("doi")})
        if isinstance(left, dict) and left.get("doi")
        else None
    )
    right_doi = (
        _publication_key({"doi": right.get("doi")})
        if isinstance(right, dict) and right.get("doi")
        else None
    )
    if left_doi and right_doi and left_doi != right_doi:
        return False
    same_claimed_publication = left_key == right_key or (
        left_doi is None
        and right_doi is None
        and left_key[0] == right_key[0] == "title"
        and left_key[1] == right_key[1]
    )
    return (
        same_claimed_publication
        and _source_supports_publication(left, method_source)
        and _source_supports_publication(right, affiliation_source)
    )


def _affiliation_is_explicit(name: str, institution: str, quote: str) -> bool:
    normalized_quote = _normalized_title(quote)
    normalized_name = _normalized_title(name)
    normalized_institution = _normalized_title(institution)
    if not normalized_name or not normalized_institution:
        return False
    relation = re.search(
        rf"(?<!\w){re.escape(normalized_name)}\s+"
        rf"(?:(?:is\s+)?(?:an?\s+)?(?:author\s+)?(?:at|of|from|with)\s+)?"
        rf"{re.escape(normalized_institution)}(?!\w)",
        normalized_quote,
    )
    has_author_context = re.search(r"\b(?:author|authors|authored|byline)\b", normalized_quote)
    denied = re.search(
        r"\b(?:not|never|no longer)\s+(?:listed\s+as\s+|shown\s+as\s+)?"
        r"(?:an?\s+)?(?:author|affiliated|at)\b",
        normalized_quote,
    )
    return bool(relation and has_author_context and not denied)


def _product_id(brief: ResearchBrief) -> str:
    identity = "|".join(
        (brief.manufacturer.casefold().strip(), brief.product_family.casefold().strip())
    )
    return f"adaptive-product:{hashlib.sha256(identity.encode()).hexdigest()[:24]}"


def _strict_l1_signal(
    *,
    candidate: dict[str, Any],
    brief: ResearchBrief,
    sources: dict[str, dict[str, Any]],
    as_of: date,
) -> ReviewedSignal | None:
    if (
        candidate.get("disposition") != "supported_scientific_candidate"
        or candidate.get("independent_validation_satisfied") is not True
        or candidate.get("researcher_identity") != "supported"
        or candidate.get("publication_affiliation") != "supported"
        or candidate.get("scientific_relevance") != "supported"
        or candidate.get("technical_compatibility")
        in ("incompatible", "contradicted", "unsupported")
    ):
        return None

    capability_index = candidate.get("capability_index")
    if not isinstance(capability_index, int) or isinstance(capability_index, bool):
        return None
    if not 0 <= capability_index < len(brief.capabilities):
        return None
    capability = brief.capabilities[capability_index]
    capability_source = sources.get(capability.citation.source_id)
    if (
        capability.availability != "core"
        or _OPTIONAL_SCOPE.search(capability.scope)
        or not isinstance(capability_source, dict)
        or capability_source.get("route") != "manufacturer_document"
        or not exact_quote(capability.citation.quote, str(capability_source.get("text", "")))
        or not _contains_phrase(capability.technique, capability.citation.quote)
    ):
        return None

    claims = candidate.get("claims")
    claim_ids = candidate.get("claim_ids")
    independent_ids = candidate.get("independently_supported_claim_ids")
    verdicts = (
        (candidate.get("review") or {}).get("claim_verdicts")
        if isinstance(candidate.get("review"), dict)
        else None
    )
    if not all(isinstance(items, list) for items in (claims, claim_ids, independent_ids, verdicts)):
        return None
    if len(claims) != len(claim_ids) or len(claims) != len(verdicts):
        return None
    if not all(isinstance(claim_id, str) for claim_id in [*claim_ids, *independent_ids]):
        return None
    independent = set(independent_ids)
    supported_rows = [
        (index, claim)
        for index, claim in enumerate(claims)
        if isinstance(claim, dict)
        and isinstance(claim_ids[index], str)
        and verdicts[index] == "supported"
    ]
    fresh_material_support = [
        (index, claim)
        for index, claim in supported_rows
        if claim_ids[index] in independent
        and claim.get("kind") in {"performed_method", "publication_affiliation"}
        and _source_for_claim(claim, sources, direct=True) is not None
    ]
    if not fresh_material_support:
        return None
    method_rows = [
        (index, claim)
        for index, claim in supported_rows
        if claim.get("kind") == "performed_method"
        and isinstance(claim.get("source_date"), str)
        and isinstance(claim.get("publication"), dict)
    ]
    affiliation_rows = [
        (index, claim)
        for index, claim in supported_rows
        if claim.get("kind") == "publication_affiliation"
        and isinstance(claim.get("publication"), dict)
    ]
    candidate_name = _clean(candidate.get("name")).casefold()
    institution = _clean(candidate.get("institution")).casefold()
    if not candidate_name or not institution:
        return None

    for method_index, method in method_rows:
        method_source = _source_for_claim(method, sources, direct=True)
        if method_source is None:
            continue
        method_source_id, method_evidence = method_source
        quote = method.get("citation", {}).get("quote", "")
        source_date = _explicit_day_date(method.get("source_date"), quote)
        retrieved_at = _retrieved_at(method_evidence)
        if source_date is None or source_date > as_of or retrieved_at is None:
            continue
        if retrieved_at.date() > as_of:
            continue
        if not _contains_phrase(capability.technique, quote):
            continue
        for affiliation_index, affiliation in affiliation_rows:
            if affiliation_index == method_index:
                continue
            affiliation_source = _source_for_claim(affiliation, sources, direct=True)
            if affiliation_source is None:
                continue
            affiliation_source_id, affiliation_evidence = affiliation_source
            affiliation_quote = affiliation.get("citation", {}).get("quote", "")
            if not _publication_linked(
                method, method_evidence, affiliation, affiliation_evidence
            ) or not _affiliation_is_explicit(candidate_name, institution, affiliation_quote):
                continue
            capability_id = capability.citation.source_id
            signal_id = str(claim_ids[method_index])
            evidence_ids = tuple(sorted({method_source_id, affiliation_source_id, capability_id}))
            return ReviewedSignal(
                signal_id=signal_id,
                account_id=str(candidate.get("lead_id", "")),
                product_id=_product_id(brief),
                kind="application_fit",
                evidence_ids=evidence_ids,
                source_date=source_date,
                retrieved_at=retrieved_at,
                independent_review="supported",
                primary_source=True,
                fit_basis="direct",
            )
    return None


def qualify_adaptive_candidate(
    *,
    candidate: dict[str, Any],
    brief: ResearchBrief,
    sources: dict[str, dict[str, Any]],
    as_of: date,
) -> Qualification:
    """Return only evidence-backed L1 for a tightly linked, independently reviewed fit.

    This adapter deliberately emits no activity, funding, demand, procurement, or sales
    signals. Higher levels remain unknown until dedicated structured evidence exists.
    """
    account_id = candidate.get("lead_id")
    if not isinstance(account_id, str) or not account_id.strip():
        raise ValueError("adaptive candidate requires a stable lead_id")
    product_id = _product_id(brief)
    signal = _strict_l1_signal(candidate=candidate, brief=brief, sources=sources, as_of=as_of)
    signals = (signal,) if signal is not None else ()
    return qualify(
        account_id,
        product_id,
        signals,
        as_of=as_of,
        resolved_evidence_ids=frozenset(sources),
    )


class CommercialAssessment(BaseModel):
    """Multi-dimension pre-procurement commercial classification with fact/inference separation."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    candidate_key: str
    name: str
    institution: str
    scientific_fit: str
    equipment_compatibility: str
    funding: str
    unmet_need: str
    commercial_timing: str
    disqualifying_evidence: str
    qualification_level: str
    disposition: str
    verified_facts: tuple[dict[str, Any], ...]
    inferences: tuple[str, ...]
    supporting_evidence: tuple[str, ...]
    contradictory_evidence: tuple[str, ...]
    unresolved_questions: tuple[str, ...]
    evidence_source_ids: tuple[str, ...]
    rationale: str


def _dimension_status(observations: list[dict[str, Any]], dimension: str) -> tuple[str, list[dict[str, Any]]]:
    matching = [obs for obs in observations if obs.get("dimension") == dimension]
    if not matching:
        return "unresolved", []
    statuses = {obs.get("status") for obs in matching}
    if "disqualified" in statuses:
        return "disqualified", matching
    if "contradicted" in statuses:
        return "contradicted", matching
    if "supported" in statuses:
        return "supported", matching
    if "partial" in statuses:
        return "partial", matching
    return "unresolved", matching


def qualify_commercial_observations(
    *,
    candidate_key: str,
    name: str,
    institution: str,
    observations: list[dict[str, Any]],
    sources: dict[str, dict[str, Any]],
) -> CommercialAssessment:
    """Classify a candidate for early-stage pre-procurement sales intelligence.

    Rules:
    - Every cited observation must match an exact verbatim quote in `sources`.
    - Tenders are NOT required for promising/qualified early-stage prospects.
    - Combinations of supported experimental fit + active lab + funding yield an
      evidence-backed commercial inference (`promising` / `qualified`), kept
      explicitly separate from `verified_facts`.
    - Missing equipment listings never prove equipment absence.
    - Disqualifying evidence or incompatible technology must tie to the specific
      proposed opportunity; an `unresolved` disqualifier check prevents clean
      `qualified` status (`disposition="unresolved"`).
    """
    verified: list[dict[str, Any]] = []
    for obs in observations:
        sid = obs.get("source_id")
        quote = obs.get("quote")
        src = sources.get(sid) if isinstance(sid, str) else None
        if isinstance(src, dict) and isinstance(quote, str) and exact_quote(quote, str(src.get("text", ""))):
            verified.append(obs)

    fit, _ = _dimension_status(verified, "scientific_fit")
    compat, _ = _dimension_status(verified, "equipment_compatibility")
    funding, _ = _dimension_status(verified, "funding")
    need, _ = _dimension_status(verified, "unmet_need")
    timing, _ = _dimension_status(verified, "commercial_timing")
    disq, _ = _dimension_status(verified, "disqualifying_evidence")
    role, _ = _dimension_status(verified, "role_activity")

    source_ids = tuple(sorted({str(o["source_id"]) for o in verified if isinstance(o.get("source_id"), str)}))
    supporting = tuple(
        sorted(
            {
                f"{o.get('dimension')}: {o.get('source_url') or o.get('source_id')}"
                for o in verified
                if o.get("status") in ("supported", "partial")
            }
        )
    )
    contradictory = tuple(
        sorted(
            {
                f"{o.get('dimension')} ({o.get('status')}): {o.get('summary')}"
                for o in verified
                if o.get("status") in ("contradicted", "disqualified")
            }
        )
    )

    inferences: list[str] = []
    unresolved_q: list[str] = []

    if fit == "supported" and role == "supported" and compat in ("supported", "partial"):
        inferences.append(
            "Experimental research methods and active lab align with Korvus HEX Series capabilities."
        )
    if funding == "supported" and fit == "supported":
        inferences.append(
            "Active 2024-2028 funding linked to experimental thin-film/device work indicates potential purchasing capacity."
        )
    if need == "supported":
        inferences.append(
            "Documented facility dependency, lab setup, or capability gap supports an unmet equipment requirement."
        )

    for dim_name, dim_val in (
        ("scientific_fit", fit),
        ("equipment_compatibility", compat),
        ("role_activity", role),
        ("funding", funding),
        ("unmet_need", need),
        ("commercial_timing", timing),
        ("disqualifying_evidence", disq),
    ):
        if dim_val in ("unresolved", "partial"):
            unresolved_q.append(f"{dim_name} is {dim_val}")

    # Incompatible / computational technology or tied disqualifier
    if fit == "contradicted" or compat == "contradicted":
        return CommercialAssessment(
            candidate_key=candidate_key,
            name=name,
            institution=institution,
            scientific_fit=fit,
            equipment_compatibility=compat,
            funding=funding,
            unmet_need=need,
            commercial_timing=timing,
            disqualifying_evidence=disq,
            qualification_level="disqualified",
            disposition="disqualified",
            verified_facts=tuple(verified),
            inferences=tuple(inferences),
            supporting_evidence=supporting,
            contradictory_evidence=contradictory,
            unresolved_questions=tuple(unresolved_q),
            evidence_source_ids=source_ids,
            rationale="Incompatible technology or non-experimental research specialization.",
        )

    if disq == "disqualified":
        return CommercialAssessment(
            candidate_key=candidate_key,
            name=name,
            institution=institution,
            scientific_fit=fit,
            equipment_compatibility=compat,
            funding=funding,
            unmet_need=need,
            commercial_timing=timing,
            disqualifying_evidence="disqualified",
            qualification_level="disqualified",
            disposition="disqualified",
            verified_facts=tuple(verified),
            inferences=tuple(inferences),
            supporting_evidence=supporting,
            contradictory_evidence=contradictory,
            unresolved_questions=tuple(unresolved_q),
            evidence_source_ids=source_ids,
            rationale="Recently acquired/installed equivalent system or completed procurement tied to this opportunity without a distinct expansion need.",
        )

    level = "unknown"
    if fit == "supported" and compat in ("supported", "partial"):
        level = "L1"
        if role == "supported":
            level = "L2"
            if funding == "supported":
                level = "L3"
                if need == "supported" and timing in ("supported", "partial"):
                    level = "L4"

    # Fail closed if disqualifier check is unresolved
    if disq in ("unresolved", "partial"):
        return CommercialAssessment(
            candidate_key=candidate_key,
            name=name,
            institution=institution,
            scientific_fit=fit,
            equipment_compatibility=compat,
            funding=funding,
            unmet_need=need,
            commercial_timing=timing,
            disqualifying_evidence=disq,
            qualification_level=level,
            disposition="unresolved",
            verified_facts=tuple(verified),
            inferences=tuple(inferences),
            supporting_evidence=supporting,
            contradictory_evidence=contradictory,
            unresolved_questions=tuple(unresolved_q),
            evidence_source_ids=source_ids,
            rationale="Disqualifier check is unresolved; cannot assign clean commercial qualification.",
        )

    if level == "L4":
        disposition = "qualified"
    elif (level == "L3" and need in ("supported", "partial")) or (level == "L2" and need == "supported"):
        disposition = "promising"
    elif level in ("L1", "L2", "L3"):
        disposition = "unresolved"
    else:
        disposition = "unresolved"

    return CommercialAssessment(
        candidate_key=candidate_key,
        name=name,
        institution=institution,
        scientific_fit=fit,
        equipment_compatibility=compat,
        funding=funding,
        unmet_need=need,
        commercial_timing=timing,
        disqualifying_evidence=disq,
        qualification_level=level,
        disposition=disposition,
        verified_facts=tuple(verified),
        inferences=tuple(inferences),
        supporting_evidence=supporting,
        contradictory_evidence=contradictory,
        unresolved_questions=tuple(unresolved_q),
        evidence_source_ids=source_ids,
        rationale=f"Verified {len(verified)} quote-backed facts; level={level}, disposition={disposition}.",
    )


_OPPORTUNITY_CAPS: tuple[tuple[str, int], ...] = (
    ("equipment_already_purchased", 20),
    ("supplier_already_selected", 25),
    ("indigenous_equipment_development", 25),
    ("formal_tender_published_or_underway", 39),
    ("existing_equivalent_without_expansion", 39),
    ("scientific_relevance_without_buying_rationale", 49),
    ("uncertain_financial_capacity", 69),
)


class BuyingPotentialBreakdown(BaseModel):
    """Evidence-backed 0-100 future buying potential breakdown (NOT a statistical purchase probability)."""

    model_config = ConfigDict(extra="forbid")

    scientific_product_compatibility: int = Field(ge=0, le=20)
    emerging_equipment_need: int = Field(ge=0, le=30)
    commercial_timing: int = Field(ge=0, le=35)
    financial_institutional_capacity: int = Field(ge=0, le=15)
    dimension_justifications: dict[str, str] = Field(default_factory=dict)

    @property
    def total(self) -> int:
        return (
            self.scientific_product_compatibility
            + self.emerging_equipment_need
            + self.commercial_timing
            + self.financial_institutional_capacity
        )


class CommercialValidationReport(BaseModel):
    """Independent Commercial Intelligence Validator output."""

    model_config = ConfigDict(extra="forbid")

    candidate_key: str
    name: str
    institution: str
    product_key: str
    buying_potential_score: int | None = Field(default=None, ge=0, le=100)
    raw_score: int | None = Field(default=None, ge=0, le=100)
    assessment_status: Literal["complete", "incomplete"] = "complete"
    failure_reason: str | None = None
    applied_cap: int | None = None
    applied_cap_reasons: tuple[str, ...] = ()
    breakdown: BuyingPotentialBreakdown
    score_is_probability: bool = False
    score_disclaimer: str = (
        "Heuristic evidence-backed future buying priority score (0-100); not a statistical purchase probability."
    )
    evidence_confidence: Literal["high", "medium", "low"]
    disqualifying_evidence_status: Literal["clean", "partial_concern", "disqualified", "unresolved"]
    commercial_disposition: Literal["pursue_now", "qualify_further", "reinvestigate", "hold", "disqualify"]
    supporting_evidence: tuple[str, ...] = ()
    weaknesses: tuple[str, ...] = ()
    contradictory_evidence: tuple[str, ...] = ()
    outstanding_questions: tuple[str, ...] = ()
    disqualifying_evidence: tuple[str, ...] = ()
    why_future_purchase: str = ""
    why_not_higher: str = ""
    why_pursue_or_not: str
    recommended_sales_action: str
    reinvestigation_instructions: str | None = None
    reinvestigated: bool = False
    outreach_priority_score: int | None = Field(default=None, ge=0, le=100)
    outreach_breakdown: dict[str, Any] = Field(default_factory=dict)
    acquisition_strategy: str = "unknown"
    procurement_stage: str = "watchlist_or_unresolved"


def parse_validation_report(
    *,
    candidate_key: str,
    name: str,
    institution: str,
    product_key: str,
    raw: dict[str, Any],
    reinvestigated: bool = False,
) -> CommercialValidationReport:
    """Validate and enforce 20/30/35/15 scoring, mandatory opportunity caps, and safety invariants."""
    if not raw or not isinstance(raw.get("breakdown"), dict):
        return CommercialValidationReport(
            candidate_key=candidate_key,
            name=name,
            institution=institution,
            product_key=product_key,
            buying_potential_score=None,
            raw_score=None,
            assessment_status="incomplete",
            failure_reason="Validator failed to produce structured assessment JSON.",
            breakdown=BuyingPotentialBreakdown(
                scientific_product_compatibility=0,
                emerging_equipment_need=0,
                commercial_timing=0,
                financial_institutional_capacity=0,
            ),
            evidence_confidence="low",
            disqualifying_evidence_status="unresolved",
            commercial_disposition="reinvestigate",
            why_pursue_or_not="Incomplete assessment: validator did not emit a valid JSON report.",
            recommended_sales_action="Retry bounded validation or targeted reinvestigation.",
            reinvestigation_instructions=f"Re-run bounded validation for {name} at {institution}.",
            reinvestigated=reinvestigated,
        )
    bd_raw = raw.get("breakdown") or {}
    breakdown = BuyingPotentialBreakdown(
        scientific_product_compatibility=max(0, min(20, int(bd_raw.get("scientific_product_compatibility", 0)))),
        emerging_equipment_need=max(
            0, min(30, int(bd_raw.get("emerging_equipment_requirement", bd_raw.get("emerging_equipment_need", 0))))
        ),
        commercial_timing=max(
            0, min(35, int(bd_raw.get("future_buying_potential_and_timing", bd_raw.get("commercial_timing", 0))))
        ),
        financial_institutional_capacity=max(0, min(15, int(bd_raw.get("financial_institutional_capacity", 0)))),
        dimension_justifications={
            str(k): str(v) for k, v in (bd_raw.get("dimension_justifications") or {}).items()
        },
    )
    raw_score = breakdown.total
    flags = raw.get("opportunity_stage_flags") or {}
    conf = str(raw.get("evidence_confidence") or "low").lower()
    if conf not in ("high", "medium", "low"):
        conf = "low"
    disq_st = str(raw.get("disqualifying_evidence_status") or "unresolved").lower()
    if disq_st not in ("clean", "partial_concern", "disqualified", "unresolved"):
        disq_st = "unresolved"
    disp = str(raw.get("commercial_disposition") or "hold").lower()
    if disp not in ("pursue_now", "qualify_further", "reinvestigate", "hold", "disqualify"):
        disp = "hold"

    # Mandatory opportunity-level caps
    cap_reasons: list[str] = []
    cap_values: list[int] = []
    for flag_key, cap_val in _OPPORTUNITY_CAPS:
        if bool(flags.get(flag_key)):
            cap_reasons.append(flag_key)
            cap_values.append(cap_val)
    if disq_st == "disqualified" and "equipment_already_purchased" not in cap_reasons:
        cap_reasons.append("disqualified")
        cap_values.append(25)

    applied_cap = min(cap_values) if cap_values else None
    score = min(raw_score, applied_cap) if applied_cap is not None else raw_score

    # Fail-closed commercial invariants
    if bool(flags.get("indigenous_equipment_development")):
        acq_strategy = "indigenous_build"
    else:
        acq_strategy = str(raw.get("acquisition_strategy") or "unknown").lower()
        if acq_strategy not in ("buy_turnkey", "indigenous_build", "upgrade_component", "shared_facility", "outsource", "unknown"):
            acq_strategy = "unknown"

    if disq_st == "disqualified" or bool(flags.get("equipment_already_purchased")) or bool(flags.get("supplier_already_selected")):
        disp = "disqualify"
    elif acq_strategy == "indigenous_build":
        disp = "hold" if disp in ("pursue_now", "qualify_further") else disp
    elif applied_cap is not None and applied_cap <= 39 and disp in ("pursue_now", "qualify_further"):
        disp = "hold"
    elif disp == "pursue_now" and (score < 80 or conf == "low" or disq_st == "unresolved"):
        disp = "reinvestigate" if (not reinvestigated and score >= 50) else "qualify_further" if score >= 50 else "hold"
    if disp == "reinvestigate" and reinvestigated:
        disp = "qualify_further" if score >= 50 and conf != "low" else "hold"

    # Score A — Sales Outreach Priority (30/25/25/20 = 100)
    ob_raw = raw.get("outreach_breakdown")
    if isinstance(ob_raw, dict) and ob_raw:
        ob_compat = max(0, min(30, int(ob_raw.get("scientific_and_product_compatibility", 0))))
        ob_act = max(0, min(25, int(ob_raw.get("emerging_research_activity", 0))))
        ob_val = max(0, min(25, int(ob_raw.get("proposed_equipment_value", 0))))
        ob_rel = max(0, min(20, int(ob_raw.get("engagement_relevance_and_timing", 0))))
    else:
        ob_compat = min(30, round(breakdown.scientific_product_compatibility * 1.5))
        ob_act = min(25, round(breakdown.emerging_equipment_need * 0.85))
        ob_val = 20 if breakdown.scientific_product_compatibility >= 14 else 12 if breakdown.scientific_product_compatibility >= 8 else 5
        ob_rel = min(20, round(breakdown.commercial_timing * 0.57))
    outreach_cap: int | None = None
    if bool(flags.get("equipment_already_purchased")) or bool(flags.get("supplier_already_selected")):
        outreach_cap = 25
    elif acq_strategy == "indigenous_build":
        outreach_cap = 35
    elif bool(flags.get("existing_equivalent_without_expansion")):
        outreach_cap = 39
    elif bool(flags.get("scientific_relevance_without_buying_rationale")):
        outreach_cap = 49
    components = [ob_compat, ob_act, ob_val, ob_rel]
    raw_outreach_score = sum(components)
    if outreach_cap is not None and raw_outreach_score > outreach_cap:
        scaled = [value * outreach_cap // raw_outreach_score for value in components]
        remaining = outreach_cap - sum(scaled)
        # Preserve the largest evidence-backed dimensions when distributing the
        # integer remainder, keeping the published breakdown consistent.
        for index in sorted(range(len(components)), key=lambda i: components[i], reverse=True):
            if remaining == 0:
                break
            if scaled[index] < components[index]:
                scaled[index] += 1
                remaining -= 1
        ob_compat, ob_act, ob_val, ob_rel = scaled
    outreach_score = sum((ob_compat, ob_act, ob_val, ob_rel))
    outreach_bd = {
        "scientific_and_product_compatibility": ob_compat,
        "emerging_research_activity": ob_act,
        "proposed_equipment_value": ob_val,
        "engagement_relevance_and_timing": ob_rel,
    }

    # Explicit commercial acquisition stage (§21)
    if bool(flags.get("equipment_already_purchased")):
        stage = "purchased_or_installed"
    elif bool(flags.get("supplier_already_selected")):
        stage = "supplier_selected"
    elif bool(flags.get("formal_tender_published_or_underway")):
        stage = "formal_procurement"
    elif acq_strategy == "indigenous_build" or breakdown.scientific_product_compatibility <= 4:
        stage = "commercially_inaccessible_or_incompatible"
    elif score >= 80 and conf != "low" and disp == "pursue_now":
        stage = "qualified_future_buying_opportunity"
    elif score >= 65 and breakdown.emerging_equipment_need >= 18:
        stage = "capability_or_specification_planning"
    elif (
        (score >= 45 or outreach_score >= 60)
        and breakdown.emerging_equipment_need >= 18
        and breakdown.commercial_timing >= 12
    ):
        stage = "emerging_sales_opportunity"
    elif breakdown.scientific_product_compatibility >= 10:
        stage = "scientific_prospect"
    else:
        stage = "watchlist_or_unresolved"

    reinv = str(raw.get("reinvestigation_instructions") or "").strip() or None
    return CommercialValidationReport(
        candidate_key=candidate_key,
        name=name,
        institution=institution,
        product_key=product_key,
        buying_potential_score=score,
        raw_score=raw_score,
        applied_cap=applied_cap,
        applied_cap_reasons=tuple(cap_reasons),
        breakdown=breakdown,
        score_is_probability=False,
        evidence_confidence=conf,  # type: ignore[arg-type]
        disqualifying_evidence_status=disq_st,  # type: ignore[arg-type]
        commercial_disposition=disp,  # type: ignore[arg-type]
        supporting_evidence=tuple(str(x) for x in (raw.get("supporting_evidence") or []) if str(x).strip()),
        weaknesses=tuple(str(x) for x in (raw.get("weaknesses") or []) if str(x).strip()),
        contradictory_evidence=tuple(str(x) for x in (raw.get("contradictory_evidence") or []) if str(x).strip()),
        outstanding_questions=tuple(str(x) for x in (raw.get("outstanding_questions") or []) if str(x).strip()),
        disqualifying_evidence=tuple(str(x) for x in (raw.get("disqualifying_evidence") or []) if str(x).strip()),
        why_future_purchase=str(raw.get("why_future_purchase") or "").strip(),
        why_not_higher=str(raw.get("why_not_higher") or "").strip(),
        why_pursue_or_not=str(raw.get("why_pursue_or_not") or "").strip() or "Insufficient rationale provided.",
        recommended_sales_action=str(raw.get("recommended_sales_action") or "").strip() or "Verify missing signals before outreach.",
        reinvestigation_instructions=reinv,
        reinvestigated=reinvestigated,
        outreach_priority_score=outreach_score,
        outreach_breakdown=outreach_bd,
        acquisition_strategy=acq_strategy,
        procurement_stage=stage,
    )
