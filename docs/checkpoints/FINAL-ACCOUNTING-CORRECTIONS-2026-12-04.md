# Final accounting corrections — 4 December 2026

## Scope

This offline correction phase addresses only the waterfall omission, researcher placeholder identity handling, and report count/yield defects observed in the bounded Sputtering run. No canonical live campaign ran in this phase.

## Changes

| Area | Files / functions | Result |
|---|---|---|
| Waterfall completeness | `canonical_pipeline.py`: `_deferred_waterfall_seeds`, `_append_consolidated_alias_rows`, promotion waterfall assembly | Deferred rows now exclude alias IDs only; canonical representatives remain ranked and retain their selected/promoted/deferred disposition. Consolidated aliases each point to the canonical ID. Regression uses the retained 30-seed run and asserts 30 unique IDs, with 28 canonical opportunities and two aliases. |
| Researcher identity | `population_pipeline.py`: `classify_researcher_identity`; `canonical_pipeline.py`: consolidation preference, publication lookup/attribution, prompt labels, investigator routing, task labels, validator/dossier names; `adaptive_planner.py`: exclusions and account-key selection | Empty and placeholder names classify as `unresolved`; plausible names remain `candidate_name_unverified`, never independently verified by presence alone. Placeholders do not drive author lookup, identified-worker routing, attribution or representative preference. Facility/lab/institution context remains available to unresolved investigation. |
| Stage reporting | `canonical_pipeline.py`: `_candidate_stage_counts`, final report and completion line | `raw_seeds` is pre-consolidation; `consolidated_opportunities`, screened candidate count, and promotions are separate. `screened_in` now reports screen count for legacy consumers. |
| Strategy accounting | `adaptive_planner.py`: `_record_strategy_yield`, `PlannerResult.strategy_invocation_yields` | Repeated strategies accumulate unique opportunity contributions; each invocation also records the raw model row yield and its unique contribution count. |
| Deterministic regressions | `backend/tests/test_v1_architecture_corrections.py` | Covers placeholder classifications/routing/consolidation preference, full retained-population waterfall identity coverage, separate counts, and repeated strategy yields. |

## Verification

Actual final-source commands and output are retained in [final-accounting-corrections-2026-12-04.log](verification/final-accounting-corrections-2026-12-04.log).

- Focused architecture correction tests: **48 passed**.
- Complete backend suite: **614 passed, 64 skipped, 5 warnings, 4 subtests passed**.
- Changed-file Ruff undefined-name/import checks (`ruff check --select F`): **passed**.
- `git diff --check`: **passed**.
- Full changed-file Ruff default check: **not clean; 415 findings**, primarily pre-existing line-length/style findings in the touched modules. No repository-wide autoformat was applied; all newly added lines were manually wrapped below the configured 100-character line length.

## Limits

These tests use retained and deterministic fixtures. They do not imply a live pipeline replay, nor independently verify every raw discovery ID outside the retained Sputtering dataset. Production architecture and provider configuration are unchanged.
