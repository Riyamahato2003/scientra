from __future__ import annotations

import json

import pytest

from app.research_harness.adaptive_controller import (
    ADAPTIVE_RESEARCH_INSTRUCTIONS,
    BudgetExceeded,
    CommercialAssessment,
    ControllerDecision,
    EvidenceItem,
    ExecutionBudget,
    HermesDecisionModel,
    OpportunityContext,
    ResearchAction,
    ResearchState,
    ToolReceipt,
    VerificationResult,
    run_controller,
)


class ScriptedAgent:
    def __init__(self, decisions):
        self.decisions = iter(decisions)
        self.seen_states = []

    def decide(self, state):
        self.seen_states.append(state.model_copy(deep=True))
        return next(self.decisions)


class RecordedTools:
    def __init__(self, receipts):
        self.receipts = iter(receipts)
        self.actions = []

    def execute(self, action):
        self.actions.append(action)
        return next(self.receipts)


class FailingThenPassingTools:
    def __init__(self):
        self.calls = 0

    def execute(self, action):
        self.calls += 1
        if self.calls == 1:
            raise TimeoutError("synthetic timeout")
        return ToolReceipt(operation=action.operation, status="ok", result_summary="continued")


class PassingReviewer:
    def review(self, state, assessment):
        return VerificationResult(
            status="completed", supported_claim_ids=["fit"], unresolved_claim_ids=["buying"]
        )


def _state(*opportunities, mode="controlled_reasoning"):
    return ResearchState(
        run_id="synthetic-replay-01",
        mode=mode,
        evaluation_date="2026-12-04",
        geography="India",
        commercial_objective=(
            "Evaluate scientific-commercial relevance without assuming purchase intent."
        ),
        manufacturer="PREVAC",
        product_family="Sputtering Systems",
        manufacturer_profile={
            "capabilities": ["RF/DC magnetron sputtering", "multi-target deposition"]
        },
        opportunities=list(opportunities),
    )


