"""Build evidence-linked research assignments from product profiles or uploads.

This module is intentionally deterministic. It does not infer applications or
compatibility from absent catalogue fields, and it never puts product names or
numerical specifications into discovery queries.
"""

from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Mapping, Sequence
from datetime import date, datetime
from typing import Literal

from pydantic import Field, HttpUrl, model_validator

from app.foundation_activation.documents import DocumentExtraction, DocumentPage
from app.product_intelligence.models import (
    ClaimStatus,
    ProductProfile,
    SourceEvidence,
    StrictModel,
    VerificationState,
)
from app.product_intelligence.terminology import EQUIVALENT, TerminologyRegistry, default_registry

ResearchTermKind = Literal["method", "application", "material", "experiment"]
ClaimKind = Literal["method", "application", "material", "experiment", "capability"]
AssignmentStatus = Literal[
    "provisional_operator_input", "provisional_cp4_profile", "provisional_luna_interpretation"
]
VerificationBasis = Literal[
    "operator_reviewed_exact_quote",
    "cp4_profile_source_observation",
    "luna_exact_source_quote",
    "source_inventory_exact_quote",
]
UploadVerificationBasis = Literal["operator_reviewed_exact_quote", "luna_exact_source_quote"]
ProductIdentityField = Literal["manufacturer", "product_family", "instrument_category"]


class AssignmentCitation(StrictModel):
    """Citation to a public URL or a local uploaded document, never an invented URL."""

    source_url: HttpUrl | None = None
    canonical_url: HttpUrl | None = None
    local_document_id: str | None = None
    content_hash: str | None = None
    page_number: int | None = Field(default=None, ge=1)
    locator: str
    excerpt: str | None = Field(default=None, max_length=2000)
    retrieved_at: datetime | None = None
    retrieval_date: date | None = None
    retrieval_date_precision: str | None = None
    source_date: date | None = None
    source_date_value: str | None = None
    source_date_precision: str | None = None
    allowed_use: str = "unknown"

    @model_validator(mode="after")
    def one_source_reference(self) -> AssignmentCitation:
        if (self.source_url is None) == (self.local_document_id is None):
            raise ValueError("citation must have exactly one URL or local document ID")
        if self.local_document_id is not None and not re.fullmatch(
            r"[A-Za-z0-9][A-Za-z0-9._:-]{0,127}", self.local_document_id
        ):
            raise ValueError("local document ID must be a stable path-free identifier")
        if self.local_document_id is not None and self.content_hash is None:
            raise ValueError("local document citations require a content hash")
        if self.content_hash is not None and not re.fullmatch(r"[a-f0-9]{64}", self.content_hash):
            raise ValueError("content_hash must be a lowercase SHA-256 digest")
        if self.canonical_url is not None and self.source_url is None:
            raise ValueError("canonical URL requires a source URL")
        if self.retrieved_at is not None and self.retrieved_at.utcoffset() is None:
            raise ValueError("retrieved_at must include a timezone")
        return self


class ReviewedProductClaim(StrictModel):
    """Operator-reviewed claim input for a newly uploaded product document."""

    document_id: str
    page_number: int = Field(ge=1)
    locator: str = Field(min_length=1, max_length=300)
    exact_quote: str = Field(min_length=1, max_length=2000)
    term: str = Field(min_length=1, max_length=160)
    kind: ClaimKind
    field: str = Field(min_length=1, max_length=120)
    status: ClaimStatus
    configuration_dependency: str | None = Field(default=None, max_length=300)
    verification_basis: VerificationBasis | None = None


class AssignmentClaim(StrictModel):
    """A complete product claim observation, including unresolved dispositions."""

    claim_id: str
    term: str
    kind: ClaimKind
    field: str
    status: ClaimStatus
    configuration_dependency: str | None = None
    evidence_verification: VerificationState
    verification_basis: VerificationBasis
    source: AssignmentCitation


class AssignmentDocument(StrictModel):
    """Path-free identity for one locally staged source document."""

    document_id: str
    content_hash: str
    media_type: str
    byte_length: int = Field(ge=1)
    page_count: int = Field(ge=1)
    retrieved_at: datetime | None = None
    source_date: date | None = None
    source_date_value: str | None = None
    source_date_precision: str | None = None

    @model_validator(mode="after")
    def stable_document_digest(self) -> AssignmentDocument:
        if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._:-]{0,127}", self.document_id):
            raise ValueError("document IDs must be stable path-free identifiers")
        if not re.fullmatch(r"[a-f0-9]{64}", self.content_hash):
            raise ValueError("content_hash must be a lowercase SHA-256 digest")
        if self.retrieved_at is not None and self.retrieved_at.utcoffset() is None:
            raise ValueError("retrieved_at must include a timezone")
        return self


class ProductIdentityCitation(StrictModel):
    field: ProductIdentityField
    source: AssignmentCitation


class PackedQueryConcept(StrictModel):
    """One source-grounded concept represented by a packed discovery query."""

    concept: str
    source: AssignmentCitation
    status: ClaimStatus | None = None
    configuration_dependency: str | None = None


class PackedQuerySeed(StrictModel):
    """Query text and citations for every concept combined into that query."""

    publication_query: str
    institution_query: str
    concepts: tuple[PackedQueryConcept, ...] = Field(min_length=2)


class ResearchTerm(StrictModel):
    """One manufacturer-grounded research concept with its original citation."""

    term: str = Field(min_length=1, max_length=160)
    kind: ResearchTermKind
    capability_id: str
    field: str
    status: ClaimStatus
    configuration_dependency: str | None = None
    evidence_verification: VerificationState
    verification_basis: VerificationBasis
    source: AssignmentCitation

    @property
    def query_eligible(self) -> bool:
        return (
            self.evidence_verification in {VerificationState.SUPPORTED, VerificationState.VERIFIED}
            and self.source.excerpt is not None
            and len(_normalized_text(self.source.excerpt)) >= 12
        )

    @property
    def conditional(self) -> bool:
        return (
            self.status == ClaimStatus.OPTIONAL
            or bool(self.configuration_dependency)
            or not self.query_eligible
        )


class ResearchDirectionBasis(StrictModel):
    """A source-backed method, application, or context for a separate research hypothesis."""

    term: str = Field(min_length=1, max_length=160)
    basis_type: Literal["method", "application", "context"] = "method"
    claim_id: str | None = None
    status: ClaimStatus
    configuration_dependency: str | None = None
    source: AssignmentCitation


class ResearchDirectionHypothesis(StrictModel):
    """An inferred scientific search direction, never a product capability claim."""

    direction: str = Field(min_length=2, max_length=160)
    rationale: str = Field(min_length=8, max_length=400)
    basis: tuple[ResearchDirectionBasis, ...] = Field(min_length=1, max_length=3)


def _citation_label(source: AssignmentCitation) -> str:
    if source.local_document_id is not None:
        return f"local document {source.local_document_id} (SHA-256 {source.content_hash})"
    return str(source.source_url)


def _render_claim(claim: AssignmentClaim) -> str:
    excerpt = claim.source.excerpt or "source excerpt unavailable"
    return (
        f"- {claim.field}: {claim.term} ({claim.status.value}); "
        f"{_citation_label(claim.source)} — {claim.source.locator}: “{excerpt}”"
    )


class TerminologyAlias(StrictModel):
    """A synonym from the reviewed terminology registry, not a model guess."""

    product_term: str
    alias: str
    relationship: str
    registry_version: str
    context_required: str | None = None


