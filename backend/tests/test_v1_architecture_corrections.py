from __future__ import annotations

import json
from itertools import permutations
import sys
from pathlib import Path

from app.research_harness.canonical_pipeline import (
    _build_dossier,
    _incomplete_validation_report,
    _investigation_completion,
    _publication_evidence_context,
    _publication_records,
    _investigation_prompt_for_seed,
    _retrieve_known_author_publications,
    _parse_screen_response,
    _screen_prompt_for_seed,
    _run_validator_subprocess,
    _run_subprocess_workers,
    _append_consolidated_alias_rows,
    _deferred_waterfall_seeds,
    _candidate_stage_counts,
    consolidate_opportunity_aliases,
    paper_query_for_seed,
    publication_matches_seed,
    rank_seeds_for_investigation,
    run_bounded_process,
    select_deep_investigation_seeds,
    score_seed_for_promotion,
    _screen_priority_score,
)
from app.research_harness.adaptive_planner import _record_strategy_yield, run_adaptive_planner
from app.research_harness.hermes_gateway import (
    ObservationStore,
    ScientraRetrievalGateway,
    TaskStore,
    _archive_snapshot_date,
    historical_evidence_status,
)
from app.research_harness.hermes_worker import _safe_failure_class
from app.research_harness.opportunity_models import OpportunitySeed, ResourceLedger
from app.research_harness.population_pipeline import classify_researcher_identity
from app.research_harness.product_profile import ProductCapabilityProfile
from app.research_harness.hermes_runner import (
    _assessment_json_is_structured,
    _finalize_when_needed,
    _protected_finalization_prompt,
    _run_protected_finalization,
)
from app.research_harness.canonical_pipeline import _validator_prior_summary
from app.commercial.adaptive_qualification import parse_validation_report


def _seed(opportunity_id: str, signal: str, *, programme: str = "") -> OpportunitySeed:
    return OpportunitySeed(
        opportunity_id=opportunity_id,
        account_key="same_researcher_same_institution",
        discovery_strategy="emerging_demand_first",
        researcher_name="Dr Example",
        institution="IIT Example",
        project_or_programme=programme,
        initial_signal=signal,
    )


def test_researcher_identity_placeholders_remain_unresolved_and_do_not_prefer_alias():
    for name in (
        "", "Unknown contact", "Unknown researcher", "Not identified",
        "Not specified", "Unidentified technical contact",
    ):
        assert classify_researcher_identity(name) == "unresolved"
    assert classify_researcher_identity("Dr Example Person") == "candidate_name_unverified"

    placeholder = _seed(
        "a_placeholder", "Same funded programme", programme="Specific shared programme"
    ).model_copy(update={
        "institution": "IIT Example", "researcher_name": "Not specified",
        "seed_urls": ["https://example.org/tender/123"],
    })
    named = _seed(
        "z_candidate", "Same funded programme", programme="Specific shared programme"
    ).model_copy(update={
        "institution": "IIT Example", "researcher_name": "Candidate Person",
        "seed_urls": ["https://example.org/tender/123"],
    })
    consolidated, _, groups = consolidate_opportunity_aliases([placeholder, named], {})
    assert len(consolidated) == 1
    assert consolidated[0].opportunity_id == "z_candidate"
    assert groups[0]["associated_researchers"] == [
        row for row in consolidated[0].related_candidates
        if row["researcher_identity_status"] != "unresolved"
    ]


def test_placeholder_does_not_trigger_author_publication_lookup(tmp_path: Path):
    seed = _seed("placeholder", "Layered material project").model_copy(
        update={"researcher_name": "Unidentified technical contact", "laboratory": "Example lab"}
    )
    class MustNotSearch:
        current_opportunity_id = ""
        def search_author_publications(self, **kwargs):
            raise AssertionError("placeholder was routed to author-specific retrieval")
    store = ObservationStore(tmp_path / "observations.json")
    profile = ProductCapabilityProfile(
        product_key="beam", manufacturer="Maker", product_family="Ion Beam"
    )
    enriched = _retrieve_known_author_publications(
        [seed], gateway=MustNotSearch(), observations=store, profile=profile
    )
    assert enriched[0].relevant_publications == []
    prompt = _investigation_prompt_for_seed(profile=profile, seed=seed)
    assert "Example lab" in prompt
    assert "Unidentified technical contact" not in prompt


def test_retained_30_seed_population_has_one_waterfall_row_per_raw_candidate():
    root = Path(__file__).resolve().parents[2]
    fixture = root / (
        "evaluations/v1_runs/bounded_live_validation_2026-12-04/"
        "prevac_sputtering/planner_result.json"
    )
    raw = [OpportunitySeed.model_validate(row) for row in json.loads(fixture.read_text())["seeds"]]
    assert len(raw) == 30
    consolidated, _, groups = consolidate_opportunity_aliases(raw, {})
    assert len(consolidated) == 28
    selected_ids = {row["opportunity_id"] for row in rank_seeds_for_investigation(consolidated)[:4]}
    deferred = _deferred_waterfall_seeds(consolidated, selected_ids, groups)
    assert {seed.opportunity_id for seed in deferred} == {
        seed.opportunity_id for seed in consolidated if seed.opportunity_id not in selected_ids
    }
    canonical_rows = [
        {
            "opportunity_id": seed.opportunity_id,
            "decision": (
                "screened_candidate" if seed.opportunity_id in selected_ids
                else "deferred_for_bounded_capacity"
            ),
        }
        for seed in (
            [seed for seed in consolidated if seed.opportunity_id in selected_ids] + deferred
        )
    ]
    waterfall = _append_consolidated_alias_rows(canonical_rows, groups)
    candidate_ids = [row["opportunity_id"] for row in waterfall]
    assert len(deferred) == 24
    assert len(candidate_ids) == 30
    assert set(candidate_ids) == {seed.opportunity_id for seed in raw}
    assert len(candidate_ids) == len(set(candidate_ids))
    for group in groups:
        canonical = next(
            row for row in waterfall
            if row["opportunity_id"] == group["canonical_opportunity_id"]
        )
        assert canonical["decision"] in {"screened_candidate", "deferred_for_bounded_capacity"}
        for alias in set(group["member_opportunity_ids"]) - {group["canonical_opportunity_id"]}:
            row = next(item for item in waterfall if item["opportunity_id"] == alias)
            assert row["decision"] == "consolidated_into_opportunity"
            assert row["consolidated_into"] == canonical["opportunity_id"]


def test_repeated_strategy_yields_accumulate_and_keep_invocations_distinct():
    totals = {}
    invocations = []
    _record_strategy_yield(
        totals, invocations, strategy="funding_first", raw_yield=9,
        unique_contributions=9,
    )
    _record_strategy_yield(
        totals, invocations, strategy="funding_first", raw_yield=8,
        unique_contributions=6,
    )
    assert totals == {"funding_first": 15}
    assert invocations == [
        {
            "strategy": "funding_first", "invocation": 1, "raw_yield": 9,
            "unique_opportunity_contributions": 9,
        },
        {
            "strategy": "funding_first", "invocation": 2, "raw_yield": 8,
            "unique_opportunity_contributions": 6,
        },
    ]


def test_candidate_report_counts_separate_discovery_screening_and_promotion():
    assert _candidate_stage_counts(
        raw_count=30, consolidated_count=28, screened_count=4, promotion_count=2,
    ) == {
        "raw_seeds": 30,
        "consolidated_opportunities": 28,
        "screened_candidates": 4,
        "promoted_to_investigation": 2,
        "promotion_count": 2,
    }


def test_investigation_priority_uses_evidence_not_discovery_order():
    # Deliberately place the weak and contradictory opportunities first.
    population = [
        _seed("weak", "Researcher page with broad materials interest"),
        _seed("completed", "Completed tender and system already purchased"),
        _seed(
            "strong",
            "Funded postdoc recruitment for MBE thin-film quantum device fabrication; new facility",
            programme="National Quantum Mission project",
        ),
        _seed("uncertain", "Possible thin-film programme; equipment status unknown"),
    ]
    ranked = rank_seeds_for_investigation(population)
    assert [row["opportunity_id"] for row in ranked][0] == "strong"
    assert next(row for row in ranked if row["opportunity_id"] == "completed")["score"] < next(
        row for row in ranked if row["opportunity_id"] == "weak"
    )["score"]
    assert "contradictory completed-purchase signal" in next(
        row for row in ranked if row["opportunity_id"] == "completed"
    )["reasons"][-1]


