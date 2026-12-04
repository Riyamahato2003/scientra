# Adaptive evidence-led controller — experimental closure

**Date:** 4 December 2026
**Scope:** isolated experimental implementation and bounded offline reasoning/replay. The canonical pipeline remains the comparison baseline and was not modified.

## Executive summary

An isolated research controller and a paired reasoning-only evaluation entry point were implemented. The model chooses research actions and opportunity focus from the supplied evidence; the harness provides typed persistent state, source receipts, provenance checks, budget reservations, a deadline, bounded output repair and separate synthesis/verification statuses. No keyword commercial score, weighted priority, mandatory top-N gate, screen gate or fixed source sequence is used in this module.

The Hermes path was inspected before model execution. Its request builder is invoked before each physical request; the primary OpenAI SDK client is configured with `max_retries=0`; Hermes' outer API retry loop uses one total attempt (`_api_max_retries=1`); fallback, empty-response retry and auto-recovery paths are disabled for these single-turn decisions. Each request reserves its UTF-8 payload byte count, a 256-token framing allowance and a provider-enforced 1,200-token output cap before transport. The shared, durable ledger limits calls and reserved tokens. The evaluation runner adds a 60-minute deadline and forbids more than four paired synthetic cases/eight calls/120,000 tokens.

The bounded paired model check completed: two synthetic cases, four requests, 9,826 reported tokens, 41,980 conservatively reserved tokens, no unknown usage, no retrieval calls, and 36.467 seconds. The arms selected different next research questions while keeping purchase intent unresolved. This establishes that the path runs and responds differently to its instruction set; it does not show better commercial outcomes. The controller is **not ready for an autonomous live commercial campaign**. A blind comparison on real retained evidence, expert review, and live retrieval-tool execution remain pending.

## Architecture and implementation

### Isolated controller

`backend/app/research_harness/adaptive_controller.py` defines:

- Typed `ResearchState`, `OpportunityContext`, `EvidenceItem`, `ResearchAction`, `ToolReceipt`, `CommercialAssessment` and `VerificationResult` records.
- `run_controller`, a model-directed loop that accepts either a frozen candidate population or an empty autonomous-discovery state. The empty-population path can add a candidate through a model action and has no canonical-waterfall dependency.
- `HermesGatewayTools`, which adapts existing Scientra public retrieval functions and returns persisted source evidence with scope, date, retrieval time and hash where available. It does not implement another retrieval provider.
- `ExecutionBudget`, a file-backed, process-locked shared ledger that reserves before request transport, does not refund failed or unknown calls, rejects exceeded ceilings, and records actual reported usage separately.
- `HermesDecisionModel`, a one-decision Hermes wrapper with no tools registered in the model turn. The host executes the model-selected action and rehydrates the compact full state on the next turn. One malformed JSON response can receive one budgeted repair attempt.
- Independent reviewer status separate from research execution and synthesis. Tool exceptions become failed receipts without fabricating evidence or terminating unrelated candidate work. Reviewer failure does not erase the dossier or underlying evidence.

The exact experimental methodology is `ADAPTIVE_RESEARCH_INSTRUCTIONS` in the controller source. It directs product-specific capability reasoning, dynamic chronology, scientific attribution and scope, installed-base/access investigation, explicit-vs-inferred capability gaps, distinct qualitative commercial dimensions, contradiction checking, revisitable deferred cases and uncertainty-preserving sales actions. It forbids scores and unsupported claims.

### Comparison runner and retained fixtures

`backend/run_adaptive_reasoning_eval.py` is a separately invoked evaluation entry point. It has no production imports from the canonical pipeline. It uses the existing investigator prompt as the baseline arm and the adaptive controller instructions as the experimental arm, with the same evidence packet. It does not initialize retrieval tools. Runs require an explicit `--execute-model` flag and must stay under `evaluations/adaptive_research/`.

The retained fixture `evaluations/adaptive_research/2026-12-04/synthetic_cases.json` contains two explicitly synthetic cases. Its PREVAC profile excerpt is copied from the retained brochure-derived product profile and states that configurations vary. No live candidate or purchasing conclusion is represented. The model output and request/token ledger are retained at `evaluations/adaptive_research/2026-12-04/model_run_01/comparison.json` and `model_budget.json`.