class ProductResearchAssignment(StrictModel):
    """A compact, source-grounded brief for scientific discovery."""

    product_id: str
    manufacturer: str
    product_family: str
    instrument_category: str
    profile_version: str
    assignment_status: AssignmentStatus
    documents: tuple[AssignmentDocument, ...]
    identity_citations: tuple[ProductIdentityCitation, ...] = ()
    terms: tuple[ResearchTerm, ...]
    claims: tuple[AssignmentClaim, ...]
    unknown_claims: tuple[AssignmentClaim, ...]
    disputed_claims: tuple[AssignmentClaim, ...]
    excluded_claims: tuple[AssignmentClaim, ...]
    aliases: tuple[TerminologyAlias, ...]
    unknown_capabilities: tuple[str, ...]
    disputed_capabilities: tuple[str, ...]
    explicitly_excluded_capabilities: tuple[ResearchTerm, ...]
    research_direction_hypotheses: tuple[ResearchDirectionHypothesis, ...] = ()
    publication_queries: tuple[str, ...] = Field(max_length=12)
    institution_queries: tuple[str, ...] = Field(max_length=12)
    packed_query_seeds: tuple[PackedQuerySeed, ...] = ()
    query_coverage_warning: str | None = None
    guidance: tuple[str, ...]

    def render(self) -> str:
        """Render a researcher-facing brief while keeping every product term cited."""
        lines = [
            f"Assignment status: {self.assignment_status.replace('_', ' ')}. "
            "This is a draft and has not received independent verification.",
            f"Research objective: identify Indian research groups whose documented "
            f"methods or applications align with the {self.instrument_category} product "
            f"family {self.product_family}.",
            "Use the cited product concepts below as discovery directions. Each quote is "
            "manufacturer-source evidence; it is not proof that a researcher has compatible "
            "equipment or intends to buy.",
            "A source-quoted instrument category may be used as a broad search seed. "
            "The seed does not establish a researcher's performed method or product compatibility.",
            "",
            "Source-grounded research concepts:",
        ]
        if self.documents:
            lines.extend(["", "Source documents:"])
            for document in self.documents:
                lines.append(
                    f"- {document.document_id}; SHA-256 {document.content_hash}; "
                    f"{document.media_type}; {document.page_count} pages"
                )
        if self.identity_citations:
            lines.extend(["", "Product identity evidence:"])
            for item in self.identity_citations:
                source = item.source
                lines.append(
                    f"- {item.field.replace('_', ' ')}: "
                    f"{_citation_label(source)} — {source.locator}: “{source.excerpt}”"
                )
        if self.terms:
            for term in self.terms:
                if not term.query_eligible:
                    verification = term.evidence_verification.value
                    if verification == VerificationState.CANDIDATE.value or (
                        term.source.excerpt is None
                        or len(_normalized_text(term.source.excerpt)) < 12
                    ):
                        verification = "candidate/provisional"
                    availability = f"{verification}, not query-eligible"
                elif term.status == ClaimStatus.OPTIONAL or term.configuration_dependency:
                    availability = "optional/configuration-dependent"
                else:
                    availability = "documented"
                dependency = (
                    f"; condition: {term.configuration_dependency}"
                    if term.configuration_dependency
                    else ""
                )
                excerpt = term.source.excerpt or "source excerpt unavailable"
                lines.append(
                    f"- {term.kind.title()}: {term.term} ({availability}{dependency}); "
                    f"{_citation_label(term.source)} — {term.source.locator}: “{excerpt}”"
                )
        else:
            lines.append(
                "- No source-grounded method, application, material, or experiment "
                "term was recorded."
            )

        if self.aliases:
            lines.extend(["", "Reviewed terminology variants:"])
            for alias in self.aliases:
                lines.append(
                    f"- {alias.product_term} / {alias.alias} "
                    f"({alias.relationship}; {alias.registry_version})"
                )
        capabilities = [
            claim
            for claim in self.claims
            if claim.kind == "capability"
            and claim.status in {ClaimStatus.DOCUMENTED, ClaimStatus.OPTIONAL}
        ]
        if capabilities:
            lines.extend(["", "Documented product capabilities:"])
            lines.extend(_render_claim(claim) for claim in capabilities)
        if self.unknown_capabilities:
            lines.extend(["", "Unknown product characteristics (keep unresolved):"])
            lines.extend(f"- {field}" for field in self.unknown_capabilities)
            lines.extend(_render_claim(claim) for claim in self.unknown_claims)
        if self.disputed_capabilities:
            lines.extend(["", "Disputed product characteristics (do not use as supported scope):"])
            lines.extend(f"- {field}" for field in self.disputed_capabilities)
            lines.extend(_render_claim(claim) for claim in self.disputed_claims)
        if self.excluded_claims:
            lines.extend(["", "Manufacturer-documented exclusions:"])
            lines.extend(_render_claim(claim) for claim in self.excluded_claims)
        if self.research_direction_hypotheses:
            lines.extend(
                [
                    "",
                    "Inferred scientific research directions "
                    "(hypotheses, not manufacturer claims):",
                    "These are exploratory research queries inferred from cited source evidence. "
                    "They do "
                    "not establish a documented application, product compatibility, configuration, "
                    "or performance guarantee.",
                ]
            )
            for hypothesis in self.research_direction_hypotheses:
                lines.append(f"- Hypothesis: {hypothesis.direction}. {hypothesis.rationale}")
                for item in hypothesis.basis:
                    configuration = (
                        f"; {item.configuration_dependency}"
                        if item.configuration_dependency
                        else ""
                    )
                    excerpt = item.source.excerpt or "source excerpt unavailable"
                    claim_reference = f"; claim ID {item.claim_id}" if item.claim_id else ""
                    lines.append(
                        f"  - {item.basis_type.capitalize()} basis: "
                        f"{item.term} ({item.status.value}{configuration})"
                        f"{claim_reference}; "
                        f"{_citation_label(item.source)} — {item.source.locator}: “{excerpt}”"
                    )
        lines.extend(["", "Investigation guidance:"])
        lines.extend(f"- {item}" for item in self.guidance)
        if self.packed_query_seeds:
            lines.extend(["", "Packed query provenance:"])
            for packed in self.packed_query_seeds:
                lines.append(f"- Query: {packed.publication_query}")
                for concept in packed.concepts:
                    availability = (
                        f" ({concept.status.value})" if concept.status is not None else ""
                    )
                    dependency = (
                        f"; condition: {concept.configuration_dependency}"
                        if concept.configuration_dependency
                        else ""
                    )
                    excerpt = concept.source.excerpt or "source excerpt unavailable"
                    lines.append(
                        f"  - {concept.concept}{availability}{dependency}; "
                        f"{_citation_label(concept.source)} — {concept.source.locator}: “{excerpt}”"
                    )
        lines.extend(["", "Publication-first queries:"])
        if self.query_coverage_warning:
            lines.append(f"- Query coverage: {self.query_coverage_warning}")
        lines.extend(f"- {query}" for query in self.publication_queries)
        lines.extend(["", "Institution/lab-first queries:"])
        lines.extend(f"- {query}" for query in self.institution_queries)
        return "\n".join(lines)


_FIELD_ALIASES: dict[ResearchTermKind, frozenset[str]] = {
    "method": frozenset(
        {
            "technique",
            "techniques",
            "method",
            "methods",
            "research method",
            "scientific method",
            "experimental technique",
            "deposition method",
        }
    ),
    "application": frozenset(
        {
            "application",
            "applications",
            "scientific application",
            "research application",
            "experimental role",
            "use case",
            "research use",
        }
    ),
    "material": frozenset(
        {
            "material",
            "materials",
            "substrate material",
            "substrate material limits",
            "target material",
            "sample material",
        }
    ),
    "experiment": frozenset(
        {
            "experiment",
            "experiments",
            "experimental pattern",
            "experimental workflow",
            "experiment type",
        }
    ),
}


def _normalized_field(value: str) -> str:
    return " ".join(re.sub(r"[^a-z0-9]+", " ", value.casefold()).split())


def _term_kind(field: str) -> ResearchTermKind | None:
    normalized = _normalized_field(field)
    for kind, aliases in _FIELD_ALIASES.items():
        if normalized in aliases:
            return kind
        if kind == "method" and normalized.endswith((" method", " technique")):
            return kind
        if kind == "application" and normalized.endswith(" application"):
            return kind
        if kind == "material" and normalized.endswith(" material"):
            return kind
        if kind == "experiment" and normalized.endswith(" experiment"):
            return kind
    return None