def test_publication_attribution_requires_exact_name_and_publication_affiliation():
    record = {
        "author_institution_pairs": [
            {"author_name": "Jinu Job", "institution_name": "Indira Gandhi Centre for Atomic Research"}
        ]
    }
    assert publication_matches_seed(
        _seed("jinu", "MBE Sb thin films").model_copy(
            update={"researcher_name": "Jinu Job", "institution": "Indira Gandhi Centre for Atomic Research"}
        ),
        record,
    )
    assert not publication_matches_seed(
        _seed("ankush-old", "III-nitride epitaxy").model_copy(
            update={"researcher_name": "Ankush Bag", "institution": "Indian Institute of Technology Mandi"}
        ),
        {"author_institution_pairs": [{"author_name": "Ankush Bag", "institution_name": "Indian Institute of Technology Guwahati"}]},
    )
    assert not publication_matches_seed(
        _seed("wrong-name", "MBE Sb thin films").model_copy(
            update={"researcher_name": "Jinu Bag", "institution": "Indira Gandhi Centre for Atomic Research"}
        ),
        record,
    )


def test_validator_packet_preserves_all_original_observation_quotes():
    seed = _seed("packet", "MBE epitaxy")
    observations = [
        {"dimension": "scientific_fit", "status": "supported", "summary": f"fact {i}",
         "source_id": f"source:{i}", "source_url": f"https://example.org/{i}",
         "source_date": None, "quote": f"verbatim quote {i}", "opportunity_id": seed.opportunity_id}
        for i in range(1, 6)
    ]
    packet = _validator_prior_summary(seed=seed, investigation_text="partial result", observations=observations)
    for i in range(1, 6):
        assert f"source:{i}" in packet
        assert f"verbatim quote {i}" in packet


def test_validator_packet_includes_all_observations_and_verified_publications():
    seed = _seed("packet-all", "oxide film workflow").model_copy(update={
        "relevant_publications": [{
            "doi": "10.1234/example", "work_id": "W123", "title": "Verified work", "verified_author": "Dr Example",
            "verified_author_id": "A123", "verified_affiliation": "IIT Example",
            "author_attribution_verified": True, "publication_time_affiliations": [
                {"display_name": "IIT Example"}, {"display_name": "Partner Institute"},
                {"display_name": "Third Institute"},
            ],
            "publication_date": "2024-01-01", "content_scope": "abstract_only",
            "abstract_or_full_text_passages": ["Original abstract passage."],
        }]
    })
    observations = [{"dimension": "equipment_compatibility", "status": "supported", "summary": str(i),
        "source_id": f"s{i}", "source_url": "https://example.org", "source_date": None,
        "opportunity_id": seed.opportunity_id, "quote": f"quote {i}"} for i in range(12)]
    observations[-1]["status"] = "contradicted"
    packet = _validator_prior_summary(seed=seed, investigation_text="partial", observations=observations)
    assert '"doi": "10.1234/example"' in packet
    assert '"work_id": "W123"' in packet and '"verified_author_id": "A123"' in packet
    assert '"display_name": "IIT Example"' in packet
    assert '"display_name": "Third Institute"' in packet
    assert "Original abstract passage." in packet
    assert "quote 11" in packet
    assert "all material contradictions included" in packet
    validation = parse_validation_report(candidate_key="k", name="Dr Example", institution="IIT Example", product_key="custom", raw={})
    dossier = _build_dossier(
        seed=seed,
        profile=ProductCapabilityProfile(product_key="custom", manufacturer="Maker", product_family="System"),
        inv_json={}, inv_text="", val_report=validation, observations_list=observations,
        decisions=[], sources={},
    )
    assert dossier.relevant_publications[0]["verified_author_id"] == "A123"
    assert dossier.relevant_publications[0]["doi"] == "10.1234/example"


def test_validator_packet_groups_repeated_claims_and_keeps_conflicting_evidence_and_scope():
    seed = _seed("dedupe-packet", "MBE").model_copy(update={"opportunity_id": "opp-1"})
    rows = [
        {"opportunity_id": "opp-1", "dimension": "equipment_compatibility", "status": "supported",
         "summary": "Existing system supports oxide deposition", "source_id": "s1", "source_url": "https://a.test",
         "source_date": "2026-01-01", "quote": "Current chamber supports oxide deposition."},
        {"opportunity_id": "opp-1", "dimension": "equipment_compatibility", "status": "supported",
         "summary": "Existing system supports oxide deposition", "source_id": "s2", "source_url": "https://b.test",
         "source_date": "2026-02-01", "quote": "The chamber is used for oxide deposition."},
        {"opportunity_id": "opp-1", "dimension": "equipment_compatibility", "status": "contradicted",
         "summary": "No dedicated oxide capability is reported", "source_id": "s3", "source_url": "https://c.test",
         "source_date": "2026-03-01", "quote": "No dedicated oxide capability is reported."},
        {"opportunity_id": "other-opportunity", "dimension": "funding", "status": "supported",
         "summary": "Foreign grant", "source_id": "other", "source_url": "https://other.test",
         "source_date": None, "quote": "Funding for unrelated work."},
    ]
    packet = _validator_prior_summary(seed=seed, investigation_text="partial", observations=rows)
    assert packet.count("Existing system supports oxide deposition") == 1
    assert "s1@https://a.test" in packet and "s2@https://b.test" in packet
    assert '"Current chamber supports oxide deposition."' in packet
    assert '"The chamber is used for oxide deposition."' in packet
    assert packet.index("[equipment_compatibility|contradicted]") < packet.index("[equipment_compatibility|supported]")
    assert "Foreign grant" not in packet


def test_dossier_classifies_evidence_backed_emerging_equipment_demand():
    seed = _seed("emerging", "new experimental programme")
    validation = parse_validation_report(
        candidate_key="candidate", name="Dr Example", institution="IIT Example", product_key="custom",
        raw={
            "breakdown": {"scientific_product_compatibility": 12, "emerging_equipment_need": 20,
                          "commercial_timing": 15, "financial_institutional_capacity": 2},
            "opportunity_stage_flags": {}, "evidence_confidence": "medium",
            "disqualifying_evidence_status": "clean", "commercial_disposition": "qualify_further",
            "why_pursue_or_not": "Evidence supports targeted follow-up.",
            "recommended_sales_action": "Discuss the documented growth-capability gap.",
        },
    )
    quote = "The laboratory is establishing a new oxide growth programme."
    dossier = _build_dossier(
        seed=seed, profile=ProductCapabilityProfile(product_key="custom", manufacturer="Maker", product_family="System"),
        inv_json={"incremental_equipment_rationale": "A distinct oxide growth capability is documented."},
        inv_text="", val_report=validation,
        observations_list=[{"opportunity_id": seed.opportunity_id, "dimension": "unmet_need", "status": "supported",
                            "source_id": "s1", "quote": quote}], decisions=[], sources={"s1": {"text": quote}},
    )
    assert dossier.commercial_opportunity_type == "emerging_equipment_demand"
    assert dossier.buying_confidence_score == validation.buying_potential_score


def test_investigation_prompt_derives_publication_objective_from_profile():
    profile = ProductCapabilityProfile(product_key="custom", manufacturer="Maker", product_family="Ion Beam",
        summary="Focused ion beam milling and cross-section imaging.")
    prompt = _investigation_prompt_for_seed(profile=profile, seed=_seed("custom", "cross sections"))
    assert "Ion Beam" in prompt and "Focused ion beam milling" in prompt
    assert "product-specific MBE query" not in prompt


def test_canonical_known_researcher_enrichment_uses_profile_and_persisted_tool_records(tmp_path):
    seed = _seed("live-known-author", "active experimental programme")
    store = ObservationStore(tmp_path / "observations.json")
    class FakeGateway:
        current_opportunity_id = ""
        def search_author_publications(self, **kwargs):
            assert self.current_opportunity_id == seed.opportunity_id
            assert kwargs["author_name"] == seed.researcher_name
            assert "Ion Beam" in kwargs["query"]
            store.record_publications(opportunity_id=self.current_opportunity_id, publications=[{
                "doi": "10.1234/live", "title": "Author work", "verified_author_id": "A999",
                "verified_author": "Dr Example", "author_attribution_verified": True,
                "author_affiliations_at_publication": [{"display_name": "Prior Institute"}],
                "publication_date": "2023-02-01", "content_scope": "abstract_only",
                "abstract_excerpt": "Original passage.",
            }])
    profile = ProductCapabilityProfile(product_key="beam", manufacturer="Maker", product_family="Ion Beam", summary="Milling")
    enriched = _retrieve_known_author_publications([seed], gateway=FakeGateway(), observations=store, profile=profile)
    assert enriched[0].relevant_publications[0]["verified_author_id"] == "A999"
    assert enriched[0].relevant_publications[0]["publication_time_affiliations"][0]["display_name"] == "Prior Institute"


