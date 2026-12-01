"""LangGraph stages and a Deep Agents planner for the bounded adaptive loop."""

from __future__ import annotations

from collections.abc import Callable
from typing import TypedDict

from deepagents import create_deep_agent
from langchain_core.messages import AIMessage, HumanMessage
from langchain_core.tools import StructuredTool
from langgraph.graph import END, START, StateGraph

from app.appserver_chat import AppServerProtocolError, CodexAppServerChatModel
from app.research_harness.engine import ResearchRound

ROUND_TOOL = "record_research_round"


class InvestigationState(TypedDict):
    stage: str


def run_research_stages(
    steps: tuple[tuple[str, Callable[[], None]], ...],
    *,
    enter_stage: Callable[[str], None],
) -> None:
    """Run the named phases once in order. Recovery uses the job's durable journal."""
    route = StateGraph(InvestigationState)

    def node(
        stage: str, execute: Callable[[], None]
    ) -> Callable[[InvestigationState], InvestigationState]:
        def dispatch(_state: InvestigationState) -> InvestigationState:
            enter_stage(stage)
            execute()
            return {"stage": stage}

        return dispatch

    previous = START
    for stage, execute in steps:
        route.add_node(stage, node(stage, execute))
        route.add_edge(previous, stage)
        previous = stage
    route.add_edge(previous, END)
    route.compile().invoke({"stage": "ready"})


class DeepAgentRoundPlanner:
    """A bounded Deep Agents tool call proposes one typed scientific action batch.

    The only model-exposed tool captures a validated plan in memory. Actual
    web dispatch, evidence capture, candidate limits, and ledger use stay with
    the host. The App Server adapter discards Deep Agents environment tools.
    """

    def __init__(self, model: CodexAppServerChatModel) -> None:
        if model.model_id != "gpt-6-luna" or model.allowed_tool_names != (ROUND_TOOL,):
            raise ValueError("adaptive planner requires the restricted Luna tool allowlist")
        # Keep other App Server uses' optional final responses unchanged while
        # requiring the typed round tool inside this Deep Agents planner.
        self.model = model.model_copy(update={"required_tool_name": ROUND_TOOL})

    def __call__(self, task: str, payload: str) -> ResearchRound:
        captured: list[ResearchRound] = []

        def record_research_round(round_plan: ResearchRound) -> str:
            """Submit one typed research plan built from the supplied state."""
            if captured:
                raise AppServerProtocolError(
                    "GPT-6 Luna submitted more than one research plan.",
                    safe_summary={"category": "multiple_research_plans"},
                )
            captured.append(round_plan)
            return "Scientific round plan captured; no web action has run."

        capture_tool = StructuredTool.from_function(record_research_round, return_direct=True)
        agent = create_deep_agent(
            model=self.model,
            tools=[capture_tool],
            subagents=[],
            system_prompt=(
                f"{task}\n"
                f"Call only {ROUND_TOOL}, once, with the plan in the round_plan argument. "
                "Submit the plan as a tool call and stop. The host executes it separately. "
                "Use the supplied evidence state only. Environment tools are unavailable."
            ),
            name="scientra_adaptive_research_round",
        )
        prior_limit = self.model.usage_ledger.max_turns
        # Stop invalid tool retries from consuming the next phase's attempts.
        self.model.usage_ledger.max_turns = min(
            prior_limit, self.model.usage_ledger.attempted_turns + 1
        )
        try:
            outcome = agent.invoke(
                {"messages": [HumanMessage(content=payload)]},
                config={"recursion_limit": 6},
            )
        finally:
            self.model.usage_ledger.max_turns = prior_limit
        responses = [message for message in outcome["messages"] if isinstance(message, AIMessage)]
        if len(responses) != 1 or responses[0].response_metadata.get("model") != "gpt-6-luna":
            raise AppServerProtocolError(
                "GPT-6 Luna did not return exactly one research plan decision.",
                safe_summary={"category": "invalid_research_plan_response"},
            )
        if len(captured) != 1:
            raise AppServerProtocolError(
                "GPT-6 Luna did not submit the required typed research plan.",
                safe_summary={"category": "required_research_plan_missing"},
            )
        return captured[0]
