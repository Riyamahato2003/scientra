# Focused engineering correction — 4 December 2026

## A. Executive summary

Three reliability defects were reproduced from retained evidence and corrected on `codex/keenable-tinyfish-retrieval`: optional broad paper extraction could block researcher investigations; aliases of one project or procurement signal consumed multiple investigation slots; and malformed nested MBE research output could reach finalization without a bounded contract repair. The corrections reuse the current process isolation, evidence store, opportunity records, and protected finalizer.

The deterministic baseline is green: **609 passed, 64 skipped, 5 warnings, 4 subtests passed**. Identified researchers now enter investigation before optional broad extraction; unresolved candidates retain bounded broad enrichment; linked commercial aliases are consolidated before slot allocation; malformed output receives one no-tool recovery attempt. No live provider calls or product campaign were made for this correction.

This establishes a focused engineering baseline, but does **not** establish readiness for an unrestricted commercial evaluation. The three behavior changes have not been exercised together in a new live end-to-end product run. Keep the next evaluation bounded and owner-reviewed; do not infer qualified buyers from this verification.

## B. Root-cause analysis

### Broad scientific extraction stalls

The retained live Sputtering and Korvus reports identify the same point of blockage: `run_scientra_v1_pipeline()` called `run_paper_intelligence()` inline before the investigation stage, and `paper_intelligence.py` called `agent.run_conversation(prompt)` for batches without its own cancellable stage boundary. An outer candidate-worker timeout did not enclose this call, so an extraction stall prevented the pipeline from reaching researcher investigations. This is corroborated by the retained reports and source, not inferred from a timeout setting. MBE had no topic papers in its retained run and did not traverse this extraction path.

### Duplicate investigation slots

The retained Sputtering and Korvus candidate populations contained multiple representations of shared commercial signals. The Sputtering Kannur candidates shared a specific procurement/re-tender signal; the Korvus CUHP candidates shared the DREAMS/ANRF-PAIR project. Screening ranked candidate rows independently and promotion allocated slots before resolving those relationships. Researcher identity and institution matching alone are insufficient: the correction links candidates through specific project evidence plus shared organizational context, or shared procurement-reference evidence. Institution-level similarity alone does not merge candidates.

### MBE finalization contract failure

Retained MBE investigation responses placed dossier fields inside nested objects, while the finalization contract requires top-level fields. The protected synthesis path was already present but did not validate and repair malformed finalizer output with a bounded retry. Thus research completion and contract-valid dossier generation were not reliably distinguished. The retained nested response shapes are represented in the new regression cases. A single correction attempt is allowed; a second invalid response is returned as an explicit finalization error rather than marked successful.

## C. Implementation summary

| Area | Files and functions | Change |
|---|---|---|
| Bounded optional enrichment | [`paper_intelligence.py`](../../backend/app/research_harness/paper_intelligence.py), `run_bounded_paper_intelligence`, `_run_isolated_command`, `run_paper_intelligence` | Broad extraction runs in a separate process group. Timeout sends TERM, then KILL, and waits for process reaping. Atomic progress contains completed records and prepared source evidence. Result status distinguishes completed, partial/malformed, failed, and timed out; in-flight usage is explicitly unknown. |
| Pipeline ordering and evidence | [`canonical_pipeline.py`](../../backend/app/research_harness/canonical_pipeline.py), `run_scientra_v1_pipeline`, `_retrieve_known_author_publications`, `_validator_prior_summary`, `_build_dossier` | Exact-author retrieval and identified-researcher investigation precede broad extraction. Only unresolved researcher candidates need broad enrichment. Topic evidence is separately marked unattributed; only successfully parsed extraction records are treated as completed scientific records. Status and evidence are propagated to validator context and dossier. |
| Opportunity consolidation | [`canonical_pipeline.py`](../../backend/app/research_harness/canonical_pipeline.py), `consolidate_opportunity_aliases`, `_opportunity_alias_link` | Evidence-linked aliases consolidate before deep-investigation capacity is allocated. Associated contacts, publication records, evidence URLs, and consolidation rationale are retained. Conflicting screen fields are conservatively cleared. Other candidates can use the freed capacity. |
| Output contract recovery | [`hermes_runner.py`](../../backend/app/research_harness/hermes_runner.py), `_finalize_when_needed` | Malformed output receives one bounded no-tool repair request. Usage from both attempts is accumulated. A second malformed response or failed call remains a failure. Synthesis does not rewrite the research-completion state. |
| Typed persistence surface | [`opportunity_models.py`](../../backend/app/research_harness/opportunity_models.py) | Added explicit enrichment status, associated researcher, consolidation evidence, and unattributed topic evidence fields for seed/dossier propagation. No migration was introduced. |

