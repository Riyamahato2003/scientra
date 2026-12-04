# Scientra V2 — Implementation Summary & Live Evaluation Readiness Gate

**Date:** 4 December 2026
**Branch:** `feat/scientra-v2` (branched from `codex/keenable-tinyfish-retrieval` at `6789436`)
**Baseline status:** `canonical_pipeline.py` and `main` are untouched; untracked `inputs/` and `evaluations/` artifacts are preserved.

## 1. Implementation Summary

Implemented an isolated Scientra V2 package at `backend/app/scientra_v2/` along with CLI (`backend/run_scientra_v2.py`), controlled comparison runner (`backend/run_v2_vs_canonical_eval.py`), and 25 deterministic regression tests (`backend/tests/test_scientra_v2.py`).

## 2. Verification & Regression Results

- **V2 Behavioral & Execution Regression Suite:** `backend/.venv/bin/python -m pytest backend/tests/test_scientra_v2.py -v` → **25 passed in 0.09s**.
  - Covers all 20 required behavioral regression cases (§28): expired grant + active research, basic equipment + advanced requirement, adequate existing equipment, repeated external facility dependence, external collaboration without gap, relevant paper without fit, newly established lab, relocated researcher, funded project without equipment budget, awarded procurement, institutional procurement without PI, shared equipment with multiple researchers, multiple opportunities in one institution, misattributed publication, technical engagement without buying intent, deferred opportunity with revisit conditions, contradictory evidence requiring hypothesis revision, blocked/failed tool preserving unknown, specialist timeout isolation, and shared aggregate budget exhaustion during parallel execution.
  - Also verifies canonical isolation, dynamic 24-month window calculation, compact context builders, deterministic evidence citation stripping, and heuristic brochure loading.
- **Full Backend Test Suite:** `cd backend && .venv/bin/python -m pytest -q` → **661 passed, 64 skipped, 5 warnings, 4 subtests passed in 9.13s**.
- **Lint (`ruff check`):** Passed with **0 errors** on `backend/app/scientra_v2`, `backend/run_scientra_v2.py`, and `backend/run_v2_vs_canonical_eval.py`.
- **CLI Dry-Run Smoke Test:** `backend/.venv/bin/python backend/run_scientra_v2.py --brochure "inputs/Korvus Brochure 2026.pdf" --product-key korvus_hex --out-dir /tmp/scientra_v2_dry_run_check` → exited 0 and wrote `v2_state.json`.

## 3. Resource Enforcement Evidence

- `V2ExecutionBudget` (`backend/app/scientra_v2/budget.py`) enforces pre-transport reservations (`request_bytes + 256 + max_output_tokens`) under `threading.RLock` + `fcntl.flock`, shared across coordinator, concurrent specialists, verifier, and tool calls (`reserve_tool_call`).
- Verified in `test_case_20_shared_aggregate_budget_exhausted_during_parallel_execution`: when `max_calls=2` is hit mid-batch during `delegate_batch`, the coordinator catches `BudgetExceeded`, stops gracefully with `status="partial"` and `execution_status="budget_exhausted"`, and preserves partial state.

## 4. Known Limitations & Remaining Blockers

1. **Controlled live LLM & retrieval evaluation not yet executed in this session:** Deterministic tests use scripted ports and synthetic fixtures; live Hermes + Keenable/TinyFish/OpenAlex end-to-end V2 execution has not been run yet (gated by owner authorization).
2. **External provider billing:** Hermes reports token counts when available (`usage_unknown` otherwise), but actual external invoice cost is not exposed via the local API.

## 5. Proposed Live Evaluation Configuration (Readiness Gate)

Before authorizing a live V2 campaign, run a bounded single-product smoke evaluation using:
- Product: `inputs/Korvus Brochure 2026.pdf` (`--product-key korvus_hex`) or `inputs/PREVAC-Sputtering-Systems-v1.0.pdf`
- Budget caps: `--max-calls 24 --max-tokens 180000 --max-tool-calls 60 --max-wall-seconds 900`
- Command: `backend/.venv/bin/python backend/run_scientra_v2.py --brochure "inputs/Korvus Brochure 2026.pdf" --product-key korvus_hex --out-dir evaluations/scientra_v2/live_smoke_01 --execute-model`
- **Stopped at live evaluation readiness gate pending owner authorization.**
