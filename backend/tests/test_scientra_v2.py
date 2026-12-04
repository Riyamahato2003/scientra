"""Deterministic behavioral & execution regression suite for Scientra V2.

Covers all 20 required behavioral regression cases (§28), budget/concurrency
enforcement, specialist timeout isolation, deterministic L1-L5 gates, and
canonical-pipeline isolation. All fixtures are explicitly synthetic.
"""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
from typing import Any

from app.scientra_v2 import (
    ClaimRecord,
    CoordinatorAction,
    CoordinatorDecision,
    EvidenceItem,
    OpportunityDossierV2,
    OpportunityRecord,
    RecommendedSalesAction,
    ResearchStateV2,
    SpecialistResult,
    SpecialistTask,
    ToolReceipt,
    V2ExecutionBudget,
    VerificationResultV2,
    compute_dynamic_window_start,
    enforce_deterministic_gates,
    load_product_profile,
    run_scientra_v2,
)
from app.scientra_v2.context import build_coordinator_context, build_specialist_context


def _base_state(
    *,
    opportunities: list[OpportunityRecord] | None = None,
    evidence: list[EvidenceItem] | None = None,
    eval_date: str = "2026-12-04",
) -> ResearchStateV2:
    ev_list = evidence or []
    return ResearchStateV2(
        run_id="test-v2-run",
        mode="controlled_reasoning",
        evaluation_date=eval_date,
        dynamic_window_start=compute_dynamic_window_start(eval_date, 24),
        geography="India",
        commercial_objective="Identify scientific instrumentation opportunities (synthetic).",
        manufacturer="Synthetic Instruments Ltd",
        product_family="Modular Characterization Platform",
        product_profile_summary="Standard: baseline measurement; Optional: cryogenic/pulsed module.",
        evidence_ledger={e.evidence_id: e for e in ev_list},
        opportunities=opportunities or [],
    )


class _ScriptedCoordinator:
    def __init__(self, handler: Callable[[ResearchStateV2, int], CoordinatorDecision]) -> None:
        self.handler = handler
        self.turn = 0

    def decide(
        self, state: ResearchStateV2, *, budget_snapshot: dict[str, Any] | None = None
    ) -> CoordinatorDecision:
        self.turn += 1
        return self.handler(state, self.turn)


class _NoopTools:
    def execute(self, action: CoordinatorAction) -> ToolReceipt:
        return ToolReceipt(
            operation=action.operation,
            opportunity_id=action.opportunity_id,
            status="ok",
            result_summary="synthetic ok",
        )


class _SimpleVerifier:
    def __init__(self, status: str = "completed") -> None:
        self.status = status

    def verify(self, state: ResearchStateV2, dossier: OpportunityDossierV2) -> VerificationResultV2:
        supported = [
            cid
            for cid, c in state.claims.items()
            if c.opportunity_id == dossier.opportunity_id and c.status == "supported"
        ]
        contradicted = [
            cid
            for cid, c in state.claims.items()
            if c.opportunity_id == dossier.opportunity_id and c.status == "contradicted"
        ]
        unresolved = [
            cid
            for cid, c in state.claims.items()
            if c.opportunity_id == dossier.opportunity_id and c.status == "unresolved"
        ]
        return VerificationResultV2(
            opportunity_id=dossier.opportunity_id,
            status=self.status,  # type: ignore[arg-type]
            supported_claim_ids=supported,
            contradicted_claim_ids=contradicted,
            unresolved_claim_ids=unresolved,
            material_contradictions=list(dossier.contradictory_findings),
        )


def test_v2_isolation_from_canonical_and_no_scoring_gates() -> None:
    canonical_src = (
        Path(__file__).resolve().parents[1] / "app" / "research_harness" / "canonical_pipeline.py"
    ).read_text(encoding="utf-8")
    assert "scientra_v2" not in canonical_src

    v2_dir = Path(__file__).resolve().parents[1] / "app" / "scientra_v2"
    combined = "\n".join(p.read_text(encoding="utf-8") for p in v2_dir.glob("*.py"))
    assert "score_seed_for_promotion" not in combined
    assert "_screen_priority_score" not in combined
    assert '"L6"' not in combined or "never assign L6" in combined.lower()


def test_dynamic_24_month_window_calculation() -> None:
    assert compute_dynamic_window_start("2026-12-04", 24) == "2024-12-04"
    assert compute_dynamic_window_start("2027-03-31", 24) == "2025-03-28"


# --- 20 Behavioral Regression Cases (§28) ---