def test_adaptive_replay_changes_question_after_historical_project_and_new_publication(tmp_path):
    """Historical grant then new paper change the next research question."""
    historical = OpportunityContext(
        opportunity_id="synthetic-old-project-active-research",
        researcher="Synthetic Researcher A",
        institution="Synthetic Institute A",
        project_or_programme="Project ended 2020-03-31",
        initial_signal="Historical project; current research status unresolved.",
        evidence=[
            EvidenceItem(
                evidence_id="old-project",
                source_id="old-project",
                source_date="2020-03-31",
                evidence_scope="metadata",
                status="verified",
                content="Award end date 2020-03-31.",
            )
        ],
    )
    alternative = OpportunityContext(
        opportunity_id="synthetic-new-lab",
        researcher="Synthetic Researcher B",
        institution="Synthetic Institute B",
        initial_signal="Recently appointed; laboratory setup status unknown.",
    )
    fresh_paper = EvidenceItem(
        evidence_id="paper-2026",
        source_id="paper-2026",
        source_date="2026-10-15",
        evidence_scope="abstract_only",
        status="verified",
        content="Synthetic abstract reports current RF sputtering of a multilayer device.",
    )
    existing_tool = EvidenceItem(
        evidence_id="facility-system",
        source_id="facility-system",
        evidence_scope="partial_text",
        status="partial",
        content=(
            "Synthetic facility listing shows an older DC system; access and configuration unknown."
        ),
    )
    decisions = [
        ControllerDecision(
            action=ResearchAction(
                operation="search_openalex",
                opportunity_id=historical.opportunity_id,
                question="Is there recent experimental work after the old grant?",
                query="Synthetic Researcher A recent sputtering publications",
            ),
            comparative_rationale=(
                "The expired grant is historical; current trajectory is uncertain."
            ),
        ),
        ControllerDecision(
            action=ResearchAction(
                operation="fetch_source",
                opportunity_id=historical.opportunity_id,
                question="Does the current work identify a distinct process requirement?",
                url="https://example.invalid/synthetic-paper",
            ),
            comparative_rationale=(
                "A current attributed publication shifts the question to requirements."
            ),
        ),
        ControllerDecision(
            action=ResearchAction(
                operation="search_web",
                opportunity_id=alternative.opportunity_id,
                question="Is the appointment accompanied by active lab establishment?",
                query="Synthetic Institute B laboratory setup instrumentation",
            ),
            comparative_rationale=(
                "Current research has unresolved equipment adequacy; compare a new lab."
            ),
        ),
        ControllerDecision(
            action=ResearchAction(
                operation="stop",
                opportunity_id=historical.opportunity_id,
                question="Current science is relevant; purchase need remains unconfirmed.",
            ),
            assessment=CommercialAssessment(
                opportunity_id=historical.opportunity_id,
                current_activity=(
                    "Current RF sputtering work appears in an abstract-only publication."
                ),
                why_product="The reported method maps to the documented RF sputtering capability.",
                installed_base_and_access=(
                    "A shared DC system is listed; RF configuration and access are unknown."
                ),
                capability_gap="Unresolved; the source does not establish insufficiency.",
                scientific_relevance="supported",
                capability_gap_confidence="unresolved",
                buying_confidence="unresolved",
                outreach_value="technical qualification may be useful",
                disposition="technical_engagement",
                recommended_sales_action="Ask about current access and required RF configuration.",
                claims=[
                    {"claim_id": "fit", "evidence_ids": ["paper-2026"], "kind": "inference"},
                    {"claim_id": "buying", "evidence_ids": [], "kind": "unknown"},
                ],
                evidence_ids=["paper-2026", "facility-system"],
                uncertainties=["No equipment requirement or purchase intent is documented."],
            ),
        ),
    ]
    tools = RecordedTools(
        [
            ToolReceipt(operation="search_openalex", status="ok", evidence=[fresh_paper]),
            ToolReceipt(operation="fetch_source", status="partial", evidence=[existing_tool]),
            ToolReceipt(
                operation="search_web",
                status="ok",
                result_summary="Synthetic recruitment and lab page located.",
            ),
        ]
    )
    path = tmp_path / "state.json"
    result = run_controller(
        _state(historical, alternative),
        agent=ScriptedAgent(decisions),
        tools=tools,
        reviewer=PassingReviewer(),
        state_path=path,
    )
    assert [action.operation for action in tools.actions] == [
        "search_openalex",
        "fetch_source",
        "search_web",
    ]
    assert "ended 2020" in result.opportunities[0].project_or_programme
    assert {e.evidence_id for e in result.opportunities[0].evidence} == {
        "old-project",
        "paper-2026",
        "facility-system",
    }
    assert result.assessments[0].buying_confidence == "unresolved"
    assert result.assessments[0].disposition == "technical_engagement"
    assert result.execution_status == "completed"
    assert result.verification_status == "completed"
    assert json.loads(path.read_text())["execution_status"] == "completed"


def test_tool_failure_is_retained_as_unknown_and_does_not_force_stop(tmp_path):
    candidate = OpportunityContext(
        opportunity_id="synthetic-blocked-source", institution="Synthetic Institute"
    )
    decision_a = ControllerDecision(
        action=ResearchAction(
            operation="fetch_source",
            opportunity_id=candidate.opportunity_id,
            url="https://example.invalid/blocked",
        )
    )
    decision_b = ControllerDecision(
        action=ResearchAction(
            operation="search_web",
            opportunity_id=candidate.opportunity_id,
            query="different public source",
        )
    )
    decision_c = ControllerDecision(
        action=ResearchAction(
            operation="stop",
            opportunity_id=candidate.opportunity_id,
            question="Evidence remains unresolved.",
        )
    )
    result = run_controller(
        _state(candidate),
        agent=ScriptedAgent([decision_a, decision_b, decision_c]),
        tools=RecordedTools(
            [
                ToolReceipt(operation="fetch_source", status="blocked", error_category="403"),
                ToolReceipt(
                    operation="search_web", status="ok", result_summary="No usable result."
                ),
            ]
        ),
        state_path=tmp_path / "state.json",
    )
    assert [receipt.status for receipt in result.tool_receipts] == ["blocked", "ok"]
    assert result.execution_status == "completed"
    assert result.assessments == []