Previously implemented publication persistence, publication-time affiliation, validator propagation, generic product support, and protected synthesis were inspected and reused; they were not reimplemented.

## D. Before and after

| Failure case | Before | Corrected behavior and evidence |
|---|---|---|
| Sputtering/Korvus extraction | Inline batch `run_conversation()` could hold all later investigation indefinitely. | Candidate workers for identified researchers complete before optional broad extraction starts. The optional worker has a hard deadline and its process group is terminated/reaped. Deterministic timeout and evidence-retention tests pass. |
| Kannur and CUHP aliases | Three aliases could occupy three of five promotion slots. | Retained-case deterministic fixtures group the supported same-procurement and same-programme aliases into one opportunity while preserving each researcher/contact. A distinct funded programme at the same institution remains separate; freed slots go to other eligible candidates. |
| MBE malformed finalization | Nested final response could fail the dossier contract without recovery. | The retained response shapes are covered by deterministic tests; one repair response is accepted only if top-level structure validates. Failure remains explicit after the retry limit. |

These are deterministic regressions based on retained cases. They are not a rerun of the full retained scientific populations and do not constitute live pipeline verification.

## E. Verification matrix

| Acceptance area | Status | Evidence / limit |
|---|---|---|
| Stalled optional extraction releases the pipeline worker | **Verified** | `test_paper_intelligence.py`: timeout returns and process group is reaped. |
| Identified researchers reach investigation without broad success | **Partially verified** | Pipeline reordered to investigate identified seeds before extraction; focused suite passes. No new live end-to-end call. |
| Unresolved candidates retain bounded scientific enrichment | **Partially verified** | Bounded worker remains enabled for unresolved candidates; no live provider run. |
| Partial evidence survives failure and is not silently verified | **Verified** | Atomic progress and malformed-status tests; source-only evidence remains partial/unattributed. |
| Validator receives accurate status and evidence scope | **Partially verified** | Deterministic prompt/dossier propagation regressions pass; no live validator call in this task. |
| One candidate failure does not stop unrelated investigations | **Partially verified** | Per-candidate existing worker boundary is retained; focused regression tests pass, but no new multi-candidate live run. |
| Execution budgets/cancellation remain enforceable | **Partially verified** | Existing ledger/candidate budgets retained; timeout kill/reap demonstrated. Provider budget interaction was not exercised live. |
| Kannur aliases occupy one opportunity; distinct opportunities fill slots | **Verified** | Retained-case regression fixtures cover aliases, a separate project, and replacement candidates. |
| CUHP DREAMS aliases occupy one opportunity | **Verified** | Retained-case regression fixture covers the three project aliases and preserved contacts/evidence. |
| Institution-only matches remain distinct; researchers/evidence retained | **Verified** | Deterministic consolidation tests cover same-institution different projects and provenance retention. |
| Priority and capacity after consolidation | **Verified** | Slot-allocation fixture verifies unique candidates fill released positions; existing screen-priority tests remain green. |
| Completed/partial/failed research distinguished from synthesis and qualification | **Partially verified** | Bounded repair behavior and current typed states tested; full live state-machine handoff not rerun. |
| Malformed finalizer output receives bounded recovery | **Verified** | Nested retained MBE shapes and failed-retry behavior covered by regression tests. |
| Publication-time/current affiliation, commercial claims, contradiction propagation, attribution/DOI/provenance | **Partially verified** | Existing tests and implementation were retained; full criterion-by-criterion live revalidation was outside this task. No new claims of current employment, installed equipment, active funding, procurement, or intent were made. |
| MBE retained failure regression | **Verified** | Regression inputs reproduce the nested contract shapes from the retained MBE failure; this is deterministic, not a live replay. |
| Complete backend suite | **Verified** | 609 passed, 64 skipped, 5 warnings, 4 subtests passed. Skips require disposable PostgreSQL or absent historical fixtures. |
| Lint, formatting, diff checks | **Partially verified** | Changed-file Ruff `F` checks and `git diff --check` pass. Repository Ruff/format checks report pre-existing repository-wide findings; no broad autoformat was applied. |
| Live discovery-to-dossier integration | **Pending live verification** | No live smoke test or commercial run was authorized/performed during this correction. |