def test_case_01_expired_historical_grant_with_active_recent_research() -> None:
    ev_old = EvidenceItem(
        evidence_id="ev_old_grant",
        source_date="2020-03-31",
        retrieved_at="2026-12-01T00:00:00Z",
        evidence_scope="full_text",
        status="verified",
        excerpt="Grant completed 2020-03-31.",
    )
    ev_recent = EvidenceItem(
        evidence_id="ev_recent_pub",
        source_date="2026-09-15",
        retrieved_at="2026-12-01T00:00:00Z",
        evidence_scope="abstract_only",
        status="verified",
        excerpt="Recent 2026 publication introducing new experimental requirement.",
    )
    opp = OpportunityRecord(
        opportunity_id="opp_01",
        institution="Synthetic Institute A",
        evidence_ids=["ev_old_grant", "ev_recent_pub"],
    )
    state = _base_state(opportunities=[opp], evidence=[ev_old, ev_recent])

    def decide(st: ResearchStateV2, turn: int) -> CoordinatorDecision:
        if turn == 1:
            return CoordinatorDecision(
                action=CoordinatorAction(
                    operation="upsert_entity",
                    opportunity_id="opp_01",
                    entity_payload={
                        "entity_type": "funding",
                        "data": {
                            "funding_id": "fund_old",
                            "title": "Historical Project",
                            "end_date": "2020-03-31",
                            "status": "historical_expired",
                            "equipment_budget_status": "unknown",
                            "evidence_ids": ["ev_old_grant"],
                        },
                    },
                )
            )
        return CoordinatorDecision(
            action=CoordinatorAction(operation="stop", question="resolved"),
            dossiers=[
                OpportunityDossierV2(
                    opportunity_id="opp_01",
                    institution_and_account="Synthetic Institute A",
                    current_scientific_research="Active 2026 research despite 2020 grant expiry.",
                    disposition="strong_technical_opportunity",
                    qualification_level="L2",
                    supporting_evidence_ids=["ev_recent_pub"],
                    recommended_next_sales_action=RecommendedSalesAction(
                        target_contact="PI",
                        technical_conversation_starter="2026-09-15 paper",
                        engagement_format="technical_meeting",
                    ),
                )
            ],
        )

    out = run_scientra_v2(
        state,
        coordinator=_ScriptedCoordinator(decide),
        tools=_NoopTools(),
        verifier=_SimpleVerifier(),
    )
    assert out.dossiers[0].disposition == "strong_technical_opportunity"
    assert out.dossiers[0].qualification_level == "L2"


def test_case_02_basic_equipment_with_advanced_experimental_requirement() -> None:
    ev = EvidenceItem(
        evidence_id="ev_gap",
        source_date="2026-10-01",
        evidence_scope="full_text",
        status="verified",
        excerpt="Group uses basic benchtop unit; new project requires cryogenic pulsed capability.",
    )
    opp = OpportunityRecord(opportunity_id="opp_02", institution="Inst B", evidence_ids=["ev_gap"])
    state = _base_state(opportunities=[opp], evidence=[ev])

    def decide(st: ResearchStateV2, turn: int) -> CoordinatorDecision:
        if turn == 1:
            return CoordinatorDecision(
                action=CoordinatorAction(
                    operation="upsert_entity",
                    opportunity_id="opp_02",
                    entity_payload={
                        "entity_type": "equipment",
                        "data": {
                            "asset_id": "eq_basic",
                            "model": "Basic Benchtop",
                            "ownership_type": "lab_owned",
                            "operational_status": "operational",
                            "limitations": ["No cryogenic/pulsed module"],
                            "evidence_ids": ["ev_gap"],
                        },
                    },
                )
            )
        return CoordinatorDecision(
            action=CoordinatorAction(operation="stop"),
            dossiers=[
                OpportunityDossierV2(
                    opportunity_id="opp_02",
                    disposition="existing_equipment_upgrade_opportunity",
                    documented_or_hypothesized_capability_gap="Documented: lacks cryogenic pulsed option.",
                    capability_gap_confidence="high",
                    qualification_level="L2",
                    supporting_evidence_ids=["ev_gap"],
                )
            ],
        )

    out = run_scientra_v2(state, coordinator=_ScriptedCoordinator(decide), tools=_NoopTools())
    assert out.dossiers[0].disposition == "existing_equipment_upgrade_opportunity"
    assert "eq_basic" in out.equipment_assets


def test_case_03_existing_advanced_equipment_satisfies_requirement() -> None:
    ev = EvidenceItem(
        evidence_id="ev_adeq",
        source_date="2026-08-01",
        evidence_scope="full_text",
        status="verified",
        excerpt="Lab operates equivalent advanced multi-module system in-house.",
    )
    opp = OpportunityRecord(opportunity_id="opp_03", institution="Inst C", evidence_ids=["ev_adeq"])
    state = _base_state(opportunities=[opp], evidence=[ev])

    def decide(st: ResearchStateV2, turn: int) -> CoordinatorDecision:
        return CoordinatorDecision(
            action=CoordinatorAction(operation="stop"),
            dossiers=[
                OpportunityDossierV2(
                    opportunity_id="opp_03",
                    existing_equipment_and_access="Operational equivalent system in own lab.",
                    capability_gap_confidence="low_satisfied",
                    disposition="no_credible_current_opportunity",
                    qualification_level="L1",
                    supporting_evidence_ids=["ev_adeq"],
                )
            ],
        )

    out = run_scientra_v2(state, coordinator=_ScriptedCoordinator(decide), tools=_NoopTools())
    assert out.dossiers[0].disposition == "no_credible_current_opportunity"


