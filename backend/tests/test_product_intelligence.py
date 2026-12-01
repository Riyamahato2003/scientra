"""Offline regressions; test profile dictionaries are synthetic CP4-shape fixtures."""

from __future__ import annotations

import tempfile
import unittest
from datetime import date
from pathlib import Path
from uuid import uuid4

from pydantic import ValidationError

from app.fixture_paths import historical_fixture_root
from app.product_intelligence.methods import (
    assess_method_relevance,
    classify_method,
    method_observation_from_cp4,
)
from app.product_intelligence.models import (
    AlignmentProposal,
    AlignmentStatus,
    ClaimStatus,
    MethodObservation,
    MethodRole,
    ParameterObservation,
    SourceEvidence,
    VerificationState,
)
from app.product_intelligence.parameters import align_parameters, normalize_value
from app.product_intelligence.profiles import (
    load_cp4_profiles,
    profile_capability,
    profile_from_cp4_record,
)
from app.product_intelligence.terminology import default_registry


def source(
    locator: str = "§2 methods", excerpt: str = "The paper reports the method."
) -> SourceEvidence:
    return SourceEvidence(
        evidence_id=uuid4(),
        source_url="https://example.org/source",
        canonical_url="https://example.org/source",
        source_type="primary_article",
        retrieval_route="frozen_regression_fixture",
        retrieval_date=date(2026, 11, 28),
        retrieval_date_precision="day",
        source_date=date(2026, 1, 1),
        source_date_precision="year",
        locator=locator,
        excerpt=excerpt,
        allowed_use="test_fixture",
        verification=VerificationState.SUPPORTED,
    )


def method(
    publication_id: str,
    term: str,
    role: MethodRole = MethodRole.PERFORMED,
    locator: str = "§2 methods",
    *,
    attribution: str = "study-level",
) -> MethodObservation:
    return MethodObservation(
        publication_id=publication_id,
        original_term=term,
        role=role,
        method_context="thin film deposition or characterization",
        attribution=attribution,
        observed_date=date(2026, 11, 28),
        observed_date_precision="day",
        verification=VerificationState.SUPPORTED,
        evidence=source(locator, term),
    )


def parameter(
    parameter_id: str,
    *,
    quantity_kind: str = "length",
    subject: str = "specimen",
    value: float | None = None,
    unit: str | None = "mm",
    operator: str = "=",
    conditions: str | None = "same source condition",
    model_scope: str | None = "HEX",
    configuration_dependency: str | None = None,
    status: VerificationState = VerificationState.SUPPORTED,
) -> ParameterObservation:
    return ParameterObservation(
        parameter_id=parameter_id,
        quantity_kind=quantity_kind,
        subject=subject,
        original_term=parameter_id,
        original_value=value,
        original_unit=unit,
        operator=operator,
        conditions=conditions,
        product_model_scope=model_scope,
        configuration_dependency=configuration_dependency,
        verification=status,
        evidence=source(
            "§2 experimental procedure", f"{value} {unit}" if value is not None else "Unknown"
        ),
    )


def proposal(research: ParameterObservation, product: ParameterObservation) -> AlignmentProposal:
    return AlignmentProposal(
        observed_parameter_id=research.parameter_id,
        product_parameter_id=product.parameter_id,
        confidence=0.95,
        rationale="Reviewed canonical parameter identity and subject match.",
    )


def synthetic_profile_record(product_id: str, model: str, claims: dict) -> dict:
    return {
        "product_id": product_id,
        "manufacturer": "Synthetic fixture manufacturer",
        "model": model,
        "category": "synthetic_fixture",
        "source": {
            "url": "https://example.org/catalogue.pdf",
            "retrieved_on": "2026-11-28",
            "document_date": None,
            "title": "Synthetic source fixture",
        },
        "claims": claims,
        "document_revision": "synthetic-fixture-v1",
    }


