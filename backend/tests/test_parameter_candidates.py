"""Offline positive and negative parameter-candidate gates."""

from __future__ import annotations

import unittest
from datetime import date
from json import loads

from app.foundation_activation.llm import StructuredCall
from app.foundation_activation.parameter_candidates import (
    generate_parameter_candidates,
    submit_parameter_candidates,
)
from app.foundation_activation.product import MappingDecision, ParameterMappingOutput
from app.product_intelligence.models import ParameterObservation, SourceEvidence


def _observation(
    parameter_id: str,
    *,
    quantity_kind: str,
    subject: str,
    value: float,
    unit: str,
    excerpt: str,
    technique: str,
    scope: str | None = None,
    dependency: str | None = None,
) -> ParameterObservation:
    return ParameterObservation(
        parameter_id=parameter_id,
        quantity_kind=quantity_kind,
        subject=subject,
        original_term=parameter_id,
        original_value=value,
        original_unit=unit,
        technique_context=technique,
        product_model_scope=scope,
        configuration_dependency=dependency,
        evidence=SourceEvidence(
            source_url="https://example.test/source",
            source_type="saved_test_source",
            retrieval_route="offline_fixture",
            retrieval_date=date(2026, 11, 28),
            retrieval_date_precision="day",
            locator="fixture paragraph",
            excerpt=excerpt,
            content_hash="fixture-hash",
            allowed_use="test_fixture",
        ),
    )


class TestParameterCandidates(unittest.TestCase):
    def test_sputter_preparation_temperature_is_candidate_but_cvd_growth_is_excluded(self) -> None:
        ni_preparation = _observation(
            "substrate_temperature",
            quantity_kind="temperature",
            subject="substrate",
            value=500,
            unit="°C",
            excerpt="Ni film sputter preparation at 500 °C",
            technique="AJA ATC sputtering",
        )
        cvd_growth = _observation(
            "substrate_temperature",
            quantity_kind="temperature",
            subject="substrate",
            value=950,
            unit="°C",
            excerpt="hBN CVD growth at 950 °C on separate Aixtron equipment",
            technique="CVD growth on Aixtron equipment",
        )
        heater = _observation(
            "substrate_temperature",
            quantity_kind="temperature",
            subject="substrate",
            value=1000,
            unit="°C",
            excerpt="Substrate heater maximum temperature up to 1000 °C",
            technique="sputtering system heater capability",
            scope="ATC Flagship Series",
            dependency="heater series and system configuration",
        )

        result = generate_parameter_candidates((ni_preparation, cvd_growth), (heater,))
        self.assertEqual(len(result.candidates), 1)
        self.assertEqual(result.candidates[0].research_parameter_id, "substrate_temperature")
        self.assertTrue(result.candidates[0].configuration_dependent)
        self.assertEqual(len(result.excluded_pairs), 1)
        self.assertIn("technique_context_conflict", result.excluded_pairs[0].reasons)

    def test_wafer_holder_and_target_source_are_never_forced(self) -> None:
        wafer = _observation(
            "specimen_diameter",
            quantity_kind="length",
            subject="wafer",
            value=4,
            unit="in",
            excerpt="Maximum wafer diameter 4 inch",
            technique="sputtering",
        )
        holder = _observation(
            "specimen_diameter",
            quantity_kind="length",
            subject="holder",
            value=4,
            unit="in",
            excerpt="Available holder diameter 4 inch",
            technique="sputtering",
        )
        target = _observation(
            "target_diameter",
            quantity_kind="length",
            subject="target",
            value=3,
            unit="in",
            excerpt="3 inch sputter target",
            technique="sputtering",
        )
        source = _observation(
            "target_diameter",
            quantity_kind="length",
            subject="magnetron source",
            value=3,
            unit="in",
            excerpt="Source fits 3 inch target",
            technique="sputtering",
        )
        result = generate_parameter_candidates((wafer, target), (holder, source))
        self.assertEqual(result.candidates, ())
        self.assertEqual(len(result.excluded_pairs), 4)
        self.assertTrue(
            all("physical_subject_mismatch" in pair.reasons for pair in result.excluded_pairs)
        )

    def test_saved_manual_pair_marking_is_retained_as_manual(self) -> None:
        research = _observation(
            "specimen_diameter",
            quantity_kind="length",
            subject="wafer",
            value=4,
            unit="in",
            excerpt="Maximum substrate wafer 4 inch",
            technique="sputtering",
        )
        product = _observation(
            "specimen_diameter",
            quantity_kind="length",
            subject="specimen",
            value=12,
            unit="in",
            excerpt="Accommodates 1 to 12 inch substrates",
            technique="sputtering",
        )
        result = generate_parameter_candidates(
            (research,),
            (product,),
            manually_reviewed_pairs=frozenset({("specimen_diameter", "specimen_diameter")}),
        )
        self.assertEqual(len(result.candidates), 1)
        self.assertTrue(result.candidates[0].manual_review_exists)

    def test_same_semantic_ids_keep_distinct_source_observation_pairs(self) -> None:
        research_a = _observation(
            "substrate_temperature",
            quantity_kind="temperature",
            subject="substrate",
            value=500,
            unit="°C",
            excerpt="sputtering at 500 °C",
            technique="sputtering",
        )
        research_b = research_a.model_copy(
            update={
                "evidence": research_a.evidence.model_copy(
                    update={"content_hash": "other-paper", "locator": "§3"}
                )
            }
        )
        product_a = _observation(
            "substrate_temperature",
            quantity_kind="temperature",
            subject="substrate",
            value=1000,
            unit="°C",
            excerpt="sputtering heater max 1000 °C",
            technique="sputtering",
        )
        result = generate_parameter_candidates(
            (research_a, research_b, research_a), (product_a, product_a)
        )
        self.assertEqual(len(result.candidates), 2)
        self.assertEqual(len({row.research_observation_ref for row in result.candidates}), 2)
        self.assertEqual(len({row.product_observation_ref for row in result.candidates}), 1)

        class OfflineAlignmentAdapter:
            def __init__(self) -> None:
                self.research_locators: list[str] = []

            def complete(self, *, user: str, **_kwargs: object) -> StructuredCall:
                payload = loads(user)
                self.research_locators.append(payload["research_parameter"]["source_locator"])
                return StructuredCall(
                    value=ParameterMappingOutput(
                        decision=MappingDecision.PROPOSE,
                        research_parameter_id="substrate_temperature",
                        product_parameter_id="substrate_temperature",
                        confidence=0.95,
                        rationale="Offline test fixture only.",
                    ),
                    reservation=None,  # type: ignore[arg-type]
                    provider_calls=0,
                )

        adapter = OfflineAlignmentAdapter()
        submitted = submit_parameter_candidates(
            result,
            (research_a, research_b, research_a),
            (product_a, product_a),
            adapter=adapter,  # type: ignore[arg-type]
        )
        self.assertEqual(adapter.research_locators, ["fixture paragraph", "§3"])
        self.assertEqual(len(submitted.submitted), 2)
        self.assertEqual(submitted.llm_calls, 0)


if __name__ == "__main__":
    unittest.main()