def test_finalizer_accepts_only_structured_assessment_and_keeps_partial_state_distinct():
    complete = {"researcher_name": "Dr Example", "researcher_role": "PI", "institution": "IIT Example",
        "research_programme": "Experimental", "relevant_publications": [], "materials_and_objectives": "",
        "existing_experimental_processes": "", "scientific_requirements_or_limitations": "",
        "acquisition_strategy": "unknown", "recommended_sales_action": "Hold pending evidence."}
    assert _assessment_json_is_structured(json.dumps(complete))
    assert not _assessment_json_is_structured('{"researcher_name":"Dr Example"')


def test_protected_finalizer_has_one_iteration_and_no_tools():
    captured = {}
    class FakeAgent:
        def __init__(self, **kwargs):
            captured.update(kwargs)
        def run_conversation(self, prompt):
            captured["prompt"] = prompt
            return {"completed": True, "final_response": json.dumps({
                "researcher_name": "Dr Example", "researcher_role": "PI", "institution": "IIT Example",
                "research_programme": "Experimental", "relevant_publications": [], "materials_and_objectives": "",
                "existing_experimental_processes": "", "scientific_requirements_or_limitations": "",
                "acquisition_strategy": "unknown", "recommended_sales_action": "Hold pending evidence."})}
    result = _run_protected_finalization(FakeAgent, endpoint="e", api_key="k", model="m", prompt="evidence")
    assert captured["max_iterations"] == 1
    assert captured["enabled_toolsets"] == []
    assert captured["prompt"] == "evidence"
    assert _assessment_json_is_structured(result["final_response"])


def test_protected_finalizer_uses_dossier_top_level_contract():
    prompt = _protected_finalization_prompt({"research_response": "partial", "verified_publications": []})
    assert "researcher_name" in prompt and "relevant_publications" in prompt
    assert "Do not wrap these fields inside researcher, assessment, opportunity_assessment" in prompt
    assert "do not add methods or limitations absent" in prompt


def test_nested_retained_mbe_finalizer_response_gets_one_bounded_repair():
    assessment = {
        "researcher_name": "Dr Example", "researcher_role": "PI", "institution": "Plaksha University",
        "research_programme": "MBE tender", "relevant_publications": [], "materials_and_objectives": "h-BN/TMDC",
        "existing_experimental_processes": "Unknown", "scientific_requirements_or_limitations": "RHEED/load-lock",
        "acquisition_strategy": "buy_turnkey", "recommended_sales_action": "Verify tender status.",
    }
    # The retained failure wrapped otherwise usable dossier fields in an assessment envelope.
    malformed_shapes = [
        {"research_execution_state": {"complete": False}, "assessment": assessment},
        {
            "assessment_status": "partial", "research_execution_state": {"complete": False},
            "researcher": {"name": "Dr Example"}, "opportunity_assessment": assessment,
            "commercial_timing": {}, "verified_publications": [], "quote_backed_evidence": [],
            "recommended_action": "Verify the tender.",
        },
    ]
    for malformed in malformed_shapes:
        assert not _assessment_json_is_structured(json.dumps(malformed))
        responses = [malformed, assessment]
        prompts = []

        class FakeAgent:
            def __init__(self, **kwargs):
                assert kwargs["max_iterations"] == 1
                assert kwargs["enabled_toolsets"] == []

            def run_conversation(self, prompt):
                prompts.append(prompt)
                return {"final_response": json.dumps(responses.pop(0)), "api_calls": 1, "total_tokens": 100}

        result, error = _finalize_when_needed(
            FakeAgent, endpoint="e", api_key="k", model="m", prompt="retained MBE evidence",
            research_completed=False, research_response=json.dumps(assessment),
        )
        assert not error
        assert len(prompts) == 2
        assert "one bounded correction" in prompts[1]
        assert _assessment_json_is_structured(result["final_response"])
        assert result["api_calls"] == 2 and result["total_tokens"] == 200


def test_retained_kannur_and_cuhp_aliases_consolidate_before_slots_but_distinct_projects_remain():
    kannur = [
        _seed("kannur_department", "Existing sputtering-unit parts retender", programme="ANRF PAIR Project").model_copy(update={
            "institution": "Kannur University", "laboratory": "Department of Chemistry, Swami Anandatheertha Campus",
            "researcher_name": "", "seed_urls": ["https://kannuruniversity.ac.in/media/documents/Retender_NIT.pdf"],
        }),
        _seed("kannur_unknown", "Retender for parts, installation and commissioning", programme="ANRF–PAIR project").model_copy(update={
            "institution": "Kannur University", "laboratory": "Department of Chemistry, Swami Anandatheertha Campus",
            "researcher_name": "Unknown contact", "seed_urls": ["https://kannuruniversity.ac.in/media/documents/Retender_NIT.pdf"],
        }),
        _seed("kannur_unidentified", "Department retender for existing unit", programme="ANRF PAIR Project").model_copy(update={
            "institution": "Kannur University", "laboratory": "Department of Chemistry, Swami Anandatheertha Campus",
            "researcher_name": "Not identified", "seed_urls": ["https://kannuruniversity.ac.in/media/documents/Retender_NIT.pdf"],
        }),
    ]
    cuhp = [
        _seed("cuhp_department", "DREAMS lab buildout", programme="Dynamic Research Ecosystem for Advanced Materials (DREAMS), ANRF-PAIR").model_copy(update={
            "institution": "Central University of Himachal Pradesh", "laboratory": "Department of Nano Science and Materials",
            "researcher_name": "", "seed_urls": ["https://cuhimachal.ac.in/index.php/SPMS/nano_projects/dept_nano_science_materials"],
        }),
        _seed("cuhp_paul", "DREAMS funded lab buildout", programme="Dynamic Research Ecosystem for Advanced Materials (DREAMS), ANRF PAIR").model_copy(update={
            "institution": "Central University of Himachal Pradesh", "laboratory": "Department of Nano Science & Materials, School of Physical and Material Sciences",
            "researcher_name": "Surinder Paul", "seed_urls": ["https://cuhimachal.ac.in/index.php/SPMS/nano_projects/dept_nano_science_materials"],
        }),
        _seed("cuhp_kumar", "DREAMS five-year funded programme", programme="Dynamic Research Ecosystem for Advanced Materials (DREAMS), ANRF-PAIR").model_copy(update={
            "institution": "Central University of Himachal Pradesh", "laboratory": "Department of Nano Science and Materials",
            "researcher_name": "Rajesh Kumar", "seed_urls": ["https://cuhimachal.ac.in/index.php/SPMS/nano_projects/dept_nano_science_materials"],
        }),
        _seed("cuhp_other", "Separate project with separate scope", programme="New oxide nanocomposite project").model_copy(update={
            "institution": "Central University of Himachal Pradesh", "laboratory": "Department of Nano Science and Materials",
            "researcher_name": "Other PI", "seed_urls": ["https://cuhimachal.ac.in/index.php/SPMS/department/dept_nano_science_materials"],
        }),
    ]
    distinct = [
        _seed(f"other_{i}", f"Distinct funded opportunity {i}", programme=f"Independent programme {i}").model_copy(update={
            "institution": "Central University of Himachal Pradesh", "laboratory": f"Different laboratory {i}",
            "researcher_name": f"PI {i}", "seed_urls": [f"https://example.org/project/{i}"],
        })
        for i in range(1, 4)
    ]
    population = kannur + cuhp + distinct
    raw_top_five = {
        row["opportunity_id"]
        for row in rank_seeds_for_investigation(population)[:5]
    }
    consolidated, _, decisions = consolidate_opportunity_aliases(population, {})
    assert len(consolidated) == 6
    assert len(decisions) == 2
    groups = {tuple(group["member_opportunity_ids"]): group for group in decisions}
    assert any(set(ids) == {"kannur_department", "kannur_unknown", "kannur_unidentified"} for ids in groups)
    assert any(set(ids) == {"cuhp_department", "cuhp_paul", "cuhp_kumar"} for ids in groups)
    cuhp_group_seed = next(seed for seed in consolidated if len(seed.related_candidates) == 3 and seed.institution.startswith("Central"))
    assert {row["researcher_name"] for row in cuhp_group_seed.related_candidates} >= {"Surinder Paul", "Rajesh Kumar"}
    assert all(
        row["researcher_identity_status"] == classify_researcher_identity(row["researcher_name"])
        for row in cuhp_group_seed.related_candidates
    )
    assert cuhp_group_seed.seed_urls == ["https://cuhimachal.ac.in/index.php/SPMS/nano_projects/dept_nano_science_materials"]
    # Aliases occupy multiple positions in the raw ranking, but consolidation
    # happens before the production max-candidate cut and leaves unique slots.
    assert any(
        len(raw_top_five & set(group["member_opportunity_ids"])) > 1
        for group in decisions
    )
    merged_screens = {
        seed.opportunity_id: {"verdict": "pass", "screen_status": "completed"}
        for seed in consolidated
    }
    selected, _ = select_deep_investigation_seeds(consolidated, merged_screens, limit=5)
    assert len(selected) == 5
    assert len({seed.opportunity_id for seed in selected}) == 5

    retained = cuhp_group_seed.model_copy(update={
        "broad_scientific_enrichment_status": "timed_out",
        "topic_scientific_evidence": [{
            "doi": "10.1234/topic", "title": "Thin film study",
            "candidate_attribution_status": "unresolved", "content_scope": "abstract_only",
        }],
    })
    packet = _validator_prior_summary(seed=retained, investigation_text="partial", observations=[])
    assert "status: timed_out" in packet
    assert "not evidence about this candidate" in packet
    validation = parse_validation_report(
        candidate_key="cuhp", name="Department lead", institution=retained.institution,
        product_key="custom", raw={},
    )
    dossier = _build_dossier(
        seed=retained,
        profile=ProductCapabilityProfile(product_key="custom", manufacturer="Maker", product_family="System"),
        inv_json={}, inv_text="", val_report=validation, observations_list=[], decisions=[], sources={},
        investigation_status="incomplete", investigation_stop_reason="partial_evidence",
    )
    assert dossier.broad_scientific_enrichment_status == "timed_out"
    assert dossier.unattributed_topic_evidence[0]["candidate_attribution_status"] == "unresolved"
    assert len(dossier.associated_researchers) == 3
    assert dossier.consolidation_evidence