def test_one_candidates_tool_timeout_does_not_stop_an_unrelated_candidate(tmp_path):
    first = OpportunityContext(opportunity_id="synthetic-candidate-a")
    second = OpportunityContext(opportunity_id="synthetic-candidate-b")
    decisions = [
        ControllerDecision(
            action=ResearchAction(
                operation="search_web", opportunity_id=first.opportunity_id, query="first"
            )
        ),
        ControllerDecision(
            action=ResearchAction(
                operation="search_web", opportunity_id=second.opportunity_id, query="second"
            )
        ),
        ControllerDecision(action=ResearchAction(operation="stop", question="done")),
    ]
    tools = FailingThenPassingTools()
    result = run_controller(
        _state(first, second),
        agent=ScriptedAgent(decisions),
        tools=tools,
        state_path=tmp_path / "state.json",
    )
    assert tools.calls == 2
    assert [row.status for row in result.tool_receipts] == ["failed", "ok"]
    assert result.tool_receipts[0].error_category == "TimeoutError"
    assert result.execution_status == "completed"


def test_budget_envelope_fails_closed_before_request(tmp_path):
    budget = ExecutionBudget(tmp_path / "budget.json", max_calls=2, max_tokens=3000)
    first = budget.reserve(500, 1200)
    assert first == 1
    with pytest.raises(BudgetExceeded, match="token envelope"):
        budget.reserve(2000, 1200)
    assert budget.snapshot()["calls_reserved"] == 1


def test_budget_call_limit_is_shared_across_instances(tmp_path):
    path = tmp_path / "budget.json"
    one = ExecutionBudget(path, max_calls=1, max_tokens=3000)
    two = ExecutionBudget(path, max_calls=1, max_tokens=3000)
    one.reserve(100, 100)
    with pytest.raises(BudgetExceeded, match="call ceiling"):
        two.reserve(100, 100)


def test_unknown_model_usage_stays_unknown_and_reservation_is_not_refunded(tmp_path):
    budget = ExecutionBudget(tmp_path / "budget.json", max_calls=2, max_tokens=3000)
    reservation = budget.reserve(100, 100)
    budget.record_usage(reservation, prompt_tokens=None, completion_tokens=None, total_tokens=None)
    state = budget.snapshot()
    assert state["unknown_usage_calls"] == 1
    assert state["tokens_reserved"] > 0
    assert state["actual_tokens_reported"] == 0


def test_final_assessment_unknown_citations_are_explicit_and_not_qualification(tmp_path):
    candidate = OpportunityContext(
        opportunity_id="synthetic-unproven-buyer", institution="Synthetic Institute"
    )
    assessment = CommercialAssessment(
        opportunity_id=candidate.opportunity_id,
        disposition="hold",
        buying_confidence="unresolved",
        evidence_ids=["missing-id"],
    )
    result = run_controller(
        _state(candidate),
        agent=ScriptedAgent(
            [
                ControllerDecision(
                    action=ResearchAction(
                        operation="stop", opportunity_id=candidate.opportunity_id
                    ),
                    assessment=assessment,
                ),
            ]
        ),
        tools=RecordedTools([]),
        reviewer=PassingReviewer(),
        state_path=tmp_path / "state.json",
    )
    assert result.assessments[0].buying_confidence == "unresolved"
    assert any("missing-id" in item for item in result.assessments[0].uncertainties)
    assert result.verifications[0].status == "completed"