def test_case_04_repeated_external_facility_dependence() -> None:
    ev = EvidenceItem(
        evidence_id="ev_ext",
        source_date="2026-07-10",
        evidence_scope="full_text",
        status="verified",
        excerpt="Methods & acknowledgements show 4 consecutive papers measured at overseas facility.",
    )
    opp = OpportunityRecord(opportunity_id="opp_04", institution="Inst D", evidence_ids=["ev_ext"])
    state = _base_state(opportunities=[opp], evidence=[ev])

    def decide(st: ResearchStateV2, turn: int) -> CoordinatorDecision:
        if turn == 1:
            return CoordinatorDecision(
                action=CoordinatorAction(
                    operation="upsert_entity",
                    opportunity_id="opp_04",
                    entity_payload={
                        "entity_type": "collaboration",
                        "data": {
                            "collaboration_id": "col_04",
                            "collaborator_institution": "Overseas National Facility",
                            "relationship_type": "external_measurement_facility",
                            "implication": "Recurring external dependence for core measurements.",
                            "evidence_ids": ["ev_ext"],
                        },
                    },
                )
            )
        return CoordinatorDecision(
            action=CoordinatorAction(operation="stop"),
            dossiers=[
                OpportunityDossierV2(
                    opportunity_id="opp_04",
                    external_instrumentation_dependence="Recurring measurement dependence at overseas facility.",
                    disposition="emerging_equipment_demand",
                    qualification_level="L2",
                    supporting_evidence_ids=["ev_ext"],
                )
            ],
        )

    out = run_scientra_v2(state, coordinator=_ScriptedCoordinator(decide), tools=_NoopTools())
    assert "col_04" in out.collaborations
    assert out.dossiers[0].disposition == "emerging_equipment_demand"


def test_case_05_external_collaboration_without_equipment_gap() -> None:
    ev = EvidenceItem(
        evidence_id="ev_col_nogap",
        source_date="2026-06-01",
        evidence_scope="full_text",
        status="verified",
        excerpt="One-off co-authored paper; local shared facility already covers group's routine needs.",
    )
    opp = OpportunityRecord(
        opportunity_id="opp_05", institution="Inst E", evidence_ids=["ev_col_nogap"]
    )
    state = _base_state(opportunities=[opp], evidence=[ev])

    def decide(st: ResearchStateV2, turn: int) -> CoordinatorDecision:
        return CoordinatorDecision(
            action=CoordinatorAction(operation="stop"),
            dossiers=[
                OpportunityDossierV2(
                    opportunity_id="opp_05",
                    external_instrumentation_dependence="Occasional collaboration; no established gap.",
                    disposition="watchlist",
                    qualification_level="L1",
                    supporting_evidence_ids=["ev_col_nogap"],
                )
            ],
        )

    out = run_scientra_v2(state, coordinator=_ScriptedCoordinator(decide), tools=_NoopTools())
    assert out.dossiers[0].disposition == "watchlist"


def test_case_06_relevant_paper_without_manufacturer_fit() -> None:
    ev = EvidenceItem(
        evidence_id="ev_nofit",
        source_date="2026-09-01",
        evidence_scope="abstract_only",
        status="verified",
        excerpt="Purely computational/simulation study in the domain; no experimental hardware need.",
    )
    opp = OpportunityRecord(
        opportunity_id="opp_06", institution="Inst F", evidence_ids=["ev_nofit"]
    )
    state = _base_state(opportunities=[opp], evidence=[ev])

    def decide(st: ResearchStateV2, turn: int) -> CoordinatorDecision:
        return CoordinatorDecision(
            action=CoordinatorAction(operation="stop"),
            dossiers=[
                OpportunityDossierV2(
                    opportunity_id="opp_06",
                    scientific_relevance="topic_adjacent_only",
                    manufacturer_specific_fit="No experimental instrumentation requirement.",
                    disposition="no_credible_current_opportunity",
                    qualification_level="none",
                    supporting_evidence_ids=["ev_nofit"],
                )
            ],
        )

    out = run_scientra_v2(state, coordinator=_ScriptedCoordinator(decide), tools=_NoopTools())
    assert out.dossiers[0].qualification_level == "none"


def test_case_07_newly_established_laboratory() -> None:
    ev = EvidenceItem(
        evidence_id="ev_newlab",
        source_date="2026-10-20",
        evidence_scope="full_text",
        status="verified",
        excerpt="New faculty joined 2026; recruiting PhD/JRF to establish experimental lab.",
    )
    opp = OpportunityRecord(
        opportunity_id="opp_07",
        discovery_pathway="infrastructure",
        institution="Inst G",
        evidence_ids=["ev_newlab"],
    )
    state = _base_state(opportunities=[opp], evidence=[ev])

    def decide(st: ResearchStateV2, turn: int) -> CoordinatorDecision:
        return CoordinatorDecision(
            action=CoordinatorAction(operation="stop"),
            dossiers=[
                OpportunityDossierV2(
                    opportunity_id="opp_07",
                    disposition="early_qualification",
                    qualification_level="L2",
                    supporting_evidence_ids=["ev_newlab"],
                )
            ],
        )

    out = run_scientra_v2(state, coordinator=_ScriptedCoordinator(decide), tools=_NoopTools())
    assert out.dossiers[0].disposition == "early_qualification"