def test_completed_structured_investigation_skips_redundant_finalizer():
    class MustNotRun:
        def __init__(self, **kwargs):
            raise AssertionError("completed assessment should not trigger another model call")
    response = json.dumps({"researcher_name": "Dr Example", "researcher_role": "PI", "institution": "IIT Example",
        "research_programme": "Experimental", "relevant_publications": [], "materials_and_objectives": "",
        "existing_experimental_processes": "", "scientific_requirements_or_limitations": "",
        "acquisition_strategy": "unknown", "recommended_sales_action": "Hold pending evidence."})
    result, error = _finalize_when_needed(
        MustNotRun, endpoint="e", api_key="k", model="m", prompt="unused",
        research_completed=True, research_response=response,
    )
    assert result == {} and error == ""


def test_finalizer_failure_is_reported_without_replacing_partial_research():
    class BrokenFinalizer:
        def __init__(self, **kwargs):
            raise TimeoutError("bounded synthesis timeout")
    partial = "evidence collected before timeout"
    result, error = _finalize_when_needed(
        BrokenFinalizer, endpoint="e", api_key="k", model="m", prompt="evidence",
        research_completed=False, research_response=partial,
    )
    assert result == {}
    assert error == "TimeoutError: bounded synthesis timeout"
    assert partial == "evidence collected before timeout"


def test_missing_final_worker_result_uses_durable_timeout_state():
    assert _investigation_completion({}, {"status": "incomplete", "stop_reason": "worker_killed_timeout"}) == (
        "incomplete", "worker_killed_timeout"
    )
    assert _investigation_completion({}, {"status": "pending"}) == ("not_run", "worker_result_missing")


def test_randomized_mixed_candidate_population_promotes_by_evidence_and_records_reasons():
    population = [
        _seed(
            "funded_expansion",
            "Funded postdoc recruitment for MBE quantum device fabrication in a new laboratory",
            programme="National Quantum Mission project",
        ),
        _seed("uncertain_need", "Thin film epitaxy publication; capacity gap unresolved"),
        _seed("generic_research", "Researcher page with broad materials interest"),
        _seed("purchased", "Completed tender; system already purchased"),
    ]
    expected_rank = ["funded_expansion", "uncertain_need", "generic_research", "purchased"]
    screens = {
        "funded_expansion": {"verdict": "pass", "screen_status": "completed"},
        "uncertain_need": {"verdict": "uncertain", "screen_status": "completed"},
        "generic_research": {"verdict": "pass", "screen_status": "completed"},
        "purchased": {"verdict": "pass", "screen_status": "completed"},
    }

    for ordering in permutations(population):
        ranked = rank_seeds_for_investigation(list(ordering))
        assert [item["opportunity_id"] for item in ranked] == expected_rank
        selected, decisions = select_deep_investigation_seeds(
            [next(seed for seed in population if seed.opportunity_id == item["opportunity_id"]) for item in ranked],
            screens,
            limit=2,
        )
        assert [seed.opportunity_id for seed in selected] == ["funded_expansion", "uncertain_need"]
        assert decisions == {
            "funded_expansion": "promoted_for_targeted_investigation",
            "uncertain_need": "promoted_for_targeted_investigation",
            "generic_research": "deferred_for_bounded_investigation_capacity",
            "purchased": "deferred_for_bounded_investigation_capacity",
        }

    by_id = {item["opportunity_id"]: item for item in rank_seeds_for_investigation(population)}
    assert "potential funding or mission signal" in by_id["funded_expansion"]["reasons"]
    assert "contradictory completed-purchase signal reduces new-system priority" in by_id["purchased"]["reasons"]


def test_screen_accepts_valid_structured_result_at_iteration_cap_but_fails_closed():
    valid_at_cap = {
        "completed": False,
        "error": None,
        "final_response": '{"verdict":"pass","reason":"Supplied verified papers support plausible experimental fit."}',
    }
    assert _parse_screen_response(valid_at_cap, terminated=False) == {
        "verdict": "pass",
        "reason": "Supplied verified papers support plausible experimental fit.",
    }
    assert _parse_screen_response(valid_at_cap, terminated=False, worker_exit_code=0) is not None
    assert _parse_screen_response(valid_at_cap, terminated=False, worker_exit_code=1) is None
    assert _parse_screen_response(valid_at_cap, terminated=True) is None
    assert _parse_screen_response({**valid_at_cap, "error": "provider failure"}, terminated=False) is None
    assert _parse_screen_response({**valid_at_cap, "final_response": '{"verdict":"maybe","reason":"x"}'}, terminated=False) is None
    assert _parse_screen_response({**valid_at_cap, "final_response": '{"verdict":"pass","reason":""}'}, terminated=False) is None


def test_structured_screen_evidence_ranks_candidates_independent_of_input_order():
    candidates = [
        _seed("alpha", "active experimental programme"),
        _seed("beta", "active experimental programme"),
        _seed("gamma", "active experimental programme"),
    ]
    evidence = {
        "alpha": {"scientific_fit": "strong", "research_recency": "current_2y", "new_programme": "verified",
                  "lab_development": "verified", "financial_pathway": "awarded_funding", "source_quality": "primary",
                  "investigation_value": "high"},
        "beta": {"scientific_fit": "moderate", "research_recency": "stale", "existing_equipment": "adequate",
                 "investigation_value": "low"},
        "gamma": {"scientific_fit": "strong", "research_recency": "recent_5y", "existing_equipment": "documented_gap",
                  "financial_pathway": "credible_pathway", "source_quality": "primary", "investigation_value": "high"},
    }
    screens = {key: {"priority_evidence": value} for key, value in evidence.items()}
    first = rank_seeds_for_investigation(candidates, screens)
    second = rank_seeds_for_investigation(list(reversed(candidates)), screens)
    assert [row["opportunity_id"] for row in first] == [row["opportunity_id"] for row in second]
    assert first[0]["opportunity_id"] == "alpha"
    assert first[0]["score"] > first[1]["score"] > first[2]["score"]
    assert any("new_programme: verified" in reason for reason in first[0]["reasons"])


def test_screen_priority_penalizes_completed_purchase_and_adequate_equipment():
    completed, reasons = _screen_priority_score({
        "procurement_stage": "completed", "existing_equipment": "adequate", "investigation_value": "low"
    })
    assert completed < 0
    assert any("procurement_stage: completed" in reason for reason in reasons)


def test_deep_waterfall_caps_completed_screens_and_defers_incomplete_screens():
    weak = _seed("weak", "Broad researcher page with unspecified materials")
    strong = _seed(
        "strong",
        "Funded postdoc recruitment for MBE thin-film quantum device fabrication; new laboratory",
        programme="National Quantum Mission project",
    )
    uncertain = _seed("uncertain", "Possible MBE programme, equipment requirement unknown")
    ordered = [strong, uncertain, weak]
    results = {
        "strong": {"verdict": "pass", "screen_status": "completed"},
        "uncertain": {"verdict": "uncertain", "screen_status": "incomplete"},
        "weak": {"verdict": "pass", "screen_status": "completed"},
    }

    selected, decisions = select_deep_investigation_seeds(ordered, results, limit=1)
    assert [seed.opportunity_id for seed in selected] == ["strong"]
    assert decisions == {
        "strong": "promoted_for_targeted_investigation",
        "uncertain": "deferred_incomplete_technical_screen",
        "weak": "deferred_for_bounded_investigation_capacity",
    }


