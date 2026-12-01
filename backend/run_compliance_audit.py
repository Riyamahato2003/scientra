"""Offline audit of two separately prepared, source-reviewed JSON assertion lists.

This CLI is not an extraction, authentication, or source-verification service.
Use only trusted, independently reviewed local inputs. Results are clarification
candidates, never manufacturer commitments.
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path

from app.commercial.compliance import (
    AlignmentReview,
    Assertion,
    EvidenceSource,
    compare,
    contradictions,
)


def main() -> int:
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--requirements", type=Path, required=True)
    p.add_argument("--declarations", type=Path, required=True)
    p.add_argument("--evidence-sources", type=Path, required=True)
    p.add_argument("--alignment-reviews", type=Path, required=True)
    p.add_argument("--output", type=Path, required=True)
    p.add_argument("--reviewed-inputs", action="store_true")
    a = p.parse_args()
    if not a.reviewed_inputs:
        p.error("trusted reviewed inputs must be explicitly confirmed")

    def read(path):
        if path.stat().st_size > 4_000_000:
            raise ValueError("input too large")
        return json.loads(path.read_text())

    reqs = tuple(Assertion.model_validate(x) for x in read(a.requirements))
    decs = tuple(Assertion.model_validate(x) for x in read(a.declarations))
    if len(reqs) > 200 or len(decs) > 200:
        raise ValueError("audit row ceiling exceeded")
    if any(x.document_role != "customer_requirement" for x in reqs) or any(
        x.document_role != "manufacturer_declaration" for x in decs
    ):
        raise ValueError("document role mismatch")
    source_rows = tuple(EvidenceSource.model_validate(x) for x in read(a.evidence_sources))
    sources = {x.evidence_id: x for x in source_rows}
    if len(sources) != len(source_rows):
        raise ValueError("duplicate evidence IDs")
    review_rows = tuple(AlignmentReview.model_validate(x) for x in read(a.alignment_reviews))
    reviews = {x.review_id: x for x in review_rows}
    if len(reviews) != len(review_rows):
        raise ValueError("duplicate alignment review IDs")
    ids = frozenset(sources)
    rows = []
    for r in reqs:
        matched = [
            d for d in decs if d.parameter.strip().casefold() == r.parameter.strip().casefold()
        ]
        if not matched:
            rows.append(
                {
                    "requirement_id": r.assertion_id,
                    "status": "unclear",
                    "critical": r.critical,
                    "reason": "No aligned manufacturer declaration supplied.",
                }
            )
        for d in matched:
            rows.append(
                compare(r, d, evidence=ids, evidence_sources=sources, alignment_reviews=reviews)
            )
    output = {
        "mode": "reviewed_structured_input_audit",
        "comparisons": rows,
        "contradictions": contradictions(
            decs, evidence=ids, evidence_sources=sources, alignment_reviews=reviews
        ),
        "limitation": (
            "No automatic manufacturer commitment. "
            "Confirm scope and evidence with the manufacturer."
        ),
    }
    with a.output.open("x", encoding="utf-8") as f:
        json.dump(output, f, indent=2)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