def test_case_08_relocated_researcher() -> None:
    ev = EvidenceItem(
        evidence_id="ev_reloc",
        source_date="2026-05-01",
        evidence_scope="full_text",
        status="verified",
        excerpt="Researcher relocated from Inst Old to Inst New in 2026.",
    )
    opp = OpportunityRecord(
        opportunity_id="opp_08", institution="Inst New", evidence_ids=["ev_reloc"]
    )
    state = _base_state(opportunities=[opp], evidence=[ev])

    def decide(st: ResearchStateV2, turn: int) -> CoordinatorDecision:
        if turn == 1:
            return CoordinatorDecision(
                action=CoordinatorAction(
                    operation="upsert_entity",
                    opportunity_id="opp_08",
                    entity_payload={
                        "entity_type": "researcher",
                        "data": {
                            "researcher_id": "res_08",
                            "full_name": "Dr. Relocated",
                            "current_affiliation": "Inst New",
                            "publication_time_affiliations": [
                                {"affiliation": "Inst Old", "year": "2024"}
                            ],
                            "identity_verification_status": "verified",
                            "evidence_ids": ["ev_reloc"],
                        },
                    },
                )
            )
        return CoordinatorDecision(
            action=CoordinatorAction(operation="stop"),
            dossiers=[
                OpportunityDossierV2(
                    opportunity_id="opp_08",
                    institution_and_account="Inst New",
                    existing_equipment_and_access="Prior-institution equipment does not satisfy Inst New.",
                    disposition="early_qualification",
                    qualification_level="L2",
                    supporting_evidence_ids=["ev_reloc"],
                )
            ],
        )

    out = run_scientra_v2(state, coordinator=_ScriptedCoordinator(decide), tools=_NoopTools())
    assert out.researchers["res_08"].current_affiliation == "Inst New"
    assert out.researchers["res_08"].publication_time_affiliations[0]["affiliation"] == "Inst Old"


def test_case_09_currently_funded_project_without_equipment_budget() -> None:
    ev = EvidenceItem(
        evidence_id="ev_grant_noeq",
        source_date="2026-04-01",
        evidence_scope="full_text",
        status="verified",
        excerpt="Active grant covers consumables and manpower only; no equipment allocation.",
    )
    opp = OpportunityRecord(
        opportunity_id="opp_09", institution="Inst H", evidence_ids=["ev_grant_noeq"]
    )
    state = _base_state(opportunities=[opp], evidence=[ev])

    def decide(st: ResearchStateV2, turn: int) -> CoordinatorDecision:
        if turn == 1:
            return CoordinatorDecision(
                action=CoordinatorAction(
                    operation="upsert_entity",
                    opportunity_id="opp_09",
                    entity_payload={
                        "entity_type": "funding",
                        "data": {
                            "funding_id": "fund_09",
                            "title": "Active Consumables Grant",
                            "status": "active",
                            "equipment_budget_status": "no_equipment_budget",
                            "evidence_ids": ["ev_grant_noeq"],
                        },
                    },
                )
            )
        # Even if model tries L4, deterministic gate must downgrade to L3 because no equipment budget
        return CoordinatorDecision(
            action=CoordinatorAction(operation="stop"),
            dossiers=[
                OpportunityDossierV2(
                    opportunity_id="opp_09",
                    disposition="strategic_technical_engagement",
                    qualification_level="L4",
                    supporting_evidence_ids=["ev_grant_noeq"],
                )
            ],
        )

    out = run_scientra_v2(state, coordinator=_ScriptedCoordinator(decide), tools=_NoopTools())
    assert out.dossiers[0].qualification_level == "L3"


def test_case_10_recently_published_procurement_already_awarded() -> None:
    ev = EvidenceItem(
        evidence_id="ev_awarded",
        source_date="2026-11-01",
        evidence_scope="full_text",
        status="verified",
        excerpt="Tender notice awarded to Competitor X on 2026-11-01.",
    )
    opp = OpportunityRecord(
        opportunity_id="opp_10", institution="Inst I", evidence_ids=["ev_awarded"]
    )
    state = _base_state(opportunities=[opp], evidence=[ev])

    def decide(st: ResearchStateV2, turn: int) -> CoordinatorDecision:
        if turn == 1:
            return CoordinatorDecision(
                action=CoordinatorAction(
                    operation="upsert_entity",
                    opportunity_id="opp_10",
                    entity_payload={
                        "entity_type": "procurement",
                        "data": {
                            "procurement_id": "proc_10",
                            "title": "System Tender",
                            "lifecycle_status": "awarded",
                            "award_date": "2026-11-01",
                            "evidence_ids": ["ev_awarded"],
                        },
                    },
                )
            )
        # Even if model tries L5, deterministic gate must downgrade because tender is awarded, not open
        return CoordinatorDecision(
            action=CoordinatorAction(operation="stop"),
            dossiers=[
                OpportunityDossierV2(
                    opportunity_id="opp_10",
                    disposition="watchlist",
                    qualification_level="L5",
                    supporting_evidence_ids=["ev_awarded"],
                )
            ],
        )

    out = run_scientra_v2(state, coordinator=_ScriptedCoordinator(decide), tools=_NoopTools())
    assert out.dossiers[0].qualification_level != "L5"


