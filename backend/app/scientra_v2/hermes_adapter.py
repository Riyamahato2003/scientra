"""Hardened Hermes model adapters for Scientra V2 coordinator, specialists, and verifier.

Every physical model request crosses the V2ExecutionBudget fence before transport,
with SDK retries disabled, per-request deadlines, and bounded single-turn JSON repair.
"""

from __future__ import annotations

import json
import re
import threading
import time
from collections.abc import Callable
from typing import Any

from app.scientra_v2.budget import BudgetExceeded, V2ExecutionBudget, usage_value
from app.scientra_v2.context import (
    build_coordinator_context,
    build_specialist_context,
    build_verifier_context,
)
from app.scientra_v2.models import (
    CoordinatorAction,
    CoordinatorDecision,
    OpportunityDossierV2,
    ResearchStateV2,
    SpecialistResult,
    SpecialistTask,
    VerificationResultV2,
)
from app.scientra_v2.prompts import (
    COORDINATOR_SYSTEM_INSTRUCTIONS,
    SPECIALIST_ROLE_GUIDANCE,
    VERIFIER_INSTRUCTIONS,
)
from app.scientra_v2.tools import V2ToolPort


class _HermesTurnTransport:
    """Thread-safe single-turn Hermes invocation fenced by V2ExecutionBudget."""

    def __init__(
        self,
        *,
        budget: V2ExecutionBudget,
        model: str | None = None,
        endpoint: str | None = None,
        api_key: str | None = None,
        max_output_tokens: int = 1600,
        per_request_timeout_s: float = 45.0,
    ) -> None:
        from app.research_harness.hermes_runner import _init_hermes, _load_env

        agent_class, _ = _init_hermes()
        env = _load_env("/Users/devayushrout/Desktop/judge-sentence-validation/.env")
        self.agent_class = agent_class
        self.endpoint = (endpoint or env["VALIDATION_JUDGE_FOUNDRY_ENDPOINT"]).rstrip("/")
        self.api_key = api_key or env["VALIDATION_JUDGE_FOUNDRY_API_KEY"]
        self.model = model or env["VALIDATION_JUDGE_FOUNDRY_MODEL"]
        self.budget = budget
        self.max_output_tokens = max_output_tokens
        self.per_request_timeout_s = per_request_timeout_s
        self._local = threading.local()

    def invoke(
        self,
        prompt: str,
        *,
        role: str,
        deadline: float | None = None,
        cancelled: Callable[[], bool] | None = None,
    ) -> str:
        if cancelled and cancelled():
            raise RuntimeError("execution cancelled before model request")
        if deadline is not None and time.monotonic() >= deadline:
            raise TimeoutError("execution deadline reached before model request")

        reservations: list[int] = []
        self._local.reservations = reservations
        agent = self.agent_class(
            base_url=self.endpoint,
            api_key=self.api_key,
            provider="openai",
            api_mode="chat_completions",
            model=self.model,
            max_iterations=1,
            max_tokens=self.max_output_tokens,
            enabled_toolsets=[],
            quiet_mode=True,
            skip_memory=True,
            skip_context_files=True,
        )
        agent._api_max_retries = 1
        agent._fallback_chain = []
        agent._empty_content_retries = 0
        agent._auto_recovery_cycles = 0
        original_builder = agent._build_api_kwargs
        reserved_in_builder = False

        def fenced_builder(messages, **kwargs):
            nonlocal reserved_in_builder
            if cancelled and cancelled():
                raise RuntimeError("execution cancelled before transport")
            if deadline is not None and time.monotonic() >= deadline:
                raise TimeoutError("execution deadline reached before transport")
            api_kwargs = original_builder(messages, **kwargs)
            for token_key in ("max_tokens", "max_completion_tokens", "max_output_tokens"):
                api_kwargs.pop(token_key, None)
            api_kwargs.update(agent._max_tokens_param(self.max_output_tokens))
            if deadline is not None:
                remaining = max(1.0, deadline - time.monotonic())
                api_kwargs["timeout"] = min(self.per_request_timeout_s, remaining)
            else:
                api_kwargs.setdefault("timeout", self.per_request_timeout_s)
            payload_bytes = len(
                json.dumps(api_kwargs, ensure_ascii=False, default=str).encode("utf-8")
            )
            reservations.append(
                self.budget.reserve(payload_bytes, self.max_output_tokens, role=role)
            )
            reserved_in_builder = True
            return api_kwargs

        agent._build_api_kwargs = fenced_builder

        # Also fence client.chat.completions.create so no internal Hermes path can bypass budget.
        client = getattr(agent, "client", None)
        completions = getattr(getattr(client, "chat", None), "completions", None)
        if completions is not None and hasattr(completions, "create"):
            orig_create = completions.create

            def fenced_create(**create_kwargs):
                nonlocal reserved_in_builder
                if cancelled and cancelled():
                    raise RuntimeError("execution cancelled at transport boundary")
                if deadline is not None and time.monotonic() >= deadline:
                    raise TimeoutError("execution deadline reached at transport boundary")
                if not reserved_in_builder:
                    payload_bytes = len(
                        json.dumps(create_kwargs, ensure_ascii=False, default=str).encode("utf-8")
                    )
                    reservations.append(
                        self.budget.reserve(payload_bytes, self.max_output_tokens, role=role)
                    )
                reserved_in_builder = False
                return orig_create(**create_kwargs)

            completions.create = fenced_create

        try:
            result = agent.run_conversation(prompt)
        except BudgetExceeded:
            self.budget.mark_unknown(reservations)
            raise
        except Exception:
            self.budget.mark_unknown(reservations)
            raise
        if not reservations:
            raise RuntimeError("Hermes returned without crossing the request budget fence")
        self.budget.record_aggregate_usage(
            reservations,
            prompt_tokens=usage_value(result, "prompt_tokens"),
            completion_tokens=usage_value(result, "completion_tokens"),
            total_tokens=usage_value(result, "total_tokens"),
        )
        return str(result.get("final_response") or "")


