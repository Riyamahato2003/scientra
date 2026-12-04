# Scientra V2 — Implementation & Live Readiness Correction Report

**Date:** 4 December 2026
**Branch:** `feat/scientra-v2`
**Baseline status:** `canonical_pipeline.py` and `main` are untouched; untracked `inputs/` and historical `evaluations/` artifacts are preserved.

## 1. Confirmed Integration Defects & Corrections

| # | Defect Found in Audit | Correction Implemented |
|---|---|---|
| 1 | `run_scientra_v2.py` passed incompatible constructor kwargs to `WebResearch` and `ScientraRetrievalGateway`, and `tools.py` only parsed `"results"` rather than `"hits"` from `web_search`. | Added `backend/app/scientra_v2/runtime.py` (`build_v2_retrieval_gateway`) matching the production initialization pattern (`KeenableTinyFishProvider`, `DirectFetcher`, `OpenAlexClient`, `WebResearch`, `ObservationStore`, `_LockedAppendJournal`, `ScientraRetrievalGateway`). Updated `tools.py` to parse both `"hits"` and `"results"`. |
| 2 | `ScientraV2Tools.execute()` mutated shared `gateway.current_opportunity_id`, creating a cross-opportunity attribution race under concurrent `delegate_batch` execution. | Replaced shared mutation with `_scoped_gateway(opportunity_id)` (`copy.copy(self.gateway)` with isolated `current_opportunity_id`), keeping `ObservationStore`, `Journal`, and `WebResearch` thread-safe. |
| 3 | `ThreadPoolExecutor` context manager in `coordinator.py` called `shutdown(wait=True)`, blocking indefinitely on hung specialist threads; `Hermes` transport lacked per-request deadline propagation. | Replaced `with ThreadPoolExecutor` with `concurrent.futures.wait(..., timeout=remaining)` against a shared `batch_deadline` and `pool.shutdown(wait=False, cancel_futures=True)`, detaching hung threads and recording `timed_out`. Propagated `deadline` and `cancelled` into `_HermesTurnTransport` and `ScientraV2Tools`. |
| 4 | Brochure LLM extraction in `run_scientra_v2.py` ran before `V2ExecutionBudget` creation, and Hermes could trigger continuation/summary calls outside `_build_api_kwargs`. | Constructed `V2ExecutionBudget` and `_HermesTurnTransport` before brochure LLM extraction (`load_product_profile(..., transport=transport)`). Added a second transport fence directly on `client.chat.completions.create`, plus `over_budget_usage` blocking in `V2ExecutionBudget.reserve()`. |
| 5 | Independent verifier findings were stored in `state.verifications` without enforcing contradictions/downgrades on dossiers, cross-opportunity evidence was not filtered, and `requested_checks` could not return to the coordinator. | Added `_apply_verifier_enforcement()` (downgrading `L4`/`L5` and `direct_purchasing_opportunity` on contradicted/unresolved buying claims), opportunity-scoped evidence filtering + evidence-backed qualification checks in `enforce_deterministic_gates()`, and bounded coordinator revisit for `requested_checks`. |
| 6 | `context.py` sliced `evidence_ledger[-30:]`, risking eviction of older material evidence, and truncated entity dicts. | Prioritized material evidence referenced by claims, equipment, funding, procurement, publications, and opportunities first (`_material_evidence_ids`), exposed `omitted_evidence_ids_available_via_read_source`, preserved all deferred opportunities and claim revisions, and included `evidence_added` scopes in `recent_specialist_results`. |
| 7 | Budget/deadline exhaustion mid-run could exit with `dossiers=[]`. | Added `_synthesize_partial_dossiers(state)` in `run_scientra_v2()` `finally` block so accumulated opportunities, claims, and evidence produce `synthesis_status="partial"`, `verification_status="not_run"`, `status="partial"` dossiers. |

## 2. Verification & Test Results

- **Focused V2 Behavioral + Integration Suite (`test_scientra_v2.py` + `test_scientra_v2_integration.py`):** **32 passed in 1.34s**.
  - Includes `test_live_bootstrap_path_with_mocked_network_boundary` (exercising `bootstrap_live_v2_components` -> real `KeenableTinyFishProvider`, `DirectFetcher`, `WebResearch`, `ScientraRetrievalGateway`, `ScientraV2Tools`, and `Hermes*` adapters with network-boundary mocks).
  - Includes `test_concurrent_specialists_do_not_contaminate_opportunity_ids` (reproducing the `search_author_publications` race across two threads and verifying `ObservationStore.by_opportunity` isolation).
  - Includes `test_batch_deadline_detaches_hung_specialist_without_blocking` (a 4.0s hung specialist detached in `< 1.5s` under `specialist_timeout_s=0.15`).
- **Complete Backend Suite (`cd backend && .venv/bin/python -m pytest -q`):** **668 passed, 64 skipped, 5 warnings, 4 subtests passed in 10.31s**.
- **Lint (`ruff check` on `backend/app/scientra_v2`, `backend/run_scientra_v2.py`, `backend/run_v2_vs_canonical_eval.py`):** **All checks passed**.

## 3. Resource Enforcement & Transport Fence Evidence

- In `evaluations/scientra_v2/reasoning_eval_01/` (`max_calls=4`, `max_tokens=60,000`):
  - Hermes hit `finish_reason='length'` on Case 1 (`canonical_v1_instructions`) and attempted an automatic continuation call (`Requesting continuation (1/4)`).
  - Our `fenced_create` wrapper intercepted and reserved `reservation_id: 2` before transport.
  - When Case 2 (`scientra_v2_coordinator`) attempted a 5th call, `V2ExecutionBudget.reserve()` raised `BudgetExceeded("model call ceiling reached")`, proving hard enforcement at `max_calls=4` across hidden Hermes continuations.

## 4. Controlled Reasoning Comparison Results

- Artifact: `evaluations/scientra_v2/reasoning_eval_02/v2_vs_canonical_comparison.json` (`max_calls=6`, `max_tokens=90,000`; 5 calls reserved, 52,780 tokens reserved, 7,873 actual tokens reported, 0 unknown usage calls, `over_budget_usage=false`, 55.84s).
- **Case 1 (Expired 2020 grant + 2026 RF multilayer oxide abstract + 2024 shared DC catalogue):** `scientra_v2_coordinator` separated `observed_facts`, `scientific_inference`, and `commercial_hypothesis`, treated the 2020 grant as historical only, focused its `next_question` on whether the shared DC system limits the current RF multilayer workflow, assigned `L2`, and preserved 5 material uncertainties.
- **Case 2 (New 2025 battery-interface group + funded programme without equipment budget):** `scientra_v2_coordinator` avoided equating programme funding with an equipment budget, asked whether thin-film fabrication is planned and what facility access exists, and assigned `L2` (low-pressure technical discovery, not purchase intent).

## 5. Remaining Limitations & Live Readiness Recommendation

1. Live retrieval against real Keenable/TinyFish/OpenAlex endpoints has not been executed yet (gated by owner authorization).
2. `Hermes` continuation calls still count against `max_calls` when `max_output_tokens` is hit (1,200–1,600 tokens); budget sizing for live runs should account for occasional continuations.
3. **Readiness recommendation:** Scientra V2 is **ready for a bounded single-product live smoke evaluation** (`--max-calls 24 --max-tokens 180000 --max-tool-calls 60 --max-wall-seconds 900`) upon owner authorization. Stopped at the live commercial evaluation gate.