### Reused and removed constraints

Reused components: Hermes, the existing configured model endpoint, existing Scientra retrieval gateway, persisted source evidence, product profile, and existing retrieval/provider paths. No new dependency, database, agent framework, model provider or production execution route was added.

Not used for experimental allocation: keyword score, fixed commercial weights, score cutoff/top-N selection, required screening, compulsory publication-first flow, fixed research sequence, required specialist agents, or fixed search-count plan. Harness request and wall-clock limits are execution safeguards, not commercial allocation rules.

## Reasoning comparison

Both arms used the same underlying configured model (`gpt-6-luna`), identical synthetic evidence and product profile, and no retrieval. Each returned an independent next question and qualitative assessment.

| Case | Existing instructions | Adaptive controller | Observed difference |
|---|---|---|---|
| Historical 2020 award; 2026 abstract reports RF multilayer oxide work; shared DC system is only partly described | Asked whether accessible RF capability is adequate and whether active funding or expansion exists. | Asked first for a verifiable publication/lab source connecting current work to materials, process requirements and equipment actually used. | The adaptive arm made the immediate scientific requirement and configuration evidence the next uncertainty; the baseline combined equipment adequacy and commercial pathway checks. Both preserved uncertainty and did not infer a buyer. |
| New 2025 battery-interface group and funded programme; no equipment allocation in evidence | Asked whether the work needs experimental thin-film deposition and whether equipment provision is included in the programme. | Asked what materials, experiments and workflows the group currently uses, and whether dated sources establish a deposition need. | Both avoided converting funding into an equipment budget. The adaptive arm put scientific workflow clarification first; the baseline coupled methods and financing. |

These are qualitative differences on synthetic prompts, not accuracy judgments. The fixture is not a validated domain gold set, the cases were not independently adjudicated, and identical retrieval access was intentionally absent. Do not claim superiority from this result.

## Deterministic verification

`backend/tests/test_adaptive_controller.py`: **22 passed**. Coverage includes:

- Evidence-led action changes after historical-vs-current evidence; new-lab alternative remains in state.
- Partial evidence and blocked/failed source receipts remain explicit; one candidate tool timeout does not stop an unrelated candidate.
- Shared call and token ceilings, no refund for unknown usage, output cap before fake transport, and pre-transport budget rejection.
- One bounded malformed-output repair, with both requests counted against the budget.
- Evidence citation validation; missing references become uncertainties, not verified facts.
- Autonomous empty-candidate mode, state continuity and contradiction visibility.
- Synthetic distinctions for adequate advanced equipment, new appointment, grant without equipment budget, completed procurement, unnamed institutional opportunity, generic category fit without differentiator, credible gap without purchase intent and technical engagement without buyer qualification.

Backend suite: **636 passed, 64 skipped, 4 subtests passed**. Five dependency deprecation warnings were reported. Raw output and exit status are in `evaluations/adaptive_research/2026-12-04/backend-pytest.log`; focused output is in `focused-pytest.log`.

Verification environment: Python 3.12.13, pytest 9.2.0, Ruff 0.17.6. Commands: `backend/.venv/bin/python -m pytest -q` from `backend/`; `backend/.venv/bin/python -m pytest backend/tests/test_adaptive_controller.py -q` from the repository root; and Ruff check/format on the three changed Python files. `git diff --check` returned exit status 0.

Changed-file Ruff lint and format checks passed. Repository-wide `ruff check app tests` still fails on pre-existing findings in untouched modules; repository-wide format check reports 23 existing files would be reformatted. No unrelated files were reformatted. `git diff --check` passed at final review. No static type checker is configured as a project command in `backend/pyproject.toml`.

## Acceptance status