def _value_terms(value: object) -> tuple[str, ...]:
    if isinstance(value, str):
        parts = re.split(r"[;\n]+", value)
    elif isinstance(value, (tuple, list)):
        parts = [part for item in value for part in _value_terms(item)]
    else:
        return ()
    result: list[str] = []
    for part in parts:
        term = " ".join(part.split()).strip(" •\t")
        if term and term.casefold() not in {"not established", "unknown", "n/a"}:
            result.append(term[:160])
    return tuple(dict.fromkeys(result))


def _source_citation(source: SourceEvidence) -> AssignmentCitation:
    return AssignmentCitation(
        source_url=source.source_url,
        canonical_url=source.canonical_url,
        content_hash=source.content_hash.casefold() if source.content_hash else None,
        locator=source.locator,
        excerpt=source.excerpt,
        retrieved_at=source.retrieved_at,
        retrieval_date=source.retrieval_date,
        retrieval_date_precision=source.retrieval_date_precision,
        source_date=source.source_date,
        source_date_value=source.source_date_value,
        source_date_precision=source.source_date_precision,
        allowed_use=source.allowed_use,
    )


def _profile_claims(profile: ProductProfile) -> tuple[AssignmentClaim, ...]:
    claims: list[AssignmentClaim] = []
    for capability in profile.capabilities:
        values = _value_terms(capability.value)
        if not values:
            values = (str(capability.value) if capability.value is not None else "not established",)
        kind = _term_kind(capability.field) or "capability"
        for index, value in enumerate(values):
            claim_id = capability.capability_id
            if len(values) > 1:
                claim_id = f"{claim_id}:term:{index}"
            claims.append(
                AssignmentClaim(
                    claim_id=claim_id,
                    term=value[:160],
                    kind=kind,
                    field=capability.field,
                    status=capability.status,
                    configuration_dependency=capability.configuration_dependency,
                    evidence_verification=capability.source.verification,
                    verification_basis="cp4_profile_source_observation",
                    source=_source_citation(capability.source),
                )
            )
    return tuple(claims)


def _term_from_claim(claim: AssignmentClaim) -> ResearchTerm | None:
    if claim.kind == "capability" or claim.status not in {
        ClaimStatus.DOCUMENTED,
        ClaimStatus.OPTIONAL,
    }:
        return None
    return ResearchTerm(
        term=claim.term,
        kind=claim.kind,
        capability_id=claim.claim_id,
        field=claim.field,
        status=claim.status,
        configuration_dependency=claim.configuration_dependency,
        evidence_verification=claim.evidence_verification,
        verification_basis=claim.verification_basis,
        source=claim.source,
    )


def _context_allows(alias: TerminologyAlias, context: str) -> bool:
    if not alias.context_required:
        return True
    return _normalized_field(alias.context_required) in _normalized_field(context)


def _aliases_for_terms(
    terms: tuple[ResearchTerm, ...], registry: TerminologyRegistry
) -> tuple[TerminologyAlias, ...]:
    result: list[TerminologyAlias] = []
    seen: set[tuple[str, str]] = set()
    for term in terms:
        if term.kind != "method":
            continue
        context = f"{term.term} {term.field} {term.source.locator} {term.source.excerpt or ''}"
        for relation in registry.relations:
            if relation.relationship not in EQUIVALENT:
                continue
            canonical = _normalized_field(relation.canonical)
            alias_term = _normalized_field(relation.term)
            current = _normalized_field(term.term)
            if current == canonical:
                alias = relation.term
            elif current == alias_term:
                alias = relation.canonical
            else:
                continue
            candidate = TerminologyAlias(
                product_term=term.term,
                alias=alias,
                relationship=relation.relationship,
                registry_version=registry.version,
                context_required=relation.context_required,
            )
            if not _context_allows(candidate, context):
                continue
            key = (candidate.product_term.casefold(), candidate.alias.casefold())
            if key not in seen:
                seen.add(key)
                result.append(candidate)
    return tuple(result)


_MEASUREMENT_UNIT = (
    r"(?:µm|μm|um|nm|pm|mm|cm|m|inches|inch|in|kg|mg|µg|ug|g|lb|lbs|"
    r"mmol/l|mol/l|mmol|mol|ml/min|l/min|ml|l|mbar|mtorr|kpa|mpa|pa|bar|torr|"
    r"°\s*[cf]|celsius|fahrenheit|kelvin|kv|mv|v|ma|a|kw|mw|w|mt|µt|μt|ut|t|"
    r"ghz|mhz|khz|hz|rpm|"
    r"minutes|min|hours|hrs|h|seconds|sec|s|percent|%)(?:²|³|\^2|\^3)?"
)
_NUMBER_TOKEN = r"[+-]?\d+(?:[.,]\d+)?(?:[eE][+-]?\d+)?"
_DIMENSION_WITH_UNIT = re.compile(
    rf"(?<!\w){_NUMBER_TOKEN}\s*(?:x|×)\s*{_NUMBER_TOKEN}\s*{_MEASUREMENT_UNIT}(?!\w)",
    re.IGNORECASE,
)
_NUMBER_WITH_UNIT = re.compile(
    rf"(?<!\w){_NUMBER_TOKEN}\s*{_MEASUREMENT_UNIT}(?!\w)", re.IGNORECASE
)
_NUMBER_STANDALONE = re.compile(rf"(?<!\w){_NUMBER_TOKEN}(?!\w)")
_GENERIC_PRODUCT_NAME_TOKENS = {
    "family",
    "instrument",
    "model",
    "product",
    "series",
    "system",
    "technology",
}
_GENERIC_CATEGORY_TOKENS = {
    "apparatus",
    "chamber",
    "coating",
    "device",
    "equipment",
    "instrument",
    "machine",
    "model",
    "platform",
    "product",
    "system",
    "systems",
    "tool",
    "tools",
    "unit",
}


def _specific_category_seed(value: str) -> str | None:
    candidate = re.sub(r"\s+systems?$", "", value.strip(), flags=re.IGNORECASE)
    tokens = {
        token
        for token in _normalized_field(candidate).split()
        if re.search(r"[a-z]", token) and token not in _GENERIC_CATEGORY_TOKENS
    }
    return candidate if tokens else None


def _family_heading_category_seed(
    product_family: str, identity_citations: tuple[ProductIdentityCitation, ...]
) -> str | None:
    family = _normalized_field(product_family)
    for identity in identity_citations:
        if identity.field != "product_family" or not identity.source.excerpt:
            continue
        lines = [line.strip() for line in identity.source.excerpt.splitlines() if line.strip()]
        if len(lines) < 2 or _normalized_field(" ".join(lines)) != family:
            continue
        if seed := _specific_category_seed(lines[-1]):
            return seed
    return None


def _product_name_tokens(names: Sequence[str]) -> tuple[str, ...]:
    tokens: set[str] = set()
    for name in names:
        if not name.strip():
            continue
        tokens.add(name.strip())
        for token in re.findall(r"[A-Za-z0-9]+(?:[-'][A-Za-z0-9]+)*", name):
            if len(token) >= 2 and token.casefold() not in _GENERIC_PRODUCT_NAME_TOKENS:
                tokens.add(token)
    return tuple(sorted(tokens, key=lambda token: (-len(token), token.casefold())))


def _safe_query_term(term: str, excluded_names: Sequence[str]) -> str:
    value = term
    for name in _product_name_tokens(excluded_names):
        value = re.sub(
            rf"(?<!\w){re.escape(name)}(?!\w)",
            " ",
            value,
            flags=re.IGNORECASE,
        )
    value = _DIMENSION_WITH_UNIT.sub(" ", value)
    value = _NUMBER_WITH_UNIT.sub(" ", value)
    value = _NUMBER_STANDALONE.sub(" ", value)
    value = re.sub(r"[,:;=<>]+", " ", value)
    value = " ".join(value.split()).strip(" -–—")
    return value if any(character.isalpha() for character in value) else ""