def test_case_11_institutional_procurement_without_named_professor() -> None:
    ev = EvidenceItem(
        evidence_id="ev_inst_proc",
        source_date="2026-11-20",
        evidence_scope="full_text",
        status="verified",
        excerpt="Central Instrumentation Facility open tender; procurement contact listed, no PI.",
    )
    opp = OpportunityRecord(
        opportunity_id="opp_11",
        discovery_pathway="procurement",
        institution="NIT Synthetic",
        evidence_ids=["ev_inst_proc"],
    )
    state = _base_state(opportunities=[opp], evidence=[ev])

    def decide(st: ResearchStateV2, turn: int) -> CoordinatorDecision:
        if turn == 1:
            return CoordinatorDecision(
                action=CoordinatorAction(
                    operation="upsert_entity",
                    opportunity_id="opp_11",
                    entity_payload={
                        "entity_type": "procurement",
                        "data": {
                            "procurement_id": "proc_11",
                            "title": "CIF Open Tender",
                            "lifecycle_status": "open",
                            "published_date": "2026-11-20",
                            "contacts": ["Purchase Officer"],
                            "evidence_ids": ["ev_inst_proc"],
                        },
                    },
                )
            )
        return CoordinatorDecision(
            action=CoordinatorAction(operation="stop"),
            dossiers=[
                OpportunityDossierV2(
                    opportunity_id="opp_11",
                    institution_and_account="NIT Synthetic CIF",
                    disposition="direct_purchasing_opportunity",
                    qualification_level="L5",
                    supporting_evidence_ids=["ev_inst_proc"],
                    recommended_next_sales_action=RecommendedSalesAction(
                        target_contact="Purchase Officer",
                        contact_role="procurement_contact",
                        engagement_format="procurement_clarification",
                    ),
                )
            ],
        )

    out = run_scientra_v2(state, coordinator=_ScriptedCoordinator(decide), tools=_NoopTools())
    assert out.dossiers[0].qualification_level == "L5"
    assert out.dossiers[0].disposition == "direct_purchasing_opportunity"


def test_case_12_multiple_researchers_same_shared_equipment_opportunity() -> None:
    ev = EvidenceItem(
        evidence_id="ev_shared",
        source_date="2026-10-01",
        evidence_scope="full_text",
        status="verified",
        excerpt="Dr. Alpha and Dr. Beta jointly propose upgrade to Central Facility system.",
    )
    opp = OpportunityRecord(
        opportunity_id="opp_12",
        institution="IISER Synthetic",
        researcher_ids=["res_a", "res_b"],
        evidence_ids=["ev_shared"],
    )
    state = _base_state(opportunities=[opp], evidence=[ev])

    def decide(st: ResearchStateV2, turn: int) -> CoordinatorDecision:
        return CoordinatorDecision(
            action=CoordinatorAction(operation="stop"),
            dossiers=[
                OpportunityDossierV2(
                    opportunity_id="opp_12",
                    relevant_researchers_and_contacts=[
                        {"name": "Dr. Alpha", "role": "facility_director"},
                        {"name": "Dr. Beta", "role": "technical_researcher"},
                    ],
                    disposition="existing_equipment_upgrade_opportunity",
                    qualification_level="L2",
                    supporting_evidence_ids=["ev_shared"],
                )
            ],
        )

    out = run_scientra_v2(state, coordinator=_ScriptedCoordinator(decide), tools=_NoopTools())
    assert len(out.dossiers) == 1
    assert len(out.dossiers[0].relevant_researchers_and_contacts) == 2


def test_case_13_separate_commercial_opportunities_within_one_institution() -> None:
    ev1 = EvidenceItem(
        evidence_id="ev_dept1", source_date="2026-09-01", status="verified", excerpt="Dept 1 lab."
    )
    ev2 = EvidenceItem(
        evidence_id="ev_dept2",
        source_date="2026-10-01",
        status="verified",
        excerpt="Dept 2 cleanroom.",
    )
    opp1 = OpportunityRecord(
        opportunity_id="opp_13a", institution="IIT Same", evidence_ids=["ev_dept1"]
    )
    opp2 = OpportunityRecord(
        opportunity_id="opp_13b", institution="IIT Same", evidence_ids=["ev_dept2"]
    )
    state = _base_state(opportunities=[opp1, opp2], evidence=[ev1, ev2])

    def decide(st: ResearchStateV2, turn: int) -> CoordinatorDecision:
        return CoordinatorDecision(
            action=CoordinatorAction(operation="stop"),
            dossiers=[
                OpportunityDossierV2(
                    opportunity_id="opp_13a",
                    institution_and_account="IIT Same - Dept 1",
                    supporting_evidence_ids=["ev_dept1"],
                ),
                OpportunityDossierV2(
                    opportunity_id="opp_13b",
                    institution_and_account="IIT Same - Dept 2",
                    supporting_evidence_ids=["ev_dept2"],
                ),
            ],
        )

    out = run_scientra_v2(state, coordinator=_ScriptedCoordinator(decide), tools=_NoopTools())
    assert len(out.dossiers) == 2
    assert {d.opportunity_id for d in out.dossiers} == {"opp_13a", "opp_13b"}