## F. Execution and resource accounting

- New live model calls: **0**; provider token use: **0** for this correction.
- Search-provider, fetch, and external-service calls: **0**.
- External costs: none incurred by the correction; historical campaign/provider costs are not re-estimated here.
- Verification: focused correction suite 44 passed; full backend suite 609 passed, 64 skipped, 5 warnings, 4 subtests passed. The final full run took 8.87 seconds.
- Runtime: Python 3.12.13, pytest 9.2.0, Ruff 0.17.6. The timeout test uses a local synthetic stalled process. No live provider smoke test was performed.
- Raw commands and outputs are retained in [`engineering-correction-2026-12-04.log`](verification/engineering-correction-2026-12-04.log). Repository-wide Ruff reports 851 existing findings and the formatter check reports 24 files needing formatting; changed-file `F` lint and whitespace checks pass. No bulk formatting was applied.

## G. Repository state

At start: branch `codex/keenable-tinyfish-retrieval`, commit `d8e9860726481de595140ff2c222ced1ad8c9457`; branch matched its origin tracking ref. `main` and `origin/main` were both `4c952e38da1ad4401356c1a3f7b05cb669fd8cc5`. The user-owned untracked `inputs/` directory was left intact. No other implementation or research agent was active in the checkout.

Implementation closure commit: `00aa1812b0acd40d6a5cbeff17aebc6d3e2df8d8`, pushed to `origin/codex/keenable-tinyfish-retrieval`; local and remote refs matched after push. The branch is otherwise clean. The pre-existing untracked `inputs/` directory remains intact and unmodified. `main` and `origin/main` remain at `4c952e38da1ad4401356c1a3f7b05cb669fd8cc5`.

## H. Remaining risks and architecture-freeze recommendation

The three fixes remain locally verified, but there is no new live integrated run combining timeout, per-candidate continuation, validator propagation, and final dossier generation. Database-backed tests and historical population tests that require absent fixtures were skipped. The project-wide Ruff and formatter findings are broader pre-existing debt; changed-file undefined-name/import lint is clean. Evidence-based consolidation can still miss an alias if its source omits useful project or procurement identifiers; uncertain relationships deliberately remain separate.

Freeze architecture expansion for this baseline: the correction adds no orchestration framework, provider, database abstraction, or broad scoring system. Keep the corrected design stable during the next bounded evaluation, while treating integrated live reliability as a gate to evaluate—not as already proven.

## I. Proposed next commercial experiment (not executed)

Compare the corrected existing pipeline against a simplified direct agentic research baseline using the same manufacturer brochures, geographic scope, commercial objectives, research budget, and evaluation rubric. Score discovery relevance, freshness, scientific application understanding, evidence quality, commercial relevance, opportunity uniqueness, actionability, unsupported conclusions, execution reliability, cost per useful opportunity, and total research effort. The direct baseline was not implemented or run in this assignment.