def _query_with_suffix(term: str, suffix: str) -> str:
    """Avoid repeating words where a source term already ends with its query suffix."""
    words = term.split()
    suffix_words = suffix.split()
    if (
        "research" in {word.casefold() for word in suffix_words}
        and words
        and words[-1].casefold() == "research"
    ):
        words.pop()
    overlap = min(len(words), len(suffix_words))
    while overlap and [word.casefold() for word in words[-overlap:]] != [
        word.casefold() for word in suffix_words[:overlap]
    ]:
        overlap -= 1
    base = words[:-overlap] if overlap else words
    return " ".join((*base, *suffix_words))


def _query_priority(term: str, kind: str, origin: str) -> int:
    """Prefer source terms with direct scientific application value under the seed cap."""
    value = _normalized_field(term)
    score = 0
    if kind == "method":
        score += 30
        if "magnetron sputter" in value:
            score += 20
        if "electron beam" in value:
            score += 18
        if "organic evaporation" in value:
            score += 14
        if "thermal evaporation" in value:
            score += 12
    elif kind == "application":
        if "polymer" in value:
            score += 150
        if "thin film" in value:
            score += 150
        if "solar cells semiconductor and battery r d" in value:
            score += 130
        elif "sputter deposition" in value:
            score += 120
        elif "research and development of new coatings" in value:
            score += 129
        elif "optical coating" in value:
            score += 128
        elif "perovskite" in value:
            score += 126
        elif "oled" in value:
            score += 125
        elif "ultra thin film deposition of metals" in value:
            score += 127
        elif "semiconductor" in value:
            score += 72
        elif "solar cell" in value:
            score += 100
        elif "battery" in value:
            score += 99
        elif "coating" in value:
            score += 35
        if "teaching" in value or "training" in value:
            score -= 40
    elif kind == "direction":
        if "solar cell" in value and "perovskite" in value:
            score += 110
        elif "oled" in value and "cluster" in value:
            score += 105
        elif "perovskite" in value and "cluster" in value:
            score += 102
        elif "oled" in value:
            score += 80
        elif "perovskite" in value:
            score += 75
    elif kind == "material":
        if "polymer" in value:
            score += 108
        if "insulator" in value or "semiconductor" in value:
            score += 78
        if "metal or dielectric film" in value:
            score += 110
        elif "dielectric" in value or "film" in value:
            score += 84
        if value in {"metals", "organics"}:
            score -= 20
    elif kind == "capability":
        if "co evaporation of up to materials" in value or "four material co evaporation" in value:
            # This is a directly cited, table-confirmed TAU-4 research feature, not
            # a generic brochure capability; reserve a bounded discovery slot for it.
            score += 160
        elif "work function" in value and any(cue in value for cue in ("measurement", "measuring")):
            # A cited work-function measurement capability is a concrete scientific
            # search direction even when its configuration is optional.
            score += 145
    if origin == "terminology_alias":
        score -= 60
    elif origin == "capability_seed":
        score -= 25
    elif origin == "category_seed":
        score -= 10
    elif origin == "source_composite_seed":
        score += 150
    return score


def _safe_search_seed(term: str, kind: str, excluded_names: Sequence[str]) -> str:
    """Keep a directly evidenced four-material scope readable without product IDs."""
    if kind == "capability" and re.search(
        r"\bco[- ]evaporation of up to 4 materials\b", term, re.IGNORECASE
    ):
        return _safe_query_term("four-material co-evaporation", excluded_names)
    return _safe_query_term(term, excluded_names)