def _parse_json_model(text: str, model_cls: Any) -> Any:
    match = re.search(r"\{.*\}", text, re.DOTALL)
    if not match:
        raise ValueError("response was not structured JSON")
    return model_cls.model_validate_json(match.group(0))


class HermesCoordinatorModel:
    """CoordinatorPort with bounded 1-retry JSON repair.

    The default V2 entry point supplies DirectChatCompletionsTransport. The
    retained Hermes conversation transport remains injectable for comparison.
    """

    def __init__(self, transport: _HermesTurnTransport) -> None:
        self.transport = transport

    def decide(
        self,
        state: ResearchStateV2,
        *,
        budget_snapshot: dict[str, Any] | None = None,
        deadline: float | None = None,
        cancelled: Callable[[], bool] | None = None,
    ) -> CoordinatorDecision:
        ctx = build_coordinator_context(state, budget_snapshot=budget_snapshot)
        prompt = f"""{COORDINATOR_SYSTEM_INSTRUCTIONS}

Choose the next research action or stop and return dossiers.
Return ONLY one JSON object matching CoordinatorDecision:
{{
  "action": {{
    "operation": "search_web|search_openalex|search_author_publications|fetch_source|"
    "read_source|delegate_specialist|delegate_batch|upsert_entity|record_claim|"
    "defer_opportunity|add_opportunity|stop",
    "opportunity_id": "",
    "question": "",
    "rationale": "",
    "query": "",
    "url": "",
    "source_id": "",
    "researcher": "",
    "institution": "",
    "author_id": "",
    "specialist_task": null,
    "specialist_batch": [],
    "candidate": null,
    "claim": null,
    "entity_payload": {{}},
    "deferred_reason": "",
    "revisit_conditions": [],
    "coverage_update": {{}}
  }},
  "comparative_rationale": "why this opportunity/action over alternatives",
  "dossiers": []
}}

STATE:
{ctx}"""
        for attempt in range(2):
            text = self.transport.invoke(
                prompt, role="coordinator", deadline=deadline, cancelled=cancelled
            )
            try:
                return _parse_json_model(text, CoordinatorDecision)
            except (ValueError, json.JSONDecodeError) as exc:
                if attempt:
                    raise ValueError("bounded coordinator repair exhausted") from exc
                prompt += (
                    "\n\nPrevious response was malformed. "
                    "Return valid CoordinatorDecision JSON only."
                )
        raise AssertionError("unreachable")