def test_skip_screen_preserves_bounded_ordered_selection():
    seeds = [
        _seed("first", "Strong MBE funding recruitment signal"),
        _seed("second", "Strong thin film new laboratory signal"),
    ]
    selected, decisions = select_deep_investigation_seeds(seeds, {}, limit=1, skip_screen=True)
    assert [seed.opportunity_id for seed in selected] == ["first"]
    assert decisions["second"] == "deferred_for_bounded_investigation_capacity"


def test_paper_query_uses_topic_and_leaves_identity_to_exact_match():
    seed = _seed(
        "op-a",
        "Thin film epitaxy and device integration",
        programme="Molecular-beam-epitaxy growth of transition-metal dichalcogenides",
    )
    seed = seed.model_copy(update={"researcher_name": "Dr Example", "institution": "IIT Example"})
    query = paper_query_for_seed(seed)
    assert "molecular-beam-epitaxy" in query.casefold()
    assert "dr example" not in query.casefold()
    assert "iit example" not in query.casefold()


def test_screen_prompt_receives_matched_scientific_evidence_and_keeps_commercial_gate():
    seed = _seed(
        "paper-screen",
        "OpenAlex full-text records identify experimental 2D materials work",
        programme="Molecular beam epitaxy of MoTe2 quantum wells",
    ).model_copy(update={"researcher_name": "Dr Example", "institution": "IIT Example"})
    records = [
        {
            "doi": f"10.5555/example.{index}",
            "work_id": f"https://openalex.org/W{index}",
            "title": f"Experimental thin-film paper {index}",
            "verified_author": "Dr Example",
            "verified_author_id": "https://openalex.org/A123",
            "verified_affiliation": "IIT Example",
            "author_attribution_verified": True,
            "publication_time_affiliations": [{"display_name": "IIT Example", "id": "I1", "country_code": "IN"}],
            "publication_year": 2025,
            "content_scope": "full_text",
            "materials": ["MoTe2", "WSe2"],
            "existing_methods_instruments": ["MBE growth", "RHEED"],
            "experimental_objective": "Grow a MoTe2 quantum well and measure its transport.",
            "processing_conditions": "Growth is performed under UHV conditions.",
            "key_results": "The authors demonstrate repeatable MBE-grown films.",
            "pain_points": [{
                "description": "No MBE-specific bottleneck is reported.",
                "verbatim_passage": "No equipment limitation is identified.",
                "claim_type": "explicit_limitation",
            }],
            "planned_future_work": "No specific purchase plan is reported.",
            "external_facility_dependence": "Facility use is acknowledged without a stated access gap.",
            "funding_acknowledgments": ["Synthetic research grant"],
            "product_match": {
                "product_configuration": "PREVAC MBE may be scientifically relevant.",
                "expected_scientific_improvement": "No incremental benefit is established.",
                "alternative_solutions": "Current methods include shared facilities.",
            },
        }
        for index in range(1, 4)
    ]
    seed = seed.model_copy(update={"relevant_publications": records})

    context = _publication_evidence_context(_publication_records(seed))
    bounded_context = _publication_evidence_context(_publication_records(seed), max_chars=3000)
    prompt = _screen_prompt_for_seed(
        manufacturer="PREVAC",
        family="MBE Systems",
        profile_summary="PREVAC MBE profile",
        seed=seed,
    )

    for index in range(1, 4):
        assert f"10.5555/example.{index}" in context
    assert "MBE growth" in context
    assert "Grow a MoTe2 quantum well" in context
    assert "No equipment limitation is identified." in context
    assert "No incremental benefit is established." in context
    assert len(bounded_context) <= 3000
    for index in range(1, 4):
        assert f"10.5555/example.{index}" in bounded_context
    assert "MBE growth" in bounded_context
    assert "https://openalex.org/W1" in bounded_context
    assert "https://openalex.org/A123" in bounded_context
    assert '"display_name": "IIT Example"' in bounded_context
    assert "Source-matched structured scientific paper evidence" in prompt
    assert "do not infer incremental equipment need or buying intent" in prompt


def test_waterfall_does_not_score_explicitly_absent_facility_need():
    review_only = _seed(
        "review-only",
        "Review of van der Waals epitaxy by MBE; relevant scientific signal, "
        "though not evidence of a current experimental programme or facility constraint.",
    )
    score, reasons = score_seed_for_promotion(review_only)
    assert score == 3  # MBE relevance, no inferred infrastructure change.
    assert "equipment or infrastructure change signal" not in reasons


def test_opportunity_observations_do_not_bleed_between_projects(tmp_path: Path):
    store = ObservationStore(tmp_path / "observations.json")
    common = {
        "candidate_name": "Dr Example",
        "institution": "IIT Example",
        "dimension": "funding",
        "status": "supported",
        "summary": "Project-specific award",
        "source_id": "source-1",
        "source_url": "https://example.org/award",
        "source_route": "direct_public_source",
        "retrieved_at": "2026-01-01T00:00:00+00:00",
        "quote": "Awarded for Project A",
        "source_date": "2026-01-01",
    }
    store.record(**common, opportunity_id="project-a")
    store.record(**{**common, "quote": "Awarded for Project B"}, opportunity_id="project-b")
    assert [item["quote"] for item in store.by_opportunity["project-a"]["observations"]] == [
        "Awarded for Project A"
    ]
    assert [item["quote"] for item in store.by_opportunity["project-b"]["observations"]] == [
        "Awarded for Project B"
    ]
    restored = ObservationStore(tmp_path / "observations.json")
    assert set(restored.by_opportunity) == {"project-a", "project-b"}


def test_shared_account_evidence_persists_independently_per_opportunity(tmp_path: Path):
    path = tmp_path / "observations.json"
    store = ObservationStore(path)
    shared = {
        "candidate_name": "Dr Example",
        "institution": "IIT Example",
        "dimension": "researcher_identity",
        "status": "supported",
        "summary": "Identifies the researcher at the institution",
        "source_id": "faculty-page-v1",
        "source_url": "https://example.org/faculty",
        "source_route": "direct_public_source",
        "retrieved_at": "2026-01-01T00:00:00+00:00",
        "quote": "Dr Example leads the materials research group.",
    }

    first = store.record(**shared, opportunity_id="project-a")
    second = store.record(**shared, opportunity_id="project-b")
    duplicate = store.record(**shared, opportunity_id="project-b")

    assert first["status"] == "recorded"
    assert second["status"] == "recorded"
    assert duplicate["status"] == "already_recorded"
    restored = ObservationStore(path)
    project_a_evidence = restored.by_opportunity["project-a"]["observations"]
    project_b_evidence = restored.by_opportunity["project-b"]["observations"]
    assert len(project_a_evidence) == len(project_b_evidence) == 1
    assert project_a_evidence[0]["opportunity_id"] == "project-a"
    assert project_b_evidence[0]["opportunity_id"] == "project-b"
    assert project_a_evidence[0]["source_id"] == project_b_evidence[0]["source_id"]
    assert project_a_evidence[0]["quote"] == project_b_evidence[0]["quote"]


def test_opportunity_id_cannot_be_reused_for_another_researcher(tmp_path: Path):
    store = ObservationStore(tmp_path / "observations.json")
    common = {
        "institution": "IIT Example",
        "dimension": "funding",
        "status": "supported",
        "summary": "Project award",
        "source_id": "award-1",
        "source_url": "https://example.org/award",
        "source_route": "direct_public_source",
        "retrieved_at": "2026-01-01T00:00:00+00:00",
        "quote": "Awarded for Project A.",
    }
    store.record(**common, candidate_name="Dr A", opportunity_id="project-a")
    conflict = store.record(**common, candidate_name="Dr B", opportunity_id="project-a")
    assert conflict["status"] == "opportunity_identity_conflict"
    assert store.by_opportunity["project-a"]["candidate_key"] == "dr_a_iit_example"
    assert "dr_b_iit_example" not in store.candidates