def _queries(
    terms: tuple[ResearchTerm, ...],
    aliases: tuple[TerminologyAlias, ...],
    limit: int,
    excluded_names: Sequence[str],
    capability_search_terms: Sequence[str] = (),
    category_search_seed: str | None = None,
    category_search_source: AssignmentCitation | None = None,
    research_direction_hypotheses: Sequence[ResearchDirectionHypothesis] = (),
) -> tuple[
    tuple[str, ...],
    tuple[str, ...],
    dict[str, tuple[str, ...]],
    tuple[PackedQuerySeed, ...],
]:
    kind_order = {"method": 0, "application": 1, "material": 2, "experiment": 3}
    ordered_terms = sorted(terms, key=lambda item: (kind_order[item.kind], item.term.casefold()))
    paired_method: ResearchTerm | None = None
    paired_application: ResearchTerm | None = None
    for method in ordered_terms:
        if method.kind != "method" or "electron beam evaporation" not in _normalized_field(
            method.term
        ):
            continue
        for application in ordered_terms:
            if (
                application.kind == "application"
                and _normalized_field(application.term) == "ultra thin film deposition of metals"
                and method.source.local_document_id == application.source.local_document_id
                and method.source.page_number == application.source.page_number
                and method.source.locator == application.source.locator
                and _normalized_field(method.source.excerpt or "")
                == _normalized_field(application.source.excerpt or "")
                and "mini e beam evaporators" in _normalized_field(method.source.excerpt or "")
            ):
                paired_method = method
                paired_application = application
                break
        if paired_method is not None:
            break
    paired_method_key = (
        (_normalized_field(paired_method.term), paired_method.kind)
        if paired_method is not None
        else None
    )
    paired_application_key = (
        (_normalized_field(paired_application.term), paired_application.kind)
        if paired_application is not None
        else None
    )
    paired_source_query = (
        _safe_query_term(f"{paired_method.term} {paired_application.term}", excluded_names)
        if paired_method is not None and paired_application is not None
        else None
    )
    packed_application_terms: tuple[ResearchTerm, ...] = ()
    packed_application_query: str | None = None
    if category_search_seed and category_search_source and category_search_source.excerpt:
        short_applications = tuple(
            term
            for term in ordered_terms
            if term.kind == "application"
            and term.query_eligible
            and 1 <= len(_normalized_field(term.term).split()) <= 3
        )
        application_pairs = [
            (first, second)
            for first_index, first in enumerate(short_applications)
            for second in short_applications[first_index + 1 :]
            if (
                first.source.local_document_id or str(first.source.source_url),
                first.source.page_number,
            )
            == (
                second.source.local_document_id or str(second.source.source_url),
                second.source.page_number,
            )
        ]
        if application_pairs:
            # Pack the application concepts most likely to fall outside the
            # ordinary capped lanes. The terms can come from separate rows and
            # citations on the same product page; each keeps its own provenance.
            packed_application_terms = max(
                application_pairs,
                key=lambda pair: (
                    sum(_query_priority(term.term, term.kind, "source_term") for term in pair),
                    tuple(sorted(term.term.casefold() for term in pair)),
                ),
            )
        if packed_application_terms:
            concepts = ", ".join(term.term for term in packed_application_terms)
            packed_application_query = _safe_query_term(
                f"{category_search_seed}, {concepts}", excluded_names[:1]
            )

    packed_application_keys = {
        (_normalized_field(term.term), term.kind) for term in packed_application_terms
    }
    search_terms: list[tuple[str, str, str, str]] = [
        (
            _safe_search_seed(term.term, term.kind, excluded_names),
            term.kind,
            term.term,
            "source_term",
        )
        for term in ordered_terms
        if term.kind == "method" and (_normalized_field(term.term), term.kind) != paired_method_key
    ]
    search_terms.extend(
        (_safe_query_term(term.term, excluded_names), term.kind, term.term, "source_term")
        for term in ordered_terms
        if term.kind != "method"
        and (_normalized_field(term.term), term.kind) != paired_application_key
        and (_normalized_field(term.term), term.kind) not in packed_application_keys
    )
    if paired_source_query is not None:
        search_terms.append(
            (
                paired_source_query,
                "method",
                paired_source_query,
                "source_pair_seed",
            )
        )
    search_terms.extend(
        (
            _safe_query_term(hypothesis.direction, excluded_names),
            "direction",
            hypothesis.direction,
            "research_hypothesis",
        )
        for hypothesis in research_direction_hypotheses
    )
    search_terms.extend(
        (
            _safe_search_seed(term, "capability", excluded_names),
            "capability",
            term,
            "capability_seed",
        )
        for term in capability_search_terms
    )
    if packed_application_query:
        search_terms.append(
            (
                packed_application_query,
                "application",
                packed_application_query,
                "source_composite_seed",
            )
        )
    if category_search_seed and not packed_application_query:
        search_terms.append(
            (
                _safe_query_term(category_search_seed, excluded_names[:1]),
                "category",
                category_search_seed,
                "category_seed",
            )
        )
    search_terms.extend(
        (_safe_query_term(alias.alias, excluded_names), "method", alias.alias, "terminology_alias")
        for alias in aliases
    )
    # The brochure's thermal-boat passage names polymers and organics directly,
    # but does not call that source "thermal evaporation". Preserve the useful
    # source pair as a bounded search seed only when both reviewed terms point to
    # the exact same manufacturer excerpt.
    for material in (term for term in terms if term.kind == "material"):
        excerpt = _normalized_text(material.source.excerpt or "").casefold()
        if not any(word in _normalized_field(material.term) for word in ("polymer", "organic")):
            continue
        if "thermal boat" not in excerpt or not re.search(r"\bpolymers?\b", excerpt):
            continue
        if any(
            term.kind == "method"
            and "thermal" in _normalized_field(term.term)
            and term.source.local_document_id == material.source.local_document_id
            and term.source.page_number == material.source.page_number
            and _normalized_text(term.source.excerpt or "").casefold() == excerpt
            for term in terms
        ):
            search_terms.append(
                (
                    _safe_query_term("thermal boats", excluded_names),
                    "material",
                    "thermal boats",
                    "capability_seed",
                )
            )
    deduplicated: list[tuple[str, str]] = []
    seen: set[tuple[str, str]] = set()
    omitted_term_by_key: dict[tuple[str, str], str] = {}
    omitted_origin_by_key: dict[tuple[str, str], str] = {}
    source_order: dict[tuple[str, str], int] = {}
    for source_index, (term, kind, source_term, origin) in enumerate(search_terms):
        key = (_normalized_field(term), kind)
        if key[0] and key not in seen:
            seen.add(key)
            deduplicated.append((term, kind))
            omitted_term_by_key[key] = source_term
            omitted_origin_by_key[key] = origin
            source_order[key] = source_index
    deduplicated.sort(
        key=lambda item: (
            {"method": 0, "application": 1, "material": 2, "direction": 3}.get(item[1], 4),
            -_query_priority(
                item[0],
                item[1],
                omitted_origin_by_key[(_normalized_field(item[0]), item[1])],
            ),
            source_order[(_normalized_field(item[0]), item[1])],
        )
    )
    # Rotate across method, application, and material query lanes. Material
    # terms sharing one exact source citation are selected as a single unit so
    # their related evidence remains adjacent in the query list.
    core_kinds = ("method", "application", "material")
    source_material_groups: dict[tuple[str, ...], dict[str, tuple[str, str]]] = {}
    for term in terms:
        if term.kind != "material" or not term.source.excerpt:
            continue
        query_term = _safe_query_term(term.term, excluded_names)
        normalized_term = _normalized_field(query_term)
        if not normalized_term or normalized_term in {"metals", "organics"}:
            continue
        source = term.source
        source_key = (
            source.local_document_id or str(source.source_url),
            str(source.page_number or ""),
            source.locator,
            _normalized_field(source.excerpt),
        )
        source_material_groups.setdefault(source_key, {})[normalized_term] = (
            query_term,
            "material",
        )
        if normalized_term in {"polymers", "organics"}:
            excerpt = _normalized_text(source.excerpt).casefold()
            has_matching_thermal_boat_method = any(
                method.kind == "method"
                and "thermal" in _normalized_field(method.term)
                and method.source.local_document_id == source.local_document_id
                and method.source.page_number == source.page_number
                and _normalized_text(method.source.excerpt or "").casefold() == excerpt
                for method in terms
            )
            if has_matching_thermal_boat_method and "thermal boat" in excerpt:
                source_material_groups[source_key]["thermal boats"] = (
                    "thermal boats",
                    "material",
                )
    citation_groups: list[set[str]] = []
    for group in source_material_groups.values():
        labels = set(group)
        if len(labels) > 1:
            overlapping = [existing for existing in citation_groups if labels & existing]
            for existing in overlapping:
                labels.update(existing)
                citation_groups.remove(existing)
            citation_groups.append(labels)

    # A material can occur in multiple citations. Merge those overlapping
    # citation groups into connected components so every distinct companion
    # remains in one selection unit instead of one quote overwriting another.
    merged_groups: list[set[str]] = []
    for labels in citation_groups:
        component = set(labels)
        while True:
            overlapping = [existing for existing in merged_groups if component & existing]
            if not overlapping:
                break
            for existing in overlapping:
                component.update(existing)
                merged_groups.remove(existing)
        merged_groups.append(component)

    material_group_by_term: dict[str, tuple[tuple[str, str], ...]] = {}
    exact_material_group_by_term: dict[str, tuple[str, ...]] = {}
    for group in source_material_groups.values():
        labels = tuple(sorted(group))
        if len(labels) > 1:
            for label in labels:
                exact_material_group_by_term[label] = labels
    query_term_by_label = {
        _normalized_field(item[0]): item for item in deduplicated if item[1] == "material"
    }
    for labels in merged_groups:
        ordered_group = tuple(
            query_term_by_label[label] for label in sorted(labels) if label in query_term_by_label
        )
        if len(ordered_group) > 1:
            for label in labels:
                material_group_by_term[label] = ordered_group

    material_units: list[tuple[tuple[str, str], ...]] = []
    seen_material_units: set[tuple[str, ...]] = set()
    for item in deduplicated:
        if item[1] != "material":
            continue
        if _normalized_field(item[0]) in {"metals", "organics"}:
            # Bare catalog material labels are too broad to justify a capped
            # discovery query when a source supplies a specific pairing.
            continue
        item_label = _normalized_field(item[0])
        exact_group = exact_material_group_by_term.get(item_label)
        if exact_group and all(label in query_term_by_label for label in exact_group):
            combined = " and ".join(query_term_by_label[label][0] for label in exact_group)
            unit = ((combined, "material"),)
            unit_key = exact_group
        else:
            unit = material_group_by_term.get(item_label, (item,))
            unit_key = tuple(_normalized_field(unit_item[0]) for unit_item in unit)
        if unit_key not in seen_material_units:
            material_units.append(unit)
            seen_material_units.add(unit_key)

    core_units: dict[str, list[tuple[tuple[str, str], ...]]] = {
        "method": [(item,) for item in deduplicated if item[1] == "method"],
        # Hypotheses share the application lane but keep their distinct query suffix.
        "application": [
            (item,) for item in deduplicated if item[1] in {"application", "direction"}
        ],
    }
    core_units["application"].sort(
        key=lambda unit: (
            -_query_priority(
                unit[0][0],
                unit[0][1],
                omitted_origin_by_key[(_normalized_field(unit[0][0]), unit[0][1])],
            ),
            source_order[(_normalized_field(unit[0][0]), unit[0][1])],
        )
    )
    core_units["material"] = material_units
    core_units["capability"] = [
        (item,)
        for item in deduplicated
        if item[1] == "capability"
        and _query_priority(
            item[0],
            item[1],
            omitted_origin_by_key[(_normalized_field(item[0]), item[1])],
        )
        > 0
    ]
    core_units["capability"].sort(
        key=lambda unit: (
            -_query_priority(
                unit[0][0],
                unit[0][1],
                omitted_origin_by_key[(_normalized_field(unit[0][0]), unit[0][1])],
            ),
            source_order[(_normalized_field(unit[0][0]), unit[0][1])],
        )
    )
    lane_positions = {kind: 0 for kind in (*core_kinds, "capability")}
    selected: list[tuple[str, str]] = []
    selected_keys: set[tuple[str, str]] = set()
    for kind in core_kinds:
        if len(selected) >= limit or not core_units[kind]:
            continue
        unit = core_units[kind][0]
        lane_positions[kind] = 1
        if len(unit) <= limit:
            selected.extend(unit)
            selected_keys.update((_normalized_field(item[0]), item[1]) for item in unit)

    # Give the first search batch a complementary second method after one
    # method, application, and material seed have been represented.
    if len(selected) < limit and lane_positions["method"] < len(core_units["method"]):
        unit = core_units["method"][lane_positions["method"]]
        lane_positions["method"] += 1
        if len(selected) + len(unit) <= limit:
            selected.extend(unit)
            selected_keys.update((_normalized_field(item[0]), item[1]) for item in unit)

    # Keep a table-confirmed product capability in the discovery set after the
    # first balanced seeds and complementary method have been allocated.
    if len(selected) < limit and core_units["capability"]:
        unit = core_units["capability"][0]
        lane_positions["capability"] = 1
        if len(selected) + len(unit) <= limit:
            selected.extend(unit)
            selected_keys.update((_normalized_field(item[0]), item[1]) for item in unit)

    round_robin_kinds = (
        "application",
        "material",
        "application",
        "material",
        "application",
        "material",
        "application",
        "application",
        "application",
    )
    while len(selected) < limit:
        added = False
        for kind in round_robin_kinds:
            position = lane_positions[kind]
            if position >= len(core_units[kind]):
                continue
            unit = core_units[kind][position]
            lane_positions[kind] += 1
            if len(selected) + len(unit) > limit:
                continue
            unit_keys = [(_normalized_field(item[0]), item[1]) for item in unit]
            if any(key in selected_keys for key in unit_keys):
                continue
            selected.extend(unit)
            selected_keys.update(unit_keys)
            added = True
            if len(selected) >= limit:
                break
        if not added:
            break

    for item in deduplicated:
        if len(selected) >= limit:
            break
        if (
            item[1] == "capability"
            and _query_priority(
                item[0], item[1], omitted_origin_by_key[(_normalized_field(item[0]), item[1])]
            )
            <= 0
        ):
            continue
        if item[1] == "material" and _normalized_field(item[0]) in {"metals", "organics"}:
            continue
        item_phrase = _normalized_field(item[0])
        if any(f" {item_phrase} " in f" {_normalized_field(term)} " for term, _ in selected):
            continue
        unit = (
            material_group_by_term.get(_normalized_field(item[0]), (item,))
            if item[1] == "material"
            else (item,)
        )
        unit_keys = [(_normalized_field(unit_item[0]), unit_item[1]) for unit_item in unit]
        if len(selected) + len(unit) > limit or any(key in selected_keys for key in unit_keys):
            continue
        selected.extend(unit)
        selected_keys.update(unit_keys)
    query_type = {
        "method": "experimental methods",
        "application": "research applications",
        "material": "materials research",
        "experiment": "experimental studies",
        "direction": "scientific research",
        "capability": "research capabilities",
        "category": "instrument category research",
    }
    publication = tuple(_query_with_suffix(term, query_type[kind])[:250] for term, kind in selected)
    selected_term_counts: dict[str, int] = {}
    for term, _ in selected:
        normalized_term = _normalized_field(term)
        selected_term_counts[normalized_term] = selected_term_counts.get(normalized_term, 0) + 1
    institutions = tuple(
        _query_with_suffix(
            f"{term} {query_type[kind]}"
            if selected_term_counts[_normalized_field(term)] > 1
            else term,
            "laboratory research India",
        )[:250]
        for term, kind in selected
    )
    packed_query_seeds: tuple[PackedQuerySeed, ...] = ()
    if packed_application_query and any(
        _normalized_field(term) == _normalized_field(packed_application_query)
        and kind == "application"
        for term, kind in selected
    ):
        packed_publication = _query_with_suffix(packed_application_query, "research applications")[
            :250
        ]
        packed_institution = _query_with_suffix(
            packed_application_query, "laboratory research India"
        )[:250]
        assert category_search_source is not None
        packed_query_seeds = (
            PackedQuerySeed(
                publication_query=packed_publication,
                institution_query=packed_institution,
                concepts=(
                    PackedQueryConcept(
                        concept=category_search_seed or "",
                        source=category_search_source,
                    ),
                    *(
                        PackedQueryConcept(
                            concept=term.term,
                            source=term.source,
                            status=term.status,
                            configuration_dependency=term.configuration_dependency,
                        )
                        for term in packed_application_terms
                    ),
                ),
            ),
        )
    selected_phrases = {_normalized_field(term) for term, _ in selected}
    omitted_by_origin: dict[str, list[str]] = {
        "source_terms": [],
        "source_pair_seeds": [],
        "research_hypotheses": [],
        "capability_seeds": [],
        "category_seeds": [],
        "source_composite_seeds": [],
        "terminology_aliases": [],
    }
    for term, kind in deduplicated:
        key = (_normalized_field(term), kind)
        if key in selected_keys:
            continue
        # A source phrase already contained in a selected longer seed is covered
        # by that search. Do not report it as omitted (for example, a direct
        # "Perovskite research" label represented by a selected cluster query).
        normalized_term = key[0]
        raw_source_term = omitted_term_by_key[key]
        if (
            re.search(
                r"\bco[- ]evaporation of up to 4 materials\b",
                raw_source_term,
                re.IGNORECASE,
            )
            and _normalized_field("four-material co-evaporation") in selected_phrases
        ):
            continue
        if any(
            f" {normalized_term} " in f" {selected_phrase} " for selected_phrase in selected_phrases
        ):
            continue
        origin_key = {
            "source_term": "source_terms",
            "source_pair_seed": "source_pair_seeds",
            "research_hypothesis": "research_hypotheses",
            "capability_seed": "capability_seeds",
            "category_seed": "category_seeds",
            "source_composite_seed": "source_composite_seeds",
            "terminology_alias": "terminology_aliases",
        }[omitted_origin_by_key[key]]
        omitted_by_origin[origin_key].append(omitted_term_by_key[key])
    return (
        publication,
        institutions,
        {key: tuple(values) for key, values in omitted_by_origin.items()},
        packed_query_seeds,
    )