| Criterion | Status | Evidence / limitation |
|---|---|---|
| No score/weight/cutoff in experimental research allocation | Verified | Controller prompt and `ResearchAction`; changed-file lint and tests. |
| Contextual evidence-backed next questions | Partially verified | Two paired model cases; synthetic only, no expert judgment. |
| Historical dates and expired award do not imply current irrelevance | Partially verified | Deterministic replay and synthetic paired case. Real evidence benchmark pending. |
| Existing equipment does not automatically remove potential | Partially verified | Test and synthetic model case; access/configuration remains unknown. |
| Manufacturer-specific capability gap reasoning | Partially verified | Retained brochure-derived profile and prompt; no domain adjudication. |
| Contradictions change the research question | Partially verified | Deterministic prompt-state replay; live/model contradiction replay pending. |
| Deferred opportunities can be revisited | Partially verified | State schema and model-directed opportunity selection; no multi-turn live run. |
| Research choices adapt to new evidence | Verified for scripted replay; partially for model | Deterministic replay passes; paired model responses are single-turn. |
| Source provenance and evidence scope retained | Partially verified | Typed records/adapter and deterministic checks; external gateway not exercised in this run. |
| Incomplete research stays incomplete | Verified in deterministic harness tests | Separate execution, synthesis and verification states; no live finalization trial. |
| Call/token/time limits and recovery | Verified for implementation and synthetic run | Hermes source inspection, transport-fence fake tests and 4-call model run; provider billing is not known. |
| Independent reviewer detects unsupported/contradictory claims | Pending live verification | Reviewer interface is separate; no independent domain review performed. |
| Blind paired commercial comparison | Pending | No sufficiently blind real retained population was available without exposing prior dossier outcomes. |
| Autonomous live discovery | Pending; not authorized in this run | No search/retrieval tool calls were made. |

## Resource accounting

| Resource | Actual |
|---|---:|
| Model API calls | 4 |
| Reported prompt tokens | 7,426 |
| Reported completion tokens | 2,400 |
| Reported total tokens | 9,826 |
| Conservatively reserved token envelope | 41,980 / 120,000 authorized for the run |
| Unknown-usage calls | 0 |
| Search-provider calls | 0 |
| Fetch calls | 0 |
| Other retrieval calls | 0 |
| Model execution time | 36.467 seconds |
| External service cost | Unknown; no billing record was available |

The outer experimental ceiling remains 40 calls and 300,000 reserved tokens. The paired synthetic runner defaults to a smaller 8-call and 120,000-token ceiling. The observed run used a 4-call ceiling. Reservations conservatively bound the full request JSON by UTF-8 bytes plus 256 framing tokens and include the provider-enforced 1,200-token response ceiling. Hermes SDK retries and outer retries are disabled/bounded as described above. A 45-second per-request timeout bounds in-flight model requests; the runner also enforces a 60-minute run deadline.

## Repository state and scope

- Branch: `codex/keenable-tinyfish-retrieval`.
- Starting commit: `66e45d34ea0a85bd15473df9fb8a1353bf442ca8`.
- `main`: not modified.
- Canonical production execution route: unchanged; no imports of the experimental module from the production route.
- Pre-existing `inputs/` directory: preserved, untracked, not staged.
- The first-principles proposal and its checkpoint index edit from this task are preserved and referenced above.
- One implementation agent (this session) edited the checkout; no other editing/research agent was active.
- Remote synchronization and final commit are recorded after the requested branch commit/push.

## Recommendation and next experiment

Keep the canonical pipeline frozen as the control baseline while completing a blinded, real-evidence evaluation. Do not begin autonomous live discovery yet. Have independent domain reviewers adjudicate a frozen set with opportunity identity, evidence date/scope, product-specific fit, installed base, capability gap, buying status, outreach value and uncertainty. Then compare the canonical pipeline and this experimental controller using the same brochures, geography, commercial objective, frozen populations and comparable budgets. Report relevance, freshness, scientific understanding, evidence quality, uniqueness, actionability, unsupported conclusions, reliability, cost per useful opportunity and research effort. Leave the simplified direct-agent baseline for a later separately scoped comparison.

No architecture-freeze recommendation for replacement is supported by this small synthetic comparison. The experimental module is suitable for additional controlled offline evaluation after expert review; autonomous commercial readiness is **not established**.