def test_historical_date_parser_ignores_event_dates_in_prose():
    gateway = ScientraRetrievalGateway.__new__(ScientraRetrievalGateway)
    gateway.before_date = "2026-04-30"
    assert gateway._allows_date("2026-04-15") is True
    assert gateway._allows_date("2026-05-01") is False
    assert gateway._allows_date("2026-04-15")  # April recruitment source
    assert not gateway._allows_date("Recruitment published 2026-04-15; project ends in 2031")
    assert not gateway._allows_date("Awarded 2026-01-15")  # Prose event dates are not source metadata.
    assert not gateway._allows_date("2026-12-03")
    assert not gateway._allows_date("undated lab page mentions equipment")
    assert not gateway._allows_date("planned experiments in 2030")
    assert gateway._allows_date("2026-04-20")  # one structured date among multiple prose dates
    assert not gateway._allows_date("2026-09-01")  # future tender publication date
    assert not gateway._allows_date("historical cached content retrieved 2026-07-01")
    assert not gateway._allows_date("2026-13-40")
    assert _archive_snapshot_date(
        "https://web.archive.org/web/20260420120000id_/https://example.org/lab"
    ) == "2026-04-20"
    assert _archive_snapshot_date(
        "https://web.archive.org/web/20260420id_/https://example.org/lab"
    ) == "2026-04-20"


def test_historical_gate_mandatory_temporal_cases():
    cutoff = "2026-04-30"
    # 1. April recruitment is available by cutoff; project end is an event date.
    assert historical_evidence_status(
        cutoff=cutoff,
        public_availability_date="2026-04-20",
        snapshot_date="2026-04-20",
        snapshot_verified=True,
        event_date="2031-12-31",
    ) == "admissible"


    # 2. December page is post-cutoff even if it describes a January award.
    assert historical_evidence_status(
        cutoff=cutoff,
        public_availability_date="2026-12-03",
        snapshot_date="2026-12-03",
        snapshot_verified=True,
        event_date="2026-01-15",
    ) == "quarantine_snapshot_after_cutoff"
    # 3. Undated current page is quarantined, so later-installed equipment cannot leak.
    assert historical_evidence_status(
        cutoff=cutoff,
        public_availability_date=None,
        snapshot_date=None,
        snapshot_verified=False,
        event_date="2025-01-01",
    ).startswith("quarantine")
    # 4. A pre-cutoff paper with a later-updated affiliation is unsafe without a pre-cutoff snapshot.
    assert historical_evidence_status(
        cutoff=cutoff,
        public_availability_date="2025-09-01",
        snapshot_date="2026-06-01",
        snapshot_verified=True,
    ) == "quarantine_snapshot_after_cutoff"
    # 5. Future experiments described by a historical source remain admissible.
    assert historical_evidence_status(
        cutoff=cutoff,
        public_availability_date="2026-02-10",
        snapshot_date="2026-02-10",
        snapshot_verified=True,
        event_date="2028-01-01",
    ) == "admissible"
    # 6. Use structured availability metadata, not later dates in a search excerpt.
    assert historical_evidence_status(
        cutoff=cutoff,
        public_availability_date="2026-04-20",
        snapshot_date="2026-04-20",
        snapshot_verified=True,
        event_date="2031-01-01",
    ) == "admissible"
    # 7. A future tender publication is excluded.
    assert historical_evidence_status(
        cutoff=cutoff,
        public_availability_date="2026-09-01",
        snapshot_date="2026-09-01",
        snapshot_verified=True,
    ) == "quarantine_snapshot_after_cutoff"
    # 8. A cache retrieved later is safe only when its archived content snapshot is pre-cutoff.
    assert historical_evidence_status(
        cutoff=cutoff,
        public_availability_date="2026-03-12",
        snapshot_date="2026-03-12",
        snapshot_verified=True,
        retrieval_date="2026-12-03T08:00:00+00:00",
    ) == "admissible"

    # Independently verified, content-hash-bound primary-source availability needs no archive snapshot.
    proof = {
        "proof_type": "independent_public_availability_record",
        "proof_url": "https://institution.example/archive-index",
        "proof_sha256": "a" * 64,
        "proof_quote": "Notice published on 2026-04-20",
        "verified_by": "independent-reviewer",
        "verified_at": "2026-12-03T10:00:00+00:00",
    }
    assert historical_evidence_status(
        cutoff=cutoff,
        public_availability_date="2026-04-20",
        snapshot_date=None,
        snapshot_verified=False,
        public_availability_verified=True,
        availability_proof=proof,
        event_date="2031-12-31",
    ) == "admissible"
    assert historical_evidence_status(
        cutoff=cutoff,
        public_availability_date="2026-04-20",
        snapshot_date=None,
        snapshot_verified=False,
        public_availability_verified=True,
        availability_proof={**proof, "proof_quote": ""},
    ) == "quarantine_availability_proof_incomplete"
    assert historical_evidence_status(
        cutoff=cutoff,
        public_availability_date="2026-13-40",
        snapshot_date=None,
        snapshot_verified=False,
        public_availability_verified=True,
        availability_proof=proof,
    ) == "quarantine_invalid_public_availability_date"


def test_dossier_preserves_availability_snapshot_and_retrieval_dates():
    seed = _seed("temporal-opportunity", "MBE experiment")
    profile = ProductCapabilityProfile(
        product_key="prevac_mbe",
        manufacturer="PREVAC",
        product_family="MBE",
    )
    validation = parse_validation_report(
        candidate_key="candidate",
        name="Dr Example",
        institution="IIT Example",
        product_key="prevac_mbe",
        raw={},
    )
    dossier = _build_dossier(
        seed=seed,
        profile=profile,
        inv_json={},
        inv_text="",
        val_report=validation,
        observations_list=[
            {
                "source_id": "s1",
                "opportunity_id": seed.opportunity_id,
                "source_url": "https://example.org/recruitment",
                "source_date": "2026-03-10",
                "event_date": "2031-12-31",
                "public_availability_date": "2026-03-10",
                "snapshot_date": "2026-03-10",
                "snapshot_verified": True,
                "public_availability_verified": True,
                "retrieved_at": "2026-12-03T08:00:00+00:00",
                "quote": "Recruitment for a project ending in 2031.",
                "source_route": "direct_public_source",
            }
        ],
        decisions=[],
        sources={},
    )
    evidence = dossier.temporal_evidence[0]
    assert evidence.document_date == "2026-03-10"
    assert evidence.event_date == "2031-12-31"
    assert evidence.public_availability_date == "2026-03-10"
    assert evidence.public_availability_verified is True
    assert evidence.historical_snapshot_date == "2026-03-10"
    assert evidence.historical_snapshot_verified is True
    assert evidence.retrieval_date == "2026-12-03T08:00:00+00:00"


def test_dossier_relocation_requires_opportunity_scoped_source_quote():
    seed = _seed("relocation-opportunity", "Photovoltaic thin-film lab setup")
    profile = ProductCapabilityProfile(
        product_key="korvus",
        manufacturer="Korvus Technology",
        product_family="HEX platform deposition systems",
    )
    validation = parse_validation_report(
        candidate_key="candidate",
        name="Dr Example",
        institution="IIT Dharwad",
        product_key="korvus",
        raw={},
    )
    source_text = "Dr Example moved from IIT Bhilai to IIT Dharwad in March 2023."
    quote = "moved from IIT Bhilai to IIT Dharwad in March 2023"
    base = {
        "seed": seed,
        "profile": profile,
        "inv_json": {"relocation_detected": True, "previous_institution": "IIT Bhilai"},
        "inv_text": "",
        "val_report": validation,
        "decisions": [],
        "sources": {"s-relocation": {"text": source_text, "url": "https://example.org/faculty"}},
    }

    unsupported = _build_dossier(
        **base,
        observations_list=[],
    )
    assert unsupported.relocation_detected is False
    assert unsupported.previous_institution == ""

    supported = _build_dossier(
        **base,
        observations_list=[
            {
                "dimension": "relocation",
                "status": "supported",
                "source_id": "s-relocation",
                "quote": quote,
                "summary": "Current appointment follows move from IIT Bhilai.",
                "opportunity_id": seed.opportunity_id,
                "source_url": "https://example.org/faculty",
            }
        ],
    )
    assert supported.relocation_detected is True
    assert supported.previous_institution == "IIT Bhilai"

    mismatched = _build_dossier(
        **{**base, "inv_json": {"relocation_detected": True, "previous_institution": "IIT Bombay"}},
        observations_list=[
            {
                "dimension": "relocation",
                "status": "supported",
                "source_id": "s-relocation",
                "quote": quote,
                "summary": "Current appointment follows move from IIT Bhilai.",
                "opportunity_id": seed.opportunity_id,
            }
        ],
    )
    assert mismatched.relocation_detected is True
    assert mismatched.previous_institution == ""

    cross_opportunity = _build_dossier(
        **base,
        observations_list=[
            {
                "dimension": "relocation",
                "status": "supported",
                "source_id": "s-relocation",
                "quote": quote,
                "summary": "Current appointment follows move from IIT Bhilai.",
                "opportunity_id": "another-project-for-same-researcher",
            }
        ],
    )
    assert cross_opportunity.relocation_detected is False
    assert cross_opportunity.previous_institution == ""