def test_hermes_request_budget_fence_caps_output_before_transport(tmp_path):
    class FakeAgent:
        def __init__(self, **kwargs):
            self.max_tokens = kwargs["max_tokens"]
            self.transported = False

        def _max_tokens_param(self, value):
            return {"max_tokens": value}

        def _build_api_kwargs(self, messages, **kwargs):
            return {"model": "fake", "messages": messages, "max_tokens": 9999}

        def run_conversation(self, prompt):
            request = self._build_api_kwargs([{"content": prompt}])
            self.transported = True
            assert request["max_tokens"] == 1200
            return {
                "final_response": '{"action":{"operation":"stop"}}',
                "prompt_tokens": 100,
                "completion_tokens": 20,
                "total_tokens": 120,
            }

    budget = ExecutionBudget(tmp_path / "request-budget.json", max_calls=1, max_tokens=3000)
    model = HermesDecisionModel.__new__(HermesDecisionModel)
    model.agent_class = FakeAgent
    model.endpoint = "https://example.invalid"
    model.api_key = "not-a-real-key"
    model.model = "fake-model"
    model.budget = budget
    assert "stop" in model._invoke("short prompt")
    assert budget.snapshot()["calls_reserved"] == 1
    assert budget.snapshot()["actual_tokens_reported"] == 120


def test_hermes_budget_rejection_happens_before_transport(tmp_path):
    class FakeAgent:
        def __init__(self, **kwargs):
            self.transported = False

        def _max_tokens_param(self, value):
            return {"max_tokens": value}

        def _build_api_kwargs(self, messages, **kwargs):
            return {"messages": messages}

        def run_conversation(self, prompt):
            self._build_api_kwargs([{"content": prompt}])
            self.transported = True
            raise AssertionError("transport should not happen")

    budget = ExecutionBudget(tmp_path / "small-budget.json", max_calls=1, max_tokens=500)
    model = HermesDecisionModel.__new__(HermesDecisionModel)
    model.agent_class = FakeAgent
    model.endpoint = "https://example.invalid"
    model.api_key = "not-a-real-key"
    model.model = "fake-model"
    model.budget = budget
    with pytest.raises(BudgetExceeded, match="token envelope"):
        model._invoke("short prompt")
    assert budget.snapshot()["calls_reserved"] == 0


def test_malformed_model_output_gets_one_budgeted_repair_attempt(tmp_path):
    class FakeAgent:
        responses = iter(["not json", '{"action":{"operation":"stop","question":"done"}}'])

        def __init__(self, **kwargs):
            pass

        def _max_tokens_param(self, value):
            return {"max_tokens": value}

        def _build_api_kwargs(self, messages, **kwargs):
            return {"messages": messages}

        def run_conversation(self, prompt):
            self._build_api_kwargs([{"content": prompt}])
            return {
                "final_response": next(self.responses),
                "prompt_tokens": 50,
                "completion_tokens": 10,
                "total_tokens": 60,
            }

    budget = ExecutionBudget(tmp_path / "repair-budget.json", max_calls=2, max_tokens=20000)
    model = HermesDecisionModel.__new__(HermesDecisionModel)
    model.agent_class = FakeAgent
    model.endpoint = "https://example.invalid"
    model.api_key = "not-a-real-key"
    model.model = "fake-model"
    model.budget = budget
    decision = model.decide(_state())
    assert decision.action.operation == "stop"
    assert budget.snapshot()["calls_reserved"] == 2
    assert budget.snapshot()["actual_tokens_reported"] == 120


def test_autonomous_mode_has_no_canonical_candidate_population_dependency():
    state = _state(mode="autonomous_discovery")
    assert state.opportunities == []
    assert state.mode == "autonomous_discovery"
    assert "score" not in ADAPTIVE_RESEARCH_INSTRUCTIONS.lower()
    assert "weighted" not in ADAPTIVE_RESEARCH_INSTRUCTIONS.lower()


def test_decision_prompt_exposes_full_state_and_no_fixed_source_order():
    from app.research_harness.adaptive_controller import _decision_prompt

    prompt = _decision_prompt(_state())
    assert "no fixed source" in prompt
    assert "manufacturer_profile" in prompt
    assert "evaluation_date" in prompt
    assert "opportunities" in prompt


