# Simplified research baseline — preflight blocker (4 December 2026)

## Outcome

Phase B was **not launched**. No live research search, fetch, model generation, baseline dossier, or independent validation was run. I stopped before baseline calls because the available runner could not enforce the aggregate call and token ceilings during execution. Accordingly, there is no canonical-versus-baseline quality result and no conclusion about architecture differentiation.

## Phase A completion

The offline accounting and identity corrections are complete in commit `dee5fd70b6680bd2a02668003c59108d0704232a` on `codex/keenable-tinyfish-retrieval`. Verification: 614 passed, 64 skipped, 5 warnings, 4 subtests; changed-file `ruff check --select F` and `git diff --check` pass. Details and raw output: [correction report](FINAL-ACCOUNTING-CORRECTIONS-2026-12-04.md) and [verification log](verification/final-accounting-corrections-2026-12-04.log).

## Capability check

- The local Hermes Agent CLI is installed and supports an isolated profile, a wall-clock `--run-budget`, a `--max-turns` ceiling, and a post-run `--usage-file` with model calls/tokens/cost.
- Source inspection confirms that the usage file is written after the one-shot run completes. It does not provide an in-flight cumulative token or API-call stop guard. `--max-turns` caps tool-calling iterations, not an exact total API-call count with retries/auxiliary calls. A 15-minute run cap alone would not prove compliance with the 750,000-token or 84-call limits.
- The Agent Reach command-line router is unavailable (`agent-reach` not found). Connected web search/extraction tools are accessible, but they do not provide an independent general-purpose research-agent execution with measurable/controllable model usage.
- The current supervising Codex context has already inspected canonical dossiers and retained candidate names. Running the baseline in this context would not satisfy the requirement to isolate baseline research from that history. A fresh Hermes profile could isolate memory/session context, but it would not solve the absent aggregate budget stop mechanism.
- The run’s proposed paid research-provider usage was to be avoided. Provider billing for alternative routes was not established, so I did not issue any external research calls.

## Budget accounting for this preflight

| Measure | Preflight use |
|---|---:|
| Research model calls | 0 |
| Research tokens | 0 |
| Search/fetch calls | 0 |
| Paid external research calls | 0 |
| Live research elapsed time | 0 |

The Hermes skill catalog/reference and local CLI help/source were inspected; these were capability checks, not baseline research.

## Baseline input spec (not submitted to an agent)

The intended isolated baseline brief would include only:

- `inputs/PREVAC-Sputtering-Systems-v1.0.pdf`
- Geography: India.
- Objective: discover and investigate the strongest evidence-backed commercial opportunities for PREVAC sputtering instrumentation.
- Qualification rules: scientific relevance is not purchase intent; funding is not an equipment budget; existing equipment/facility access and contradictory evidence must be checked; historical tenders are not current procurement; preserve dates, evidence scope and source provenance; do not fabricate missing facts.
- Deliverable: candidate population with selection/rejection reasons and up to two source-backed dossiers with independent evidence review.
- Proposed budgets: 15 minutes, 84 model calls, 750,000 reported tokens, two dossiers, and no paid research-provider requests without established billing.

This is only a proposed brief. It was not passed to any agent and includes no historical canonical names, scores, opportunities, or findings.

## Exact blocker and resume condition

The missing prerequisite is an isolated research execution route that can hard-stop before a request would exceed the aggregate token/API-call limits (including in-flight usage), while exposing measured final usage and confirmed provider billing route. Do not interpret an unbounded web-search session or a post-run ledger as proof of the specified caps. No further product run or baseline was attempted.
