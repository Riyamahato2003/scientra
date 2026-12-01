"""Clearly synthetic comparator examples; never manufacturer or customer records."""

from datetime import UTC, date, datetime
from hashlib import sha256

from app.commercial.compliance import (
    AlignmentReview,
    Assertion,
    EvidenceSource,
    compare,
    contradictions,
)


def _context(*assertions: Assertion):
    sources = {}
    reviews = {}
    for assertion in assertions:
        text_hash = sha256(assertion.excerpt.encode("utf-8")).hexdigest()
        source = EvidenceSource(
            evidence_id=assertion.evidence_id,
            document_role=assertion.document_role,
            source_hash=sha256(f"synthetic-source:{assertion.evidence_id}".encode()).hexdigest(),
            text=assertion.excerpt,
            text_sha256=text_hash,
            extraction_id=assertion.extraction_id,
            locator=assertion.locator,
            source_date=date(2026, 1, 1),
            retrieved_at=datetime(2026, 1, 2, tzinfo=UTC),
        )
        sources[source.evidence_id] = source
        reviews[assertion.alignment_review_id] = AlignmentReview(
            review_id=assertion.alignment_review_id,
            assertion_ids=(assertion.assertion_id,),
            verdict="aligned",
            reviewer_id="synthetic-reviewer",
            reviewed_at=datetime(2026, 1, 3, tzinfo=UTC),
        )
    return frozenset(sources), sources, reviews


def synthetic_audit() -> dict:
    common = {
        "parameter": "wafer diameter",
        "subject": "wafer",
        "quantity_kind": "length",
        "scope": "synthetic model A",
        "conditions": "declared test setup",
        "unit": "mm",
        "operator": "=",
        "critical": True,
        "locator": "synthetic example",
    }
    requirement = Assertion(
        **common,
        assertion_id="fixture:req",
        document_role="customer_requirement",
        value=130,
        evidence_id="fixture:customer",
        excerpt="Required wafer diameter: 130 mm.",
        extraction_id="synthetic-extraction-customer",
        alignment_review_id="review:req",
        assertion_semantics="requirement",
    )
    small = Assertion(
        **common,
        assertion_id="fixture:decl100",
        document_role="manufacturer_declaration",
        value=100,
        evidence_id="fixture:decl100",
        excerpt="Declared wafer diameter: 100 mm.",
        extraction_id="synthetic-extraction-decl100",
        alignment_review_id="review:decl100",
        assertion_semantics="guarantee",
    )
    exact = Assertion(
        **{**common, "unit": "cm"},
        assertion_id="fixture:decl13cm",
        document_role="manufacturer_declaration",
        value=13,
        evidence_id="fixture:decl13cm",
        excerpt="Declared wafer diameter: 13 cm.",
        extraction_id="synthetic-extraction-decl13cm",
        alignment_review_id="review:decl13cm",
        assertion_semantics="guarantee",
    )
    evidence, sources, reviews = _context(requirement, small, exact)
    rows = [
        compare(
            requirement, a, evidence=evidence, evidence_sources=sources, alignment_reviews=reviews
        )
        for a in (small, exact)
    ]
    return {
        "mode": "synthetic_test_fixture",
        "notice": "Synthetic numerical test only; not a real manufacturer declaration.",
        "comparisons": [
            {**r, "requirement": requirement.excerpt, "declaration": a.excerpt}
            for r, a in zip(rows, (small, exact), strict=True)
        ],
        "contradictions": contradictions(
            (small, exact), evidence=evidence, evidence_sources=sources, alignment_reviews=reviews
        ),
    }