def test_case_14_misattributed_publication_or_researcher_identity() -> None:
    ev = EvidenceItem(
        evidence_id="ev_misattr",
        source_date="2026-08-01",
        status="contradictory",
        excerpt="Paper authored by namesake at different university, not target PI.",
    )
    opp = OpportunityRecord(
        opportunity_id="opp_14", institution="Target Univ", evidence_ids=["ev_misattr"]
    )
    state = _base_state(opportunities=[opp], evidence=[ev])

    def decide(st: ResearchStateV2, turn: int) -> CoordinatorDecision:
        if turn == 1:
            return CoordinatorDecision(
                action=CoordinatorAction(
                    operation="record_claim",
                    opportunity_id="opp_14",
                    claim=ClaimRecord(
                        claim_id="cl_misattr",
                        opportunity_id="opp_14",
                        claim_kind="observed_fact",
                        domain="identity",
                        statement="Publication belongs to namesake at different institution.",
                        contradicting_evidence_ids=["ev_misattr"],
                        status="contradicted",
                    ),
                )
            )
        return CoordinatorDecision(
            action=CoordinatorAction(operation="stop"),
            dossiers=[
                OpportunityDossierV2(
                    opportunity_id="opp_14",
                    disposition="no_credible_current_opportunity",
                    contradictory_findings=["Publication misattributed to namesake."],
                    supporting_evidence_ids=["ev_misattr"],
                )
            ],
        )

    out = run_scientra_v2(
        state,
        coordinator=_ScriptedCoordinator(decide),
        tools=_NoopTools(),
        verifier=_SimpleVerifier(),
    )
    assert "cl_misattr" in out.verifications[0].contradicted_claim_ids


def test_case_15_valuable_technical_engagement_without_buying_intent() -> None:
    ev = EvidenceItem(
        evidence_id="ev_tech",
        source_date="2026-10-10",
        status="verified",
        excerpt="Strong experimental alignment and upcoming workshop; no current purchase tender.",
    )
    opp = OpportunityRecord(
        opportunity_id="opp_15", institution="CSIR Lab", evidence_ids=["ev_tech"]
    )
    state = _base_state(opportunities=[opp], evidence=[ev])

    def decide(st: ResearchStateV2, turn: int) -> CoordinatorDecision:
        return CoordinatorDecision(
            action=CoordinatorAction(operation="stop"),
            dossiers=[
                OpportunityDossierV2(
                    opportunity_id="opp_15",
                    scientific_relevance="high",
                    buying_confidence="unconfirmed",
                    outreach_value="high_technical_engagement",
                    disposition="strategic_technical_engagement",
                    qualification_level="L2",
                    supporting_evidence_ids=["ev_tech"],
                    recommended_next_sales_action=RecommendedSalesAction(
                        target_contact="Group Leader",
                        involve_oem_application_specialist=True,
                        engagement_format="application_note_share",
                    ),
                )
            ],
        )

    out = run_scientra_v2(state, coordinator=_ScriptedCoordinator(decide), tools=_NoopTools())
    assert out.dossiers[0].disposition == "strategic_technical_engagement"
    assert out.dossiers[0].recommended_next_sales_action.involve_oem_application_specialist is True


def test_case_16_promising_deferred_opportunity_with_revisit_conditions() -> None:
    ev = EvidenceItem(
        evidence_id="ev_def",
        source_date="2026-09-01",
        status="partial",
        excerpt="Planned centre; awaiting approval.",
    )
    opp = OpportunityRecord(
        opportunity_id="opp_16", institution="Emerging Centre", evidence_ids=["ev_def"]
    )
    state = _base_state(opportunities=[opp], evidence=[ev])

    def decide(st: ResearchStateV2, turn: int) -> CoordinatorDecision:
        if turn == 1:
            return CoordinatorDecision(
                action=CoordinatorAction(
                    operation="defer_opportunity",
                    opportunity_id="opp_16",
                    deferred_reason="Facility proposal not yet funded.",
                    revisit_conditions=["Revisit when Phase-1 capital grant is sanctioned."],
                )
            )
        return CoordinatorDecision(action=CoordinatorAction(operation="stop"))

    out = run_scientra_v2(state, coordinator=_ScriptedCoordinator(decide), tools=_NoopTools())
    assert out.opportunities[0].status == "deferred"
    assert len(out.deferred_or_rejected) == 1
    assert "Phase-1 capital grant" in out.deferred_or_rejected[0]["revisit_conditions"][0]