def test_same_institution_distinct_labs_and_nonbuyer_engagement_are_separate():
    equipped_lab = OpportunityContext(
        opportunity_id="synthetic-established-lab",
        institution="Synthetic Institute",
        laboratory="Thin Film Lab",
        initial_signal="Advanced system may meet the process requirement.",
        evidence=[
            EvidenceItem(
                evidence_id="advanced-system",
                evidence_scope="full_text",
                status="verified",
                content="Synthetic source reports an advanced system with the stated capability.",
            )
        ],
    )
    new_lab = OpportunityContext(
        opportunity_id="synthetic-new-lab",
        institution="Synthetic Institute",
        laboratory="Battery Lab",
        initial_signal="New appointment; no equipment budget identified.",
    )
    assert equipped_lab.institution == new_lab.institution
    assert equipped_lab.laboratory != new_lab.laboratory
    assert equipped_lab.evidence[0].status == "verified"

    contact = CommercialAssessment(
        opportunity_id=equipped_lab.opportunity_id,
        scientific_relevance="supported",
        capability_gap_confidence="low",
        buying_confidence="unresolved",
        outreach_value="technical qualification",
        disposition="technical_engagement",
        evidence_ids=["advanced-system"],
    )
    budget_unknown = CommercialAssessment(
        opportunity_id=new_lab.opportunity_id,
        scientific_relevance="supported",
        buying_confidence="unresolved",
        outreach_value="watch for lab development",
        disposition="watchlist",
    )
    assert contact.disposition == "technical_engagement"
    assert budget_unknown.disposition == "watchlist"
    assert not hasattr(contact, "buying_score")


@pytest.mark.parametrize(
    ("case_name", "disposition", "buying_confidence"),
    [
        ("advanced_equipment_meets_requirement", "technical_engagement", "unresolved"),
        ("new_lab_appointment_no_purchase_evidence", "watchlist", "unresolved"),
        ("funded_programme_without_equipment_budget", "watchlist", "unresolved"),
        ("completed_procurement", "hold", "low"),
        ("institutional_signal_no_named_professor", "technical_engagement", "unresolved"),
        ("category_fit_no_product_differentiator", "hold", "unresolved"),
        ("credible_gap_without_immediate_intent", "technical_engagement", "unresolved"),
        ("relevant_researcher_not_qualified_buyer", "technical_engagement", "unresolved"),
    ],
)
def test_synthetic_scenario_states_preserve_nonbuyer_distinctions(
    case_name, disposition, buying_confidence
):
    opportunity = OpportunityContext(
        opportunity_id=f"synthetic-{case_name}",
        institution="Synthetic Institute",
        initial_signal=case_name,
    )
    assessment = CommercialAssessment(
        opportunity_id=opportunity.opportunity_id,
        disposition=disposition,
        buying_confidence=buying_confidence,
        scientific_relevance="unresolved",
        capability_gap_confidence="unresolved",
    )
    assert assessment.opportunity_id == opportunity.opportunity_id
    assert assessment.disposition == disposition
    assert assessment.buying_confidence == buying_confidence
    assert "score" not in assessment.model_dump()


def test_contradictory_equipment_evidence_stays_visible_to_next_decision():
    opportunity = OpportunityContext(
        opportunity_id="synthetic-equipment-contradiction",
        institution="Synthetic Institute",
        evidence=[
            EvidenceItem(
                evidence_id="facility-catalogue",
                evidence_scope="partial_text",
                status="contradictory",
                content="Synthetic records conflict on whether an RF chamber is installed.",
            )
        ],
    )
    state = _state(opportunity)
    next_decision = ControllerDecision(
        action=ResearchAction(
            operation="search_web",
            opportunity_id=opportunity.opportunity_id,
            question=(
                "Can a primary equipment source resolve the conflicting configuration records?"
            ),
        ),
        comparative_rationale=("Resolve the equipment conflict before inferring a capability gap."),
    )
    state.decisions.append(next_decision.model_dump(mode="json"))
    prompt = __import__(
        "app.research_harness.adaptive_controller", fromlist=["_decision_prompt"]
    )._decision_prompt(state)
    assert "contradictory" in prompt
    assert "facility-catalogue" in prompt
    assert next_decision.action.question in prompt