def test_bounded_process_terminates_timed_out_validator_group():
    rc, timed_out, elapsed = run_bounded_process(
        [sys.executable, "-c", "import time; time.sleep(5)"],
        timeout_s=0.05,
    )
    assert timed_out is True
    assert rc is not None
    assert elapsed < 2.5


def test_validator_timeout_is_reported_with_unknown_usage(tmp_path: Path, monkeypatch):
    import app.research_harness.canonical_pipeline as pipeline

    monkeypatch.setattr(pipeline, "run_bounded_process", lambda *args, **kwargs: (None, True, 2.0))
    result = _run_validator_subprocess(
        validation_args={"out_dir": tmp_path, "candidate_key": "candidate"},
        out_dir=tmp_path,
        opportunity_id="op-1",
        timeout_s=1,
    )
    assert result["process_status"] == "timeout"
    assert result["cancelled_calls"] == 1
    assert result["unknown_usage_calls"] == 1
    assert result["failed_calls"] == 1


def test_incomplete_validator_cannot_create_a_positive_commercial_disposition():
    report = _incomplete_validation_report(
        candidate_key="candidate",
        name="Dr Example",
        institution="IIT Example",
        product_key="prevac_mbe",
        reason="validator timeout",
    )
    assert report.assessment_status == "incomplete"
    assert report.commercial_disposition == "hold"
    assert report.buying_potential_score is None
    assert report.failure_reason == "validator timeout"


def test_three_publications_keep_dois_attribution_and_passages_in_compact_context():
    publications = [
        {
            "doi": f"10.1000/paper-{i}",
            "title": f"MBE study {i}",
            "verified_author": "Dr Example",
            "verified_affiliation": "IIT Example",
            "author_attribution_verified": True,
            "publication_year": 2025,
            "content_scope": "full_text",
            "materials": ["MoTe2"],
            "existing_methods_instruments": ["molecular beam epitaxy"],
            "pain_points": [{"description": "Growth window is narrow.", "verbatim_passage": "The growth window was narrow."}],
        }
        for i in range(1, 4)
    ]
    seed = _seed("three-papers", "MBE study")
    seed = seed.model_copy(update={"relevant_publications": publications + [publications[0]]})
    merged = _publication_records(seed)
    context = json.loads(_publication_evidence_context(merged))
    assert len(merged) == 3
    assert [item["doi"] for item in context] == [item["doi"] for item in publications]
    assert all(item["verified_author"] == "Dr Example" for item in context)
    assert all(item["supporting_passages"] == ["The growth window was narrow."] for item in context)
    assert len(_publication_evidence_context(merged)) <= 2400


def test_publication_context_excludes_unverified_or_mismatched_attribution():
    valid = {
        "doi": "10.1000/verified",
        "title": "Verified experimental paper",
        "verified_author": "Dr Example",
        "verified_affiliation": "IIT Example",
        "author_attribution_verified": True,
    }
    unverified = {
        **valid,
        "doi": "10.1000/unverified",
        "author_attribution_verified": False,
    }
    wrong_author = {**valid, "doi": "10.1000/wrong-author", "verified_author": "Other Researcher"}
    wrong_institution = {**valid, "doi": "10.1000/wrong-institution", "verified_affiliation": "Other Institute"}
    seed = _seed("verified-papers", "Relevant publications")
    seed = seed.model_copy(update={"relevant_publications": [valid, unverified, wrong_author, wrong_institution]})

    records = _publication_records(seed)

    assert [record["doi"] for record in records] == ["10.1000/verified"]


def test_planner_follow_up_direction_uses_observed_tool_result(tmp_path: Path):
    calls: list[str] = []
    api_progress_paths: list[str] = []

    class FakeAgent:
        def __init__(self, **kwargs):
            self.enabled_toolsets = kwargs["enabled_toolsets"]

        def run_conversation(self, prompt: str):
            calls.append(prompt)
            progress_path = getattr(self, "_scientra_progress_path", None)
            if progress_path:
                api_progress_paths.append(str(progress_path))
            if "central Scientra research planner" in prompt:
                if "No research results yet" in prompt:
                    return {
                        "final_response": (
                            '{"next_strategy":"emerging_demand_first","objective":"Find emerging experimental demand",'
                            '"rationale":"Start with current demand signals.","continue":true}'
                        )
                    }
                if "recruitment result" in prompt:
                    return {
                        "final_response": (
                            '{"next_strategy":"funding_first","objective":"Trace the funded programme behind the recruited experimental team",'
                            '"rationale":"The recruitment search returned a funded experimental programme.","continue":true}'
                        ),
                        "api_calls": 1,
                        "total_tokens": 10,
                    }
                return {"final_response": '{"next_strategy":"STOP","continue":false,"rationale":"No further direction."}'}
            if "Strategy B" in prompt:
                return {
                    "final_response": '[{"researcher_name":"Dr A","institution":"IIT Example","project_or_programme":"Funded quantum programme","initial_signal":"Recruitment for funded MBE project","seed_urls":[],"source_date":"2026-01-01"}]',
                    "messages": [{"role": "tool", "content": "recruitment result: funded MBE programme"}],
                    "api_calls": 1,
                    "total_tokens": 10,
                }
            return {
                "final_response": '[{"researcher_name":"Dr B","institution":"IIT Example","project_or_programme":"National Quantum Mission","initial_signal":"Grant award","seed_urls":[],"source_date":"2026-01-02"}]',
                "messages": [{"role": "tool", "content": "funding result: award for experimental programme"}],
                "api_calls": 1,
                "total_tokens": 10,
            }

    class Gateway:
        before_date = None
        stats = {}

        @staticmethod
        def _allows_date(value):
            return True

        @staticmethod
        def _log_excluded(**kwargs):
            raise AssertionError(kwargs)

    gateway = Gateway()
    gateway.progress_path = tmp_path / "planner.progress.json"

    result = run_adaptive_planner(
        profile=ProductCapabilityProfile(
            product_key="test", manufacturer="PREVAC", product_family="MBE"
        ),
        gateway=gateway,
        AIAgent=FakeAgent,
        endpoint="unused",
        api_key="unused",
        model="unused",
        strategies=("emerging_demand_first", "funding_first", "researcher_first"),
        target_min_seeds=2,
    )
    assert result.strategies_executed == ["emerging_demand_first", "funding_first"]
    follow_up = next(
        row for row in result.decision_trace
        if row["phase"] == "planning" and row["decision"] == "funding_first"
    )
    assert "recruitment result" in follow_up["observation"]
    assert "Trace the funded programme" in calls[3]
    checkpoint = json.loads((tmp_path / "planner_trace.json").read_text(encoding="utf-8"))
    assert checkpoint["status"] == "completed"
    assert checkpoint["phase"] == "finished"
    assert checkpoint["strategies_executed"] == ["emerging_demand_first", "funding_first"]
    assert len(api_progress_paths) == 5
    assert len(set(api_progress_paths)) == len(api_progress_paths)
    assert all(".decision.json" in path or ".strategy.json" in path for path in api_progress_paths)


def test_interrupted_screen_is_retried_not_assumed_pass(tmp_path: Path, monkeypatch):
    import app.research_harness.canonical_pipeline as pipeline

    class ExitedWorker:
        pid = 111

        def poll(self):
            return 1

    monkeypatch.setattr(pipeline.subprocess, "Popen", lambda *args, **kwargs: ExitedWorker())
    out_dir = tmp_path / "run"
    tasks = TaskStore(out_dir / "tasks.json")
    tasks.ensure_task("op-1", "Dr Example", "IIT Example")
    tasks.mark_running("op-1", stage="screen")
    profile = ProductCapabilityProfile(
        product_key="test", manufacturer="Maker", product_family="System"
    )
    results = _run_subprocess_workers(
        seeds=[_seed("op-1", "Experimental thin-film programme")],
        stage="screen",
        profile=profile,
        out_dir=out_dir,
        tasks=tasks,
        ledger=ResourceLedger(out_dir / "resource_ledger.json"),
        before_date=None,
        max_workers=1,
        max_iters=1,
        timeout_s=10,
    )
    assert results["op-1"]["verdict"] == "uncertain"
    saved = TaskStore(out_dir / "tasks.json").ensure_task("op-1", "Dr Example", "IIT Example")
    assert saved["stage_status"]["screen"] == "incomplete"


