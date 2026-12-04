"""Apply the generic holder-versus-system capability scope guard to retained extraction."""

from __future__ import annotations

import json
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[3]
BACKEND = REPO / "backend"
sys.path.insert(0, str(BACKEND))

from app.research_harness.product_profile import (
    ProductCapabilityProfile,
)
from app.scientra_v2.tools import _assemble_product_profile, _normalize_profile_category

RUN = Path(__file__).resolve().parent / "run_20261204T095611Z"
RAW = RUN / "prevac_product_profile_retry.json"
OUT = RUN / "prevac_product_profile_reviewed.json"


def main() -> None:
    raw = ProductCapabilityProfile.model_validate_json(RAW.read_text(encoding="utf-8"))
    evidence = [item.model_copy(deep=True) for item in raw.source_evidence]
    reclassified = []
    for item in evidence:
        category = _normalize_profile_category(item)
        if category != item.category:
            reclassified.append(
                {**item.model_dump(mode="json"), "reviewed_category": category}
            )
            item.category = category
    reviewed = _assemble_product_profile(
        product_key=raw.product_key,
        manufacturer=raw.manufacturer,
        product_family=raw.product_family,
        models=raw.models,
        brochure_path=raw.brochure_path,
        brochure_sha256=raw.brochure_sha256,
        evidence=evidence,
        extraction_usage=raw.extraction_usage,
    )
    OUT.write_text(reviewed.model_dump_json(indent=2) + "\n", encoding="utf-8")
    review = {
        "source_profile": RAW.name,
        "reviewed_profile": OUT.name,
        "method": "generic holder-use and configuration/control statements are scoped to compatibility or system capability respectively",
        "reclassified_evidence": reclassified,
        "usable_for_research": reviewed.is_usable_for_research(),
    }
    (RUN / "profile_scope_review.json").write_text(
        json.dumps(review, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )


if __name__ == "__main__":
    main()
