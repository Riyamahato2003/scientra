"""Regression checks for full-document, layout-aware product extraction."""

from __future__ import annotations

import unittest

from app.fixture_paths import historical_fixture_root
from app.foundation_activation.documents import extract_document
from app.foundation_activation.product import (
    CandidateClaimState,
    ProductCapabilityCandidate,
    ProductEvidenceRef,
    _merge_duplicate_candidates,
    _normalize_excerpt,
    _quote_is_in_block,
    plan_product_extraction,
)
from run_product_extraction_evaluation import evaluate

BROCHURE = (
    historical_fixture_root()
    / "experiments/foundation_activation/sources/activation-20261128T131529Z-7c2f0cef"
    / "brochure-bounded-retry.pdf"
)


class TestFoundationProductBlocks(unittest.TestCase):
    def test_saved_brochure_has_deterministic_positioned_blocks_and_bounded_plan(self) -> None:
        if not BROCHURE.is_file():
            self.skipTest("Retained original AJA brochure unavailable")
        first = extract_document(BROCHURE)
        second = extract_document(BROCHURE)
        first_blocks = [block for page in first.pages for block in page.layout_blocks]
        second_blocks = [block for page in second.pages for block in page.layout_blocks]

        self.assertEqual(first.sha256, second.sha256)
        self.assertEqual(
            [block.block_id for block in first_blocks], [block.block_id for block in second_blocks]
        )
        self.assertGreater(len(first_blocks), 50)
        self.assertEqual(first.page_count, 4)
        self.assertTrue(any(block.block_type == "visual_region" for block in first_blocks))
        self.assertTrue(any(block.ambiguous_layout for block in first_blocks))

        plan = plan_product_extraction(first, manufacturer="AJA", model_name="ATC 2200")
        self.assertEqual(plan["provider_calls"], 0)
        self.assertLessEqual(plan["selected_window_count"], 48)
        self.assertLessEqual(max(plan["request_bytes"]), 4_800)
        self.assertEqual(plan["oversize_window_ids"], [])
        self.assertEqual(plan["text_block_coverage"], 1.0)
        self.assertGreater(len(plan["omitted_text_block_ids"]), 0)
        self.assertGreater(len(plan["image_only_block_ids"]), 0)

    def test_scientific_signs_survive_quote_normalization(self) -> None:
        quote = "Heating (≤10000 °C); tolerance ±1.17%; 10−4 Pa"
        normalized = _normalize_excerpt(quote)
        self.assertEqual(normalized, quote.casefold())
        for symbol in ("≤", "±", "−"):
            self.assertIn(symbol, normalized)

    def test_quote_validation_handles_hyphenated_layout_line_wraps(self) -> None:
        self.assertTrue(
            _quote_is_in_block(
                "in-situ orientation adjustment between layers",
                "in-\nsitu orientation\u00a0adjustment between layers",
            )
        )
        self.assertTrue(
            _quote_is_in_block(
                "configuration requirements",
                "configura-\ntion requirements",
            )
        )

    def test_candidate_quality_flags_remain_independent_after_deduplication(self) -> None:
        first = ProductCapabilityCandidate(
            model_name="ATC 1800",
            attribute="heater temperature",
            value="800 C",
            state=CandidateClaimState.DOCUMENTED_CANDIDATE,
            page_number=4,
            page_locator="PDF page 4",
            source_excerpt="800 C rotating substrate heater",
            configuration_dependency=None,
            model_scope_valid=True,
            locator_valid=False,
            excerpt_valid=True,
            source_block_id="p4-b1",
            evidence_refs=(
                ProductEvidenceRef(
                    source_block_id="p4-b1",
                    page_number=4,
                    page_locator="PDF page 4",
                    source_excerpt="800 C rotating substrate heater",
                    exact_quote_valid=True,
                    layout_ambiguous=False,
                ),
            ),
        )
        second = first.model_copy(
            update={
                "source_block_id": "p4-b2",
                "locator_valid": True,
                "excerpt_valid": False,
                "evidence_refs": (
                    ProductEvidenceRef(
                        source_block_id="p4-b2",
                        page_number=4,
                        page_locator="PDF page 4; block p4-b2",
                        source_excerpt="heater up to 800 C",
                        exact_quote_valid=False,
                        layout_ambiguous=False,
                    ),
                ),
            }
        )

        [merged] = _merge_duplicate_candidates((first, second))
        self.assertTrue(merged.model_scope_valid)
        self.assertTrue(merged.locator_valid)
        self.assertTrue(merged.excerpt_valid)
        self.assertEqual(len(merged.evidence_refs), 2)

    def test_saved_evaluation_keeps_baseline_and_reports_no_calls(self) -> None:
        run = historical_fixture_root() / (
            "experiments/foundation_activation/runs/activation-20261128T131529Z-7c2f0cef"
        )
        if not BROCHURE.is_file() or not run.is_dir():
            self.skipTest("Retained AJA evaluation bundle unavailable")
        result = evaluate()
        self.assertTrue(result["source"]["hash_match"])
        self.assertEqual(
            result["frozen_product_reference"]["historical_fully_covered_groups"], "1/16 (P05)"
        )
        self.assertEqual(
            result["frozen_product_reference"]["historical_citation_valid_candidates"], "12/17"
        )
        self.assertEqual(result["parameter_candidates"]["eligible_candidates"], 2)
        self.assertEqual(result["parameter_candidates"]["autonomous_submission_candidates"], 0)
        self.assertEqual(result["provider_calls"], 0)


if __name__ == "__main__":
    unittest.main()