def test_worker_timeout_ledger_recovers_gateway_stats_from_progress(tmp_path: Path, monkeypatch):
    import app.research_harness.canonical_pipeline as pipeline

    class TimedOutWorker:
        pid = 222

        def poll(self):
            return None

        def terminate(self):
            pass

        def wait(self, timeout=None):
            return 0

    def launch(args, **kwargs):
        spec = json.loads(Path(args[-1]).read_text(encoding="utf-8"))
        Path(spec["progress_path"]).write_text(
            json.dumps({
                "api_calls": 3,
                "total_tokens": 90,
                "prompt_tokens": 70,
                "completion_tokens": 20,
                "gateway_stats": {
                    "parallel_search_calls": 1,
                    "parallel_search_failures": 1,
                    "exa_search_calls": 2,
                    "exa_search_failures": 2,
                    "openalex_search_calls": 1,
                    "openalex_failures": 0,
                    "archive_lookup_calls": 3,
                    "archive_lookup_failures": 1,
                    "direct_fetch_calls": 1,
                    "direct_fetch_failures": 1,
                    "rate_limit_errors": 1,
                },
            }),
            encoding="utf-8",
        )
        return TimedOutWorker()

    monkeypatch.setattr(pipeline.subprocess, "Popen", launch)
    monkeypatch.setattr(pipeline.os, "killpg", lambda *args, **kwargs: (_ for _ in ()).throw(ProcessLookupError()))
    out_dir = tmp_path / "run"
    ledger = ResourceLedger(out_dir / "resource_ledger.json")
    _run_subprocess_workers(
        seeds=[_seed("op-1", "Funded MBE experimental project")],
        stage="investigate",
        profile=ProductCapabilityProfile(product_key="test", manufacturer="Maker", product_family="System"),
        out_dir=out_dir,
        tasks=TaskStore(out_dir / "tasks.json"),
        ledger=ledger,
        before_date=None,
        max_workers=1,
        max_iters=1,
        timeout_s=-1,
    )
    totals = ledger.data["totals"]
    assert totals["parallel_search_failures"] == 1
    assert totals["exa_search_failures"] == 2
    assert totals["direct_fetch_failures"] == 1
    assert totals["archive_lookup_calls"] == 3
    assert totals["archive_lookup_failures"] == 1
    assert totals["failed_calls"] == 5
    assert totals["total_tokens"] == 90


def test_completed_investigation_result_is_reloaded_on_resume(tmp_path: Path, monkeypatch):
    import app.research_harness.canonical_pipeline as pipeline

    class UnexpectedWorker:
        def __init__(self, *args, **kwargs):
            raise AssertionError("completed stage should be recovered without a subprocess")

    monkeypatch.setattr(pipeline.subprocess, "Popen", UnexpectedWorker)
    out_dir = tmp_path / "run"
    worker_dir = out_dir / "workers"
    worker_dir.mkdir(parents=True)
    tasks = TaskStore(out_dir / "tasks.json")
    tasks.ensure_task("op-1", "Dr Example", "IIT Example")
    tasks.mark_running("op-1", stage="investigate")
    tasks.mark_finished(
        "op-1", status="completed", api_calls=2, total_tokens=50,
        prompt_tokens=40, completion_tokens=10, elapsed_s=3,
    )
    result_path = worker_dir / "op-1.investigate.result.json"
    result_path.write_text(
        json.dumps({"completed": True, "final_response": '{"research_programme":"Recovered programme"}'}),
        encoding="utf-8",
    )
    result = _run_subprocess_workers(
        seeds=[_seed("op-1", "Funded MBE programme")],
        stage="investigate",
        profile=ProductCapabilityProfile(
            product_key="test", manufacturer="Maker", product_family="System"
        ),
        out_dir=out_dir,
        tasks=tasks,
        ledger=ResourceLedger(out_dir / "resource_ledger.json"),
        before_date=None,
        max_workers=1,
        max_iters=1,
        timeout_s=10,
    )
    assert result["op-1"]["resumed"] is True
    assert "Recovered programme" in result["op-1"]["final_response"]


def test_valid_screen_contract_is_recovered_without_repeating_provider_calls(tmp_path: Path, monkeypatch):
    import app.research_harness.canonical_pipeline as pipeline

    def unexpected_worker(*args, **kwargs):
        raise AssertionError("recoverable screen output must not launch another provider session")

    monkeypatch.setattr(pipeline.subprocess, "Popen", unexpected_worker)
    out_dir = tmp_path / "run"
    worker_dir = out_dir / "workers"
    worker_dir.mkdir(parents=True)
    task_store = TaskStore(out_dir / "tasks.json")
    task_store.ensure_task("op-1", "Dr Example", "IIT Example")
    task_store.mark_running("op-1", stage="screen")
    task_store.mark_finished(
        "op-1", status="incomplete", api_calls=4, total_tokens=100,
        prompt_tokens=80, completion_tokens=20, elapsed_s=5, stage="screen",
    )
    result_path = worker_dir / "op-1.screen.result.json"
    result_path.write_text(
        json.dumps({
            "completed": False,
            "error": None,
            "api_calls": 4,
            "total_tokens": 100,
            "prompt_tokens": 80,
            "completion_tokens": 20,
            "final_response": '{"verdict":"pass","reason":"Verified papers show a plausible experimental fit."}',
        }),
        encoding="utf-8",
    )
    ledger = ResourceLedger(out_dir / "resource_ledger.json")
    ledger.record(stage="waterfall_screen", metrics={"model_calls": 4, "total_tokens": 100})

    result = _run_subprocess_workers(
        seeds=[_seed("op-1", "Supplied scientific evidence")],
        stage="screen",
        profile=ProductCapabilityProfile(product_key="test", manufacturer="Maker", product_family="System"),
        out_dir=out_dir,
        tasks=task_store,
        ledger=ledger,
        before_date=None,
        max_workers=1,
        max_iters=4,
        timeout_s=10,
    )

    recovered_task = TaskStore(out_dir / "tasks.json").ensure_task("op-1", "Dr Example", "IIT Example")
    assert result["op-1"]["resumed"] is True
    assert result["op-1"]["screen_status"] == "completed"
    assert recovered_task["stage_status"]["screen"] == "completed"
    assert recovered_task["total_tokens"] == 100
    assert ledger.data["totals"]["total_tokens"] == 100
    assert ledger.data["totals"]["model_calls"] == 4


def test_product_profile_usage_is_recorded_once_and_cache_reuse_is_not_charged(tmp_path: Path, monkeypatch):
    import app.research_harness.product_profile as profiles

    brochure = tmp_path / "brochure.html"
    brochure.write_text("PREVAC MBE technical brochure", encoding="utf-8")
    monkeypatch.setattr(
        profiles,
        "extract_document",
        lambda *args, **kwargs: type("Doc", (), {"pages": [type("Page", (), {"text": "PREVAC MBE technical systems"})()]})(),
    )

    class Agent:
        def __init__(self, **kwargs):
            pass

        def run_conversation(self, prompt):
            return {
                "final_response": "{}",
                "api_calls": 1,
                "prompt_tokens": 120,
                "completion_tokens": 30,
                "total_tokens": 150,
            }

    monkeypatch.setattr(profiles, "_BROCHURE_EXTRACT_PROMPT", "{brochure_text}")
    monkeypatch.setattr("app.research_harness.hermes_runner._init_hermes", lambda: (Agent, None))
    monkeypatch.setattr("app.research_harness.hermes_runner._load_env", lambda path: {
        "VALIDATION_JUDGE_FOUNDRY_ENDPOINT": "https://example.invalid",
        "VALIDATION_JUDGE_FOUNDRY_API_KEY": "test-key",
        "VALIDATION_JUDGE_FOUNDRY_MODEL": "test-model",
    })
    cache = tmp_path / "cache"
    extracted = profiles.build_product_profile_from_brochure(
        brochure, product_key="prevac_mbe", cache_dir=cache, use_llm=True
    )
    assert extracted.extraction_usage_status == "reported"
    assert extracted.extraction_usage["total_tokens"] == 150
    reused = profiles.build_product_profile_from_brochure(
        brochure, product_key="prevac_mbe", cache_dir=cache, use_llm=True
    )
    assert reused.extraction_usage_status == "cached_reused"


def test_provider_failure_categories_do_not_include_response_text():
    assert _safe_failure_class(RuntimeError("HTTP 429: private response body")) == "rate_limited"
    assert _safe_failure_class(RuntimeError("HTTP Error 503: service detail")) == "http_503"
    assert _safe_failure_class(RuntimeError("HTTP 402: payment required")) == "payment_required"
    assert _safe_failure_class(RuntimeError("request failed: connection reset")) == "transport_error"
    assert _safe_failure_class(RuntimeError("MCP response contained no text content")) == "protocol_error"
    assert _safe_failure_class(RuntimeError("opaque failure")) == "provider_runtime_error"

    class CodedProviderError(RuntimeError):
        code = "authentication_error"

    assert _safe_failure_class(CodedProviderError("private details")) == "authentication_error"