def test_case_17_contradictory_evidence_requiring_hypothesis_revision() -> None:
    ev1 = EvidenceItem(
        evidence_id="ev_hyp1",
        source_date="2026-06-01",
        status="partial",
        excerpt="Initial snippet suggested no in-house tool.",
    )
    ev2 = EvidenceItem(
        evidence_id="ev_hyp2",
        source_date="2026-11-01",
        status="verified",
        excerpt="Full methods confirm in-house system operational.",
    )
    opp = OpportunityRecord(
        opportunity_id="opp_17", institution="Inst J", evidence_ids=["ev_hyp1", "ev_hyp2"]
    )
    state = _base_state(opportunities=[opp], evidence=[ev1, ev2])

    def decide(st: ResearchStateV2, turn: int) -> CoordinatorDecision:
        if turn == 1:
            return CoordinatorDecision(
                action=CoordinatorAction(
                    operation="record_claim",
                    opportunity_id="opp_17",
                    claim=ClaimRecord(
                        claim_id="cl_rev",
                        opportunity_id="opp_17",
                        claim_kind="commercial_hypothesis",
                        domain="installed_base",
                        statement="Revised hypothesis: group has in-house tool; focus on optional upgrade.",
                        supporting_evidence_ids=["ev_hyp2"],
                        contradicting_evidence_ids=["ev_hyp1"],
                        status="revised",
                    ),
                )
            )
        return CoordinatorDecision(
            action=CoordinatorAction(operation="stop"),
            dossiers=[
                OpportunityDossierV2(
                    opportunity_id="opp_17",
                    contradictory_findings=["Initial snippet contradicted by full methods."],
                    supporting_evidence_ids=["ev_hyp2"],
                )
            ],
        )

    out = run_scientra_v2(state, coordinator=_ScriptedCoordinator(decide), tools=_NoopTools())
    assert out.claims["cl_rev"].status == "revised"
    assert len(out.opportunities[0].contradictions) == 1


def test_case_18_failed_or_blocked_research_tool_preserves_unknown() -> None:
    class _BlockedTools:
        def execute(self, action: CoordinatorAction, **kwargs: Any) -> ToolReceipt:
            return ToolReceipt(
                operation=action.operation,
                opportunity_id=action.opportunity_id,
                status="blocked",
                error_category="restricted_or_challenge",
                result_summary="403 Forbidden",
            )

    opp = OpportunityRecord(opportunity_id="opp_18", institution="Inst K")
    state = _base_state(opportunities=[opp])

    def decide(st: ResearchStateV2, turn: int) -> CoordinatorDecision:
        if turn == 1:
            return CoordinatorDecision(
                action=CoordinatorAction(
                    operation="fetch_source",
                    opportunity_id="opp_18",
                    url="https://example.org/blocked",
                )
            )
        return CoordinatorDecision(
            action=CoordinatorAction(operation="stop"),
            dossiers=[
                OpportunityDossierV2(
                    opportunity_id="opp_18",
                    disposition="unresolved",
                    material_uncertainties=["Source blocked; status remains unknown."],
                )
            ],
        )

    out = run_scientra_v2(state, coordinator=_ScriptedCoordinator(decide), tools=_BlockedTools())
    assert out.tool_receipts[0].status == "blocked"
    assert out.dossiers[0].disposition == "unresolved"


def test_case_19_specialist_timeout_without_terminating_unrelated_research() -> None:
    class _MixedSpecialist:
        def run_task(
            self, task: SpecialistTask, state: ResearchStateV2, tools: Any, **kwargs: Any
        ) -> SpecialistResult:
            if task.opportunity_id == "opp_slow":
                raise TimeoutError("simulated specialist timeout")
            return SpecialistResult(
                task_id=task.task_id,
                capability=task.capability,
                opportunity_id=task.opportunity_id,
                status="completed",
                summary="Resolved fast opportunity.",
                evidence_added=[
                    EvidenceItem(
                        evidence_id="ev_fast",
                        source_date="2026-10-01",
                        status="verified",
                        excerpt="Fast specialist evidence.",
                    )
                ],
            )

    opp_slow = OpportunityRecord(opportunity_id="opp_slow", institution="Slow Inst")
    opp_fast = OpportunityRecord(opportunity_id="opp_fast", institution="Fast Inst")
    state = _base_state(opportunities=[opp_slow, opp_fast])

    def decide(st: ResearchStateV2, turn: int) -> CoordinatorDecision:
        if turn == 1:
            return CoordinatorDecision(
                action=CoordinatorAction(
                    operation="delegate_batch",
                    specialist_batch=[
                        SpecialistTask(
                            task_id="t1",
                            capability="procurement_infrastructure",
                            opportunity_id="opp_slow",
                            objective="Check slow tender",
                        ),
                        SpecialistTask(
                            task_id="t2",
                            capability="scientific_publication_methods",
                            opportunity_id="opp_fast",
                            objective="Check fast pubs",
                        ),
                    ],
                )
            )
        return CoordinatorDecision(
            action=CoordinatorAction(operation="stop"),
            dossiers=[
                OpportunityDossierV2(
                    opportunity_id="opp_fast", supporting_evidence_ids=["ev_fast"]
                ),
                OpportunityDossierV2(opportunity_id="opp_slow", disposition="unresolved"),
            ],
        )

    out = run_scientra_v2(
        state,
        coordinator=_ScriptedCoordinator(decide),
        tools=_NoopTools(),
        specialist=_MixedSpecialist(),
    )
    statuses = {r.opportunity_id: r.status for r in out.specialist_results}
    assert statuses == {"opp_slow": "timed_out", "opp_fast": "completed"}
    assert "ev_fast" in out.evidence_ledger
    assert out.status == "completed"