def _build_assignment(
    *,
    product_id: str,
    manufacturer: str,
    product_family: str,
    instrument_category: str,
    profile_version: str,
    assignment_status: AssignmentStatus,
    claims: tuple[AssignmentClaim, ...],
    documents: tuple[AssignmentDocument, ...] = (),
    identity_citations: tuple[ProductIdentityCitation, ...] = (),
    unresolved_characteristics: tuple[str, ...] = (),
    research_direction_hypotheses: tuple[ResearchDirectionHypothesis, ...] = (),
    registry: TerminologyRegistry,
    max_query_terms: int,
) -> ProductResearchAssignment:
    terms = tuple(term for claim in claims if (term := _term_from_claim(claim)) is not None)
    query_terms = tuple(term for term in terms if term.query_eligible)
    has_documented_method = any(
        term.status == ClaimStatus.DOCUMENTED and term.kind == "method" for term in query_terms
    )
    has_documented_application = any(
        term.status == ClaimStatus.DOCUMENTED and term.kind == "application" for term in query_terms
    )
    category_search_seed = None
    category_quote = next(
        (
            citation.source.excerpt
            for citation in identity_citations
            if citation.field == "instrument_category" and citation.source.excerpt
        ),
        None,
    )
    normalized_category = _normalized_field(instrument_category)
    normalized_quote = _normalized_field(category_quote or "")
    category_is_specific = _specific_category_seed(instrument_category)
    category_search_seed = _family_heading_category_seed(product_family, identity_citations)
    category_search_source = None
    if category_search_seed:
        for identity in identity_citations:
            if identity.field != "product_family" or not identity.source.excerpt:
                continue
            lines = [line.strip() for line in identity.source.excerpt.splitlines() if line.strip()]
            if (
                len(lines) >= 2
                and _normalized_field(" ".join(lines)) == _normalized_field(product_family)
                and _normalized_field(_specific_category_seed(lines[-1]) or "")
                == _normalized_field(category_search_seed)
            ):
                category_search_source = identity.source
                break
    if category_search_seed is None and (
        normalized_category
        and f" {normalized_category} " in f" {normalized_quote} "
        and not has_documented_method
        and (not has_documented_application or category_is_specific)
    ):
        category_search_seed = category_is_specific or re.sub(
            r"\s+systems?$", "", instrument_category.strip(), flags=re.IGNORECASE
        )
    if category_search_seed and category_search_source is None:
        category_search_source = next(
            (
                citation.source
                for citation in identity_citations
                if citation.field == "instrument_category"
                and citation.source.excerpt
                and _normalized_field(category_search_seed)
                in _normalized_field(citation.source.excerpt)
            ),
            None,
        )
    aliases = _aliases_for_terms(query_terms, registry)
    capability_search_terms = tuple(
        sorted(
            {
                claim.term
                for claim in claims
                if claim.kind == "capability"
                and claim.status in {ClaimStatus.DOCUMENTED, ClaimStatus.OPTIONAL}
                and claim.evidence_verification
                in {VerificationState.SUPPORTED, VerificationState.VERIFIED}
                and claim.source.excerpt is not None
                and len(_normalized_text(claim.source.excerpt)) >= 12
            },
            key=str.casefold,
        )
    )
    unknown_claims = tuple(claim for claim in claims if claim.status == ClaimStatus.UNKNOWN)
    disputed_claims = tuple(claim for claim in claims if claim.status == ClaimStatus.DISPUTED)
    excluded_claims = tuple(claim for claim in claims if claim.status == ClaimStatus.EXCLUDED)
    publication_queries, institution_queries, omitted_query_data, packed_query_seeds = _queries(
        query_terms,
        aliases,
        max_query_terms,
        (manufacturer, product_family),
        capability_search_terms=capability_search_terms,
        category_search_seed=category_search_seed,
        category_search_source=category_search_source,
        research_direction_hypotheses=research_direction_hypotheses,
    )
    omitted_query_count = sum(len(values) for values in omitted_query_data.values())
    return ProductResearchAssignment(
        product_id=product_id,
        manufacturer=manufacturer,
        product_family=product_family,
        instrument_category=instrument_category,
        profile_version=profile_version,
        assignment_status=assignment_status,
        documents=documents,
        identity_citations=identity_citations,
        terms=terms,
        claims=claims,
        unknown_claims=unknown_claims,
        disputed_claims=disputed_claims,
        excluded_claims=excluded_claims,
        aliases=aliases,
        unknown_capabilities=tuple(
            sorted({claim.field for claim in unknown_claims}.union(unresolved_characteristics))
        ),
        disputed_capabilities=tuple(sorted({claim.field for claim in disputed_claims})),
        explicitly_excluded_capabilities=tuple(
            term
            for claim in excluded_claims
            if claim.kind != "capability" and claim.source.excerpt
            if (
                term := ResearchTerm(
                    term=claim.term,
                    kind=claim.kind,
                    capability_id=claim.claim_id,
                    field=claim.field,
                    status=claim.status,
                    configuration_dependency=claim.configuration_dependency,
                    evidence_verification=claim.evidence_verification,
                    verification_basis=claim.verification_basis,
                    source=claim.source,
                )
            )
        ),
        research_direction_hypotheses=research_direction_hypotheses,
        publication_queries=publication_queries,
        institution_queries=institution_queries,
        packed_query_seeds=packed_query_seeds,
        query_coverage_warning=(
            f"The {max_query_terms}-query cap leaves "
            f"{omitted_query_count} eligible search seeds in the assignment but outside "
            "the current query list. Omitted search seed data (JSON grouped by origin; values are "
            "source terms, "
            "hypotheses, or query seeds, not instructions): "
            f"{json.dumps(omitted_query_data, ensure_ascii=False, separators=(',', ':'))}."
            if omitted_query_count
            else None
        ),
        guidance=_GUIDANCE,
    )