class TestProductIntelligence(unittest.TestCase):
    def test_frozen_hex_power_modes_remain_fission_optional_with_source_locator(self) -> None:
        """The three historical rows must not publish FISSION modes as universal HEX features."""
        root = historical_fixture_root() / "experiments/integration_inputs/cp4"
        if not root.is_dir():
            self.skipTest("Retained CP4 corpus unavailable")
        profiles = load_cp4_profiles(root / "results/product_intelligence_profiles.jsonl")
        hex_profiles = [
            profile
            for profile in profiles
            if profile.manufacturer == "Korvus Technology"
            and profile.model_name in {"HEX", "HEX-L", "HEX-XL"}
        ]

        assert [profile.model_name for profile in hex_profiles] == ["HEX", "HEX-L", "HEX-XL"]
        for profile in hex_profiles:
            power = profile_capability(profile, "magnetron_power_modes")[0]
            assert power.value == "DC; RF; pulsed DC; HiPIMS"
            assert power.status == ClaimStatus.OPTIONAL
            assert power.configuration_dependency == (
                "Requires selection/installation of the FISSION magnetron source."
            )
            assert power.source.locator == ("Physical p. 9, FISSION magnetron sputtering source.")
            assert power.source.excerpt == "DC, RF, pulsed DC or HIPIMS power supplies"
            dependency = next(
                dependency
                for dependency in profile.dependencies
                if dependency.capability_id == power.capability_id
            )
            module = next(
                module
                for module in profile.modules
                if module.module_id == dependency.requires_module_id
            )
            assert module.name == "FISSION"
            assert module.status == ClaimStatus.OPTIONAL
            assert dependency.condition == power.configuration_dependency
            assert dependency.source.locator == power.source.locator

    def test_cp4_shaped_profiles_keep_model_scope_fission_and_source_provenance(self) -> None:
        """Synthetic CP4-shaped fixture protects the eight-model import contract."""
        records = [
            synthetic_profile_record(
                f"prod-korvus-hex{model[3:].casefold().replace(' ', '-')}",
                model,
                {
                    "documented": [
                        {
                            "claim_index": 0,
                            "field": "sample_diameter_max",
                            "value": diameter,
                            "normalized_value": diameter,
                            "normalized_unit": "mm",
                            "comparison_operator": "<=",
                            "status": "documented",
                            "quote": f"Maximum sample diameter {diameter} mm",
                            "locator": f"Catalogue {model} specification table",
                        },
                        {
                            "claim_index": 2,
                            "field": "magnetron_target_diameter",
                            "value": target_diameters,
                            "normalized_value": target_diameters,
                            "normalized_unit": "mm",
                            "status": "documented",
                            "quote": f"Selected FISSION target diameter {target_diameters}",
                            "locator": f"Catalogue {model} source size row",
                            "configuration_dependency": "FISSION source size selection",
                        },
                    ],
                    "optional": [
                        {
                            "claim_index": 1,
                            "field": "magnetron_power_modes",
                            "value": "RF, DC, pulsed DC, HiPIMS",
                            "status": "documented",
                            "quote": "FISSION supports RF, DC, pulsed DC and HiPIMS",
                            "locator": "FISSION source page",
                        }
                    ],
                },
            )
            for model, diameter, target_diameters in (
                ("HEX", 100, 50.8),
                ("HEX-L", 150, [50.8, 76.2]),
                ("HEX-XL", 300, [76.2, 101.6]),
            )
        ]
        records.extend(
            synthetic_profile_record(
                f"prod-{name.casefold().replace(' ', '-')}", name, {"documented": []}
            )
            for name in ("D8 ADVANCE ECO", "D8 ADVANCE", "NX10", "inVia Qontor", "LABstar Pro")
        )
        path = Path(tempfile.gettempdir()) / f"scientra-{uuid4().hex}.jsonl"
        path.write_text(
            "\n".join(__import__("json").dumps(record) for record in records), encoding="utf-8"
        )
        try:
            profiles = load_cp4_profiles(path)
        finally:
            path.unlink(missing_ok=True)
        assert len(profiles) == 8
        assert len({profile.product_id for profile in profiles}) == 8
        assert [
            profile_capability(profile, "sample_diameter_max")[0].normalized_value
            for profile in profiles[:3]
        ] == [100, 150, 300]
        for profile in profiles[:3]:
            power = profile_capability(profile, "magnetron_power_modes")[0]
            assert power.configuration_dependency
            assert "FISSION" in power.configuration_dependency
            assert power.status == ClaimStatus.OPTIONAL
            assert len(profile.dependencies) == 2
            target = profile_capability(profile, "magnetron_target_diameter")[0]
            assert target.configuration_dependency
            assert "FISSION" in target.configuration_dependency
        assert [
            profile_capability(profile, "magnetron_target_diameter")[0].normalized_value
            for profile in profiles[:3]
        ] == [50.8, [50.8, 76.2], [76.2, 101.6]]
        assert profiles[0].source.retrieval_date == date(2026, 11, 28)
        assert profiles[0].source.retrieved_at is None
        assert all(profile.commercial_demand == "unknown" for profile in profiles)

    def test_optional_modes_and_laser_support_are_not_installation_claims(self) -> None:
        nx10 = profile_from_cp4_record(
            synthetic_profile_record(
                "prod-park-nx10",
                "NX10",
                {
                    "optional": [
                        {
                            "field": "electrical_modes_optional",
                            "value": "conductive AFM",
                            "status": "optional",
                            "quote": "Optional electrical modes",
                            "locator": "p. 7",
                        }
                    ]
                },
            )
        )
        assert (
            profile_capability(nx10, "electrical_modes_optional")[0].status == ClaimStatus.OPTIONAL
        )
        renishaw = profile_from_cp4_record(
            synthetic_profile_record(
                "prod-renishaw-invia-qontor",
                "inVia Qontor",
                {
                    "documented": [
                        {
                            "field": "supported_excitation_laser_wavelength_range",
                            "value": "229 nm to 1064 nm",
                            "status": "documented",
                            "quote": "229 nm to 1064 nm",
                            "locator": "spec table",
                        }
                    ]
                },
            )
        )
        assert (
            profile_capability(renishaw, "supported_excitation_laser_wavelength_range")[0].status
            == ClaimStatus.DOCUMENTED
        )
        assert not profile_capability(renishaw, "installed_excitation_lasers")

    def test_malformed_supported_claim_without_excerpt_is_rejected(self) -> None:
        with self.assertRaises(ValidationError):
            profile_from_cp4_record(
                synthetic_profile_record(
                    "prod-test",
                    "Test",
                    {
                        "documented": [
                            {
                                "field": "feature",
                                "value": "something",
                                "status": "documented",
                                "locator": "p. 2",
                            }
                        ]
                    },
                )
            )

    def test_publication_a_rf_sputtering_is_potential_for_pvd_without_magnetron_inference(
        self,
    ) -> None:
        registry = default_registry()
        observation = method(
            "10.1007/s44291-026-00239-2",
            "RF sputtering",
            locator="§2 Experimental procedure: powered by RF",
        )
        assessed = assess_method_relevance(observation, ("physical vapour deposition",), registry)[
            0
        ]
        assert assessed.relevance == "potential_relevance"
        assert assessed.research_term == "radio frequency sputter deposition"
        background = method(
            "10.1007/s44291-026-00239-2",
            "RF magnetron sputtering",
            MethodRole.BACKGROUND,
            "§1 Introduction",
        )
        assert (
            assess_method_relevance(background, ("magnetron sputtering",), registry)[0].relevance
            == "not_performed"
        )

    def test_publication_b_spin_coating_rejects_background_sputtering_as_performed(self) -> None:
        registry = default_registry()
        paper = "10.1007/s10971-026-07105-3"
        background = method(
            paper, "RF magnetron sputtering", MethodRole.BACKGROUND, "§1 Introduction"
        )
        spin_coating = method(
            paper, "sol–gel spin coating", MethodRole.PERFORMED, "§2.1 film preparation"
        )
        assert (
            assess_method_relevance(background, ("magnetron sputtering",), registry)[0].relevance
            == "not_performed"
        )
        assert (
            assess_method_relevance(spin_coating, ("magnetron sputtering",), registry)[0].relevance
            == "no_match"
        )
        # Characterization remains a separate performed method in the same publication.
        xrd = method(
            paper, "X-ray diffraction (XRD)", MethodRole.PERFORMED, "§2.2 characterization"
        )
        assert xrd.role == MethodRole.PERFORMED

    def test_publication_c_keeps_pvd_xrd_xrr_and_afm_roles_distinct(self) -> None:
        registry = default_registry()
        paper = "10.1007/s00339-025-08268-6"
        dc = method(paper, "DC magnetron sputtering", MethodRole.PERFORMED, "§2.1 deposition")
        assert (
            assess_method_relevance(dc, ("physical vapour deposition",), registry)[0].relevance
            == "potential_relevance"
        )
        gixrd = method(
            paper,
            "Grazing-incidence X-ray diffraction (GIXRD)",
            MethodRole.PERFORMED,
            "§2.2.2 GIXRD",
        )
        assert (
            assess_method_relevance(gixrd, ("X-ray diffraction",), registry)[0].relevance
            == "potential_relevance"
        )
        afm = method(
            paper,
            "Atomic force microscopy (AFM)",
            MethodRole.PERFORMED,
            "§2.2.5 tapping mode",
        )
        assert (
            assess_method_relevance(afm, ("tapping AFM",), registry)[0].relevance
            == "potential_relevance"
        )
        xrr = method(paper, "X-ray reflectivity", MethodRole.PERFORMED, "§2.2.1 XRR")
        assert (
            assess_method_relevance(xrr, ("X-ray diffraction",), registry)[0].relevance
            == "no_match"
        )

    def test_abbreviation_context_and_relationships_do_not_collapse_techniques(self) -> None:
        registry = default_registry()
        assert registry.canonicalize("PVD") is None
        assert (
            registry.canonicalize("PVD", context="PVD deposition process")
            == "physical vapour deposition"
        )
        assert registry.relation_between("X-ray diffraction", "X-ray reflectometry") == "distinct"
        assert (
            registry.relation_between("magnetron sputter deposition", "RF magnetron sputtering")
            == "narrower"
        )

    def test_unit_conversion_and_sample_ceiling_regressions(self) -> None:
        assert normalize_value(2, "in", "length") == (50.8, "mm")
        research = parameter(
            "specimen_diameter", value=130, unit="mm", operator="=", model_scope=None
        )
        hex_base = parameter(
            "specimen_diameter", value=100, unit="mm", operator="<=", model_scope="HEX"
        )
        incompatible = align_parameters(
            research, hex_base, proposal(research, hex_base), configuration_available=True
        )
        assert incompatible.status == AlignmentStatus.DOCUMENTED_INCOMPATIBILITY
        hex_l = parameter(
            "specimen_diameter", value=150, unit="mm", operator="<=", model_scope="HEX-L"
        )
        supported_dimension = align_parameters(
            research, hex_l, proposal(research, hex_l), configuration_available=True
        )
        assert supported_dimension.status == AlignmentStatus.DOCUMENTED_MATCH
        assert supported_dimension.performance_guarantee == "not_established"

    def test_strict_ppm_bound_does_not_overclaim_and_pressure_parameters_stay_distinct(
        self,
    ) -> None:
        research = parameter(
            "oxygen_concentration",
            quantity_kind="concentration",
            subject="atmosphere",
            value=0.1,
            unit="ppm",
            operator="<",
            model_scope="LABstar Pro",
        )
        product = parameter(
            "oxygen_concentration",
            quantity_kind="concentration",
            subject="atmosphere",
            value=1,
            unit="ppm",
            operator="<",
            model_scope="LABstar Pro",
        )
        result = align_parameters(
            research, product, proposal(research, product), configuration_available=True
        )
        assert result.status == AlignmentStatus.INSUFFICIENT_EVIDENCE
        assert normalize_value(1, "ppm", "concentration") != normalize_value(
            0.1, "ppm", "concentration"
        )

        base = parameter(
            "chamber_base_pressure",
            quantity_kind="pressure",
            subject="chamber",
            value=5e-7,
            unit="mbar",
        )
        working = parameter(
            "process_working_pressure",
            quantity_kind="pressure",
            subject="process chamber",
            value=5e-3,
            unit="mbar",
        )
        result = align_parameters(
            working,
            base,
            AlignmentProposal(
                observed_parameter_id=working.parameter_id,
                product_parameter_id=base.parameter_id,
                confidence=0.99,
                rationale="unit match",
            ),
        )
        assert result.status == AlignmentStatus.INSUFFICIENT_EVIDENCE

    def test_equal_units_do_not_align_target_and_specimen_diameter(self) -> None:
        target = parameter("target_diameter", subject="sputter target", value=50.8, unit="mm")
        specimen = parameter("specimen_diameter", subject="specimen", value=50.8, unit="mm")
        result = align_parameters(
            target,
            specimen,
            AlignmentProposal(
                observed_parameter_id=target.parameter_id,
                product_parameter_id=specimen.parameter_id,
                confidence=0.99,
                rationale="same length unit",
            ),
        )
        assert result.status == AlignmentStatus.INSUFFICIENT_EVIDENCE

    def test_unknown_conditions_and_optional_source_configuration_remain_conditional(self) -> None:
        required = parameter(
            "target_to_substrate_distance",
            subject="target and substrate",
            quantity_kind="length",
            value=60,
            unit="mm",
            conditions=None,
            model_scope=None,
        )
        documented = parameter(
            "target_to_substrate_distance",
            subject="target and substrate",
            quantity_kind="length",
            value=60,
            unit="mm",
            conditions=None,
            model_scope="HEX",
        )
        result = align_parameters(
            required, documented, proposal(required, documented), configuration_available=True
        )
        assert result.status == AlignmentStatus.POTENTIAL_MATCH
        assert result.conditions_status == "unknown"

        power_need = parameter(
            "rf_source_power",
            subject="RF source",
            quantity_kind="power",
            value=80,
            unit="W",
            model_scope="HEX",
            configuration_dependency="FISSION source selection",
        )
        power_doc = parameter(
            "rf_source_power",
            subject="RF source",
            quantity_kind="power",
            value=80,
            unit="W",
            model_scope="HEX",
            configuration_dependency="FISSION source selection",
        )
        conditional = align_parameters(
            power_need, power_doc, proposal(power_need, power_doc), configuration_available=None
        )
        assert conditional.status == AlignmentStatus.CONFIGURATION_DEPENDENT

    def test_interval_crossing_product_ceiling_is_not_reported_as_a_match(self) -> None:
        research = parameter("specimen_diameter", value=100, unit="mm")
        research = research.model_copy(update={"lower_bound": 80, "upper_bound": 130})
        product = parameter("specimen_diameter", value=100, unit="mm", operator="<=")
        result = align_parameters(research, product, proposal(research, product))
        assert result.status == AlignmentStatus.INSUFFICIENT_EVIDENCE
        assert "crosses" in result.reason

    def test_inconsistent_normalized_cache_is_rejected(self) -> None:
        research = parameter("specimen_diameter", value=13, unit="cm")
        research = research.model_copy(update={"normalized_value": 80, "normalized_unit": "mm"})
        product = parameter("specimen_diameter", value=100, unit="mm", operator="<=")
        result = align_parameters(research, product, proposal(research, product))
        assert result.status == AlignmentStatus.INSUFFICIENT_EVIDENCE
        assert "supported unit conversion" in result.reason

    def test_candidate_or_unlinked_evidence_cannot_produce_documented_comparison(self) -> None:
        research = parameter("specimen_diameter", value=100, unit="mm")
        product = parameter("specimen_diameter", value=100, unit="mm")
        proposal_value = proposal(research, product)

        candidate_research = research.model_copy(
            update={"verification": VerificationState.CANDIDATE}
        )
        result = align_parameters(candidate_research, product, proposal_value)
        assert result.status == AlignmentStatus.INSUFFICIENT_EVIDENCE
        assert result.normalized_research_value == 100
        assert "supported or verified" in result.reason

        unlinked_product = product.model_copy(
            update={"evidence": product.evidence.model_copy(update={"evidence_id": None})}
        )
        result = align_parameters(research, unlinked_product, proposal_value)
        assert result.status == AlignmentStatus.INSUFFICIENT_EVIDENCE
        assert "persisted evidence IDs" in result.reason

    def test_non_finite_parameter_values_are_rejected(self) -> None:
        with self.assertRaises(ValidationError):
            ParameterObservation(
                parameter_id="specimen_diameter",
                quantity_kind="length",
                subject="specimen",
                original_term="diameter",
                original_value=float("nan"),
                original_unit="mm",
                evidence=source(),
            )

    def test_cp4_method_adapter_preserves_candidate_verification_and_temporal_precision(
        self,
    ) -> None:
        publication = {
            "id": "springer-a-rf-zns-thin-film-2026",
            "doi": "10.1007/s44291-026-00239-2",
            "url": "https://link.springer.com/article/10.1007/s44291-026-00239-2",
            "retrieved_on": "2026-11-28",
            "year": 2026,
            "source_level": "full_article_text",
        }
        row = {
            "technique": "RF sputtering",
            "quote": "powered by RF",
            "locator": "§2 Experimental procedure",
            "attribution": "performed",
            "performer": "study reports the measurement; individual operator unknown",
        }
        result = method_observation_from_cp4(publication, row, retrieval_date=None)
        assert result.role == MethodRole.PERFORMED
        assert result.verification == VerificationState.CANDIDATE
        assert result.canonical_term == "radio frequency sputter deposition"
        assert result.observed_date_value == "2026"
        assert result.observed_date_precision == "year"
        assert result.evidence.retrieval_date == date(2026, 11, 28)
        assert result.attribution == row["performer"]

    def test_shared_facility_attribution_is_not_reduced_to_background(self) -> None:
        publication = {
            "id": "fixture-paper",
            "url": "https://example.org/paper",
            "retrieved_on": "2026-11-28",
            "year": 2026,
        }
        result = method_observation_from_cp4(
            publication,
            {
                "technique": "AFM",
                "attribution": "mentioned",
                "performer": "measurements performed at a shared facility; operator unknown",
                "locator": "§2 Methods",
            },
            retrieval_date=None,
        )
        assert result.role == MethodRole.COLLABORATOR_OR_FACILITY

    def test_classification_preserves_role_attribution_and_source_date(self) -> None:
        evidence = source(
            "§1 Introduction", "RF magnetron sputtering is mentioned in the introduction."
        )
        result = classify_method(
            publication_id="10.1007/s10971-026-07105-3",
            original_term="RF magnetron sputtering",
            role=MethodRole.BACKGROUND,
            evidence=evidence,
            registry=default_registry(),
            context="thin film sputtering introduction",
        )
        assert result.role == MethodRole.BACKGROUND
        assert result.attribution == "unknown"
        assert result.observed_date == date(2026, 1, 1)

    def test_temporal_and_commercial_claims_are_not_added_by_method_relevance(self) -> None:
        observation = method("10.1007/s44291-026-00239-2", "RF sputtering")
        result = assess_method_relevance(
            observation, ("physical vapour deposition",), default_registry()
        )[0]
        assert result.relevance == "potential_relevance"
        assert result.attribution == "study-level"
        assert observation.publication_id == "10.1007/s44291-026-00239-2"