def test_case_20_shared_aggregate_budget_exhausted_during_parallel_execution(
    tmp_path: Path,
) -> None:
    budget = V2ExecutionBudget(
        tmp_path / "budget.json", max_calls=2, max_tokens=20_000, max_tool_calls=20
    )

    class _BudgetedSpecialist:
        def run_task(
            self, task: SpecialistTask, state: ResearchStateV2, tools: Any, **kwargs: Any
        ) -> SpecialistResult:
            rid = budget.reserve(100, 500, role=f"specialist:{task.task_id}")
            budget.record_aggregate_usage(
                [rid], prompt_tokens=100, completion_tokens=50, total_tokens=150
            )
            return SpecialistResult(
                task_id=task.task_id,
                capability=task.capability,
                opportunity_id=task.opportunity_id,
                status="completed",
            )

    opp1 = OpportunityRecord(opportunity_id="opp_b1", institution="Inst 1")
    opp2 = OpportunityRecord(opportunity_id="opp_b2", institution="Inst 2")
    opp3 = OpportunityRecord(opportunity_id="opp_b3", institution="Inst 3")
    state = _base_state(opportunities=[opp1, opp2, opp3])

    def decide(st: ResearchStateV2, turn: int) -> CoordinatorDecision:
        return CoordinatorDecision(
            action=CoordinatorAction(
                operation="delegate_batch",
                specialist_batch=[
                    SpecialistTask(
                        task_id="t1",
                        capability="funding_intelligence",
                        opportunity_id="opp_b1",
                        objective="Check 1",
                    ),
                    SpecialistTask(
                        task_id="t2",
                        capability="funding_intelligence",
                        opportunity_id="opp_b2",
                        objective="Check 2",
                    ),
                    SpecialistTask(
                        task_id="t3",
                        capability="funding_intelligence",
                        opportunity_id="opp_b3",
                        objective="Check 3",
                    ),
                ],
            )
        )

    out = run_scientra_v2(
        state,
        coordinator=_ScriptedCoordinator(decide),
        tools=_NoopTools(),
        specialist=_BudgetedSpecialist(),
        budget=budget,
    )
    assert out.status == "partial"
    assert out.execution_status == "budget_exhausted"
    assert budget.snapshot()["calls_reserved"] == 2


def test_context_builders_are_compact_and_preserve_contradictions() -> None:
    ev = EvidenceItem(
        evidence_id="ev_big",
        source_date="2026-09-01",
        status="verified",
        content="X" * 10000,
        excerpt="Short excerpt",
    )
    claim = ClaimRecord(
        claim_id="cl_1",
        opportunity_id="opp_ctx",
        claim_kind="observed_fact",
        domain="installed_base",
        statement="Contradiction: lab already owns system.",
        contradicting_evidence_ids=["ev_big"],
        status="contradicted",
    )
    opp = OpportunityRecord(
        opportunity_id="opp_ctx",
        institution="Inst Context",
        claim_ids=["cl_1"],
        evidence_ids=["ev_big"],
        contradictions=["Contradiction: lab already owns system."],
    )
    state = _base_state(opportunities=[opp], evidence=[ev])
    state.claims["cl_1"] = claim

    ctx = build_coordinator_context(state)
    assert "X" * 5000 not in ctx
    assert "Contradiction: lab already owns system." in ctx

    s_ctx = build_specialist_context(
        state,
        SpecialistTask(
            task_id="t_ctx",
            capability="installed_equipment",
            opportunity_id="opp_ctx",
            objective="Verify equipment",
        ),
    )
    assert "Contradiction: lab already owns system." in s_ctx


def test_deterministic_evidence_citation_gate_strips_missing_ids() -> None:
    state = _base_state(
        opportunities=[OpportunityRecord(opportunity_id="opp_g", institution="Inst G")],
        evidence=[EvidenceItem(evidence_id="ev_real", status="verified", excerpt="Real")],
    )
    dossier = OpportunityDossierV2(
        opportunity_id="opp_g",
        supporting_evidence_ids=["ev_real", "ev_hallucinated"],
    )
    gated = enforce_deterministic_gates(dossier, state)
    assert gated.supporting_evidence_ids == ["ev_real"]
    assert any("ev_hallucinated" in u for u in gated.material_uncertainties)


def test_load_product_profile_heuristic_and_cli_dry_run(tmp_path: Path) -> None:
    brochure = tmp_path / "Acme-Analyzer-v1.html"
    brochure.write_text(
        "<html><body><h1>Acme Scientific Analyzer</h1>"
        "<p>High-resolution benchtop characterization.</p></body></html>",
        encoding="utf-8",
    )
    profile = load_product_profile(
        brochure, product_key="acme", cache_dir=tmp_path / "cache", use_llm=False
    )
    assert profile.product_key == "acme"
    assert profile.extraction_source == "brochure_heuristic"