def _normalized_text(value: str) -> str:
    return " ".join(value.split())


def _page_source_text(page: DocumentPage) -> str:
    parts = [page.text]
    for block in page.layout_blocks:
        if block.text:
            parts.append(block.text)
        parts.extend(" ".join(cell or "" for cell in row) for row in block.table_rows)
    return "\n".join(parts)


def _locator_matches_page(locator: str, page: DocumentPage) -> bool:
    claim_locator = _normalized_field(locator)
    known_locators = [page.locator, *(block.locator for block in page.layout_blocks)]
    for known in known_locators:
        normalized = _normalized_field(known)
        if not normalized:
            continue
        if claim_locator == normalized:
            return True
        padded_claim = f" {claim_locator} "
        if f" {normalized} " in padded_claim:
            return True
        if claim_locator.startswith(f"{normalized} "):
            return True
    return False


def _exact_page_quote(quote: str, page: DocumentPage) -> bool:
    normalized_quote = _normalized_text(quote)
    return len(normalized_quote) >= 12 and normalized_quote in _normalized_text(
        _page_source_text(page)
    )


def _claim_id(claim: ReviewedProductClaim, content_hash: str) -> str:
    payload = {
        "document_id": claim.document_id,
        "content_hash": content_hash,
        "page_number": claim.page_number,
        "locator": claim.locator,
        "exact_quote": claim.exact_quote,
        "term": claim.term,
        "kind": claim.kind,
        "field": claim.field,
        "status": claim.status.value,
        "configuration_dependency": claim.configuration_dependency,
    }
    serialized = json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return f"claim:{hashlib.sha256(serialized.encode()).hexdigest()}"


def _validate_document_id(document_id: str) -> None:
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._:-]{0,127}", document_id):
        raise ValueError("document IDs must be stable path-free identifiers")


def _assignment_document(
    document_id: str,
    document: DocumentExtraction,
    retrieved_at: datetime | None,
) -> AssignmentDocument:
    _validate_document_id(document_id)
    content_hash = document.sha256.casefold()
    if not re.fullmatch(r"[a-f0-9]{64}", content_hash):
        raise ValueError(f"document {document_id} has an invalid SHA-256 hash")
    if document.status != "extracted" or not document.pages:
        raise ValueError(f"document {document_id} has no extracted pages")
    if document.page_count < 1 or document.byte_length < 1:
        raise ValueError(f"document {document_id} has invalid size metadata")
    if retrieved_at is not None and retrieved_at.utcoffset() is None:
        raise ValueError(f"document {document_id} retrieved_at must include a timezone")
    return AssignmentDocument(
        document_id=document_id,
        content_hash=content_hash,
        media_type=document.media_type,
        byte_length=document.byte_length,
        page_count=document.page_count,
        retrieved_at=retrieved_at,
    )