class HermesSpecialistWorker:
    """SpecialistPort executing focused, bounded specialist assignments."""

    def __init__(self, transport: _HermesTurnTransport) -> None:
        self.transport = transport

    def run_task(
        self,
        task: SpecialistTask,
        state: ResearchStateV2,
        tools: V2ToolPort,
        *,
        deadline: float | None = None,
        cancelled: Callable[[], bool] | None = None,
    ) -> SpecialistResult:
        guidance = SPECIALIST_ROLE_GUIDANCE[task.capability]
        ctx = build_specialist_context(state, task)
        tool_notes: list[dict[str, Any]] = []
        evidence_added = []

        for step in range(task.max_tool_calls):
            if cancelled and cancelled():
                return SpecialistResult(
                    task_id=task.task_id,
                    capability=task.capability,
                    opportunity_id=task.opportunity_id,
                    status="partial",
                    summary="Cancelled during specialist execution.",
                    evidence_added=evidence_added,
                )
            if deadline is not None and time.monotonic() >= deadline:
                raise TimeoutError("specialist deadline reached")

            prompt = f"""You are a focused Scientra V2 Specialist ({task.capability}).
Role guidance: {guidance}

Assignment context:
{ctx}

Tool observations collected so far in this task:
{json.dumps(tool_notes, ensure_ascii=False, indent=2)}

Step {step + 1} of {task.max_tool_calls}.
Either request ONE tool action (`search_web`, `search_openalex`,
`search_author_publications`, `fetch_source`, `read_source`) OR finish by
returning `done: true` with structured findings.
Return ONLY valid JSON:
{{
  "done": true | false,
  "tool_action": null | {{
    "operation": "...", "query": "...", "url": "...", "source_id": "...",
    "researcher": "...", "institution": "...", "author_id": ""
  }},
  "result": null | {{
    "task_id": "{task.task_id}",
    "capability": "{task.capability}",
    "opportunity_id": "{task.opportunity_id}",
    "status": "completed" | "partial",
    "summary": "...",
    "claims": [],
    "accounts": [],
    "researchers": [],
    "equipment_assets": [],
    "funding_records": [],
    "procurement_records": [],
    "publications": [],
    "collaborations": [],
    "contradictions": [],
    "unresolved_questions": []
  }}
}}"""
            raw = self.transport.invoke(
                prompt,
                role=f"specialist:{task.capability}",
                deadline=deadline,
                cancelled=cancelled,
            )
            match = re.search(r"\{.*\}", raw, re.DOTALL)
            if not match:
                raise ValueError("specialist returned non-JSON response")
            parsed = json.loads(match.group(0))
            if parsed.get("done") or not parsed.get("tool_action"):
                res_obj = parsed.get("result") or {}
                res_obj.setdefault("task_id", task.task_id)
                res_obj.setdefault("capability", task.capability)
                res_obj.setdefault("opportunity_id", task.opportunity_id)
                res_obj.setdefault("status", "completed")
                res = SpecialistResult.model_validate(res_obj)
                res.evidence_added = evidence_added
                return res

            ta = parsed["tool_action"]
            action = CoordinatorAction(
                operation=ta["operation"],
                opportunity_id=task.opportunity_id,
                query=str(ta.get("query") or ""),
                url=str(ta.get("url") or ""),
                source_id=str(ta.get("source_id") or ""),
                researcher=str(ta.get("researcher") or ""),
                institution=str(ta.get("institution") or ""),
                author_id=str(ta.get("author_id") or ""),
            )
            receipt = tools.execute(action, deadline=deadline, cancelled=cancelled)
            evidence_added.extend(receipt.evidence)
            tool_notes.append(
                {
                    "operation": receipt.operation,
                    "status": receipt.status,
                    "source_ids": receipt.source_ids,
                    "summary": receipt.result_summary[:1000],
                }
            )

        return SpecialistResult(
            task_id=task.task_id,
            capability=task.capability,
            opportunity_id=task.opportunity_id,
            status="partial",
            summary="Specialist reached max_tool_calls; returning collected evidence.",
            evidence_added=evidence_added,
            unresolved_questions=[f"Max tool calls reached for: {task.objective}"],
        )


class HermesVerifier:
    """VerifierPort backed by Hermes."""

    def __init__(self, transport: _HermesTurnTransport) -> None:
        self.transport = transport

    def verify(
        self,
        state: ResearchStateV2,
        dossier: OpportunityDossierV2,
        *,
        deadline: float | None = None,
        cancelled: Callable[[], bool] | None = None,
    ) -> VerificationResultV2:
        ctx = build_verifier_context(state, dossier)
        prompt = f"""{VERIFIER_INSTRUCTIONS}

VERIFICATION PACKET:
{ctx}"""
        text = self.transport.invoke(
            prompt, role="verifier", deadline=deadline, cancelled=cancelled
        )
        return _parse_json_model(text, VerificationResultV2)