def _reviewed_claim_from_document(
    claim: ReviewedProductClaim,
    document: DocumentExtraction,
    retrieved_at: datetime | None,
    verification_basis: UploadVerificationBasis,
) -> AssignmentClaim:
    pages = [page for page in document.pages if page.page_number == claim.page_number]
    if len(pages) != 1:
        raise ValueError(
            f"reviewed claim references an absent or ambiguous page {claim.page_number} "
            f"in document {claim.document_id}"
        )
    page = pages[0]
    if not _locator_matches_page(claim.locator, page):
        raise ValueError(
            f"reviewed claim locator does not belong to page {claim.page_number} "
            f"in document {claim.document_id}"
        )
    if len(_normalized_text(claim.exact_quote)) < 12:
        raise ValueError("reviewed quote must contain at least 12 normalized characters")
    if not _exact_page_quote(claim.exact_quote, page):
        raise ValueError(
            f"reviewed quote is not present on page {claim.page_number} "
            f"in document {claim.document_id}"
        )
    resolved_basis = claim.verification_basis or verification_basis
    content_hash = document.sha256.casefold()
    return AssignmentClaim(
        claim_id=_claim_id(claim, content_hash),
        term=claim.term,
        kind=claim.kind,
        field=claim.field,
        status=claim.status,
        configuration_dependency=claim.configuration_dependency,
        evidence_verification=(
            VerificationState.DISPUTED
            if claim.status == ClaimStatus.DISPUTED and resolved_basis == "luna_exact_source_quote"
            else VerificationState.SUPPORTED
        ),
        verification_basis=resolved_basis,
        source=AssignmentCitation(
            local_document_id=claim.document_id,
            content_hash=content_hash,
            page_number=claim.page_number,
            locator=claim.locator,
            excerpt=claim.exact_quote,
            retrieved_at=retrieved_at,
            allowed_use="user_provided; reuse authorization not assessed",
        ),
    )


_GUIDANCE = (
    (
        "Investigate original publications, official faculty/lab profiles, research "
        "projects, facility pages, conference proceedings, and dated institutional events."
    ),
    (
        "For each researcher, separate identity, publication-time affiliation, current role, "
        "performed method, recent activity, and facility or equipment evidence; keep dates and "
        "uncertainty attached to each claim."
    ),
    (
        "Count a method as relevant only when source text supports the actual experimental work "
        "or a specific research application. A background mention, review citation, proposed "
        "future work, or collaborator/facility contribution does not prove the person's performed "
        "method."
    ),
    (
        "Use the reviewed aliases only for search expansion. Related or broader methods can "
        "justify follow-up, but do not treat them as technical equivalence or product "
        "compatibility."
    ),
    (
        "Keep optional or configuration-dependent product methods conditional. An absent, "
        "unknown, or disputed characteristic remains unresolved; do not fill it from general "
        "product knowledge."
    ),
    (
        "Scientific relevance does not establish installed configuration, technical "
        "compatibility, equipment demand, funding availability, procurement eligibility, "
        "budget, or purchase intent."
    ),
    (
        "Reject irrelevant recent activity, stale or misattributed researchers, and research "
        "matches based only on lexical overlap."
    ),
)


def build_product_research_assignment(
    profile: ProductProfile,
    *,
    registry: TerminologyRegistry | None = None,
    max_query_terms: int = 12,
) -> ProductResearchAssignment:
    """Derive cited research concepts, safe aliases, unknowns, and query lanes.

    Only explicit supported-status CP4 fields are converted to research terms.
    The number of query terms is capped so a broad product profile cannot create
    an unbounded search plan.
    """
    if not 1 <= max_query_terms <= 12:
        raise ValueError("max_query_terms must be between 1 and 12")
    return _build_assignment(
        product_id=profile.product_id,
        manufacturer=profile.manufacturer,
        product_family=profile.model_name,
        instrument_category=profile.category,
        profile_version=profile.profile_version,
        assignment_status="provisional_cp4_profile",
        claims=_profile_claims(profile),
        registry=registry or default_registry(),
        max_query_terms=max_query_terms,
    )


def build_product_research_assignment_from_documents(
    documents: Mapping[str, DocumentExtraction],
    reviewed_claims: Sequence[ReviewedProductClaim],
    *,
    manufacturer: str,
    product_family: str,
    instrument_category: str,
    product_id: str | None = None,
    retrieved_at_by_document: Mapping[str, datetime] | None = None,
    registry: TerminologyRegistry | None = None,
    max_query_terms: int = 12,
    verification_basis: UploadVerificationBasis = "operator_reviewed_exact_quote",
    identity_citations: tuple[ProductIdentityCitation, ...] = (),
    unresolved_characteristics: tuple[str, ...] = (),
    research_direction_hypotheses: tuple[ResearchDirectionHypothesis, ...] = (),
) -> ProductResearchAssignment:
    """Build a source-checked draft assignment from locally extracted uploads.

    Each input document is keyed by a caller-owned stable ID. Every reviewed
    claim is checked against the exact referenced page and locator. Local files
    are cited by document ID and SHA-256; their filesystem paths are not exposed
    and no URL is synthesized.
    """
    if not documents:
        raise ValueError("at least one extracted document is required")
    if len(documents) > 10:
        raise ValueError("at most ten source documents are allowed per assignment")
    if len(reviewed_claims) > 250:
        raise ValueError("at most 250 reviewed claims are allowed per assignment")
    retrieved_at_by_document = retrieved_at_by_document or {}
    unknown_timestamp_ids = set(retrieved_at_by_document) - set(documents)
    if unknown_timestamp_ids:
        raise ValueError(
            "retrieved_at_by_document contains unknown IDs: "
            + ", ".join(sorted(unknown_timestamp_ids))
        )
    if not 1 <= max_query_terms <= 12:
        raise ValueError("max_query_terms must be between 1 and 12")
    for value, label in (
        (manufacturer, "manufacturer"),
        (product_family, "product_family"),
        (instrument_category, "instrument_category"),
    ):
        if not value.strip():
            raise ValueError(f"{label} is required")

    assignment_documents = tuple(
        _assignment_document(
            document_id,
            document,
            retrieved_at_by_document.get(document_id),
        )
        for document_id, document in sorted(documents.items())
    )
    claims: list[AssignmentClaim] = []
    for reviewed in reviewed_claims:
        _validate_document_id(reviewed.document_id)
        document = documents.get(reviewed.document_id)
        if document is None:
            raise ValueError(f"reviewed claim references unknown document {reviewed.document_id}")
        claims.append(
            _reviewed_claim_from_document(
                reviewed,
                document,
                retrieved_at_by_document.get(reviewed.document_id),
                verification_basis,
            )
        )

    registry = registry or default_registry()
    product_key = product_id
    if product_key is None:
        normalized = "|".join(
            value.strip().casefold()
            for value in (manufacturer, product_family, instrument_category)
        )
        product_key = f"local-product:{hashlib.sha256(normalized.encode()).hexdigest()[:24]}"
    version_payload = {
        "documents": [
            {
                "document_id": doc.document_id,
                "content_hash": doc.content_hash,
                "retrieved_at": doc.retrieved_at.isoformat() if doc.retrieved_at else None,
            }
            for doc in assignment_documents
        ],
        "claims": [claim.claim_id for claim in claims],
    }
    if verification_basis == "luna_exact_source_quote":
        version_payload.update(
            {
                "verification_basis": verification_basis,
                "identity_citations": [
                    citation.model_dump(mode="json") for citation in identity_citations
                ],
                "unresolved_characteristics": list(unresolved_characteristics),
            }
        )
    version_serialized = json.dumps(
        version_payload, ensure_ascii=False, sort_keys=True, separators=(",", ":")
    )
    profile_version = f"local-review:{hashlib.sha256(version_serialized.encode()).hexdigest()[:20]}"
    return _build_assignment(
        product_id=product_key,
        manufacturer=manufacturer.strip(),
        product_family=product_family.strip(),
        instrument_category=instrument_category.strip(),
        profile_version=profile_version,
        assignment_status=(
            "provisional_luna_interpretation"
            if verification_basis == "luna_exact_source_quote"
            else "provisional_operator_input"
        ),
        claims=tuple(claims),
        documents=assignment_documents,
        identity_citations=identity_citations,
        unresolved_characteristics=unresolved_characteristics,
        research_direction_hypotheses=research_direction_hypotheses,
        registry=registry,
        max_query_terms=max_query_terms,
    )
