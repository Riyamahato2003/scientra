# Verification artifacts

Environment: macOS 27.2 arm64; Python 3.12.13 from `backend/.venv`; branch `feat/scientra-v2`; source revision `9f285cf525bc001c1b34e5571296705ce9dc4a0a` before the correction commit. No database URL or historical fixture roots were configured.

| Command | Exit | Result |
|---|---:|---|
| `cd backend && .venv/bin/pytest -q tests/test_scientra_v2_model_transport.py tests/test_scientra_v2_product_profile.py tests/test_scientra_v2.py tests/test_scientra_v2_integration.py` | 0 | 47 passed; see `focused-pytest.txt`. |
| `cd backend && .venv/bin/pytest -q -rs` | 0 | 683 passed, 64 skipped, 5 warnings, 4 subtests; see `backend-pytest.txt`. The skips require unavailable PostgreSQL or historical fixtures. |
| `backend/.venv/bin/ruff check backend/app/scientra_v2 backend/run_scientra_v2.py backend/tests/test_scientra_v2_model_transport.py backend/tests/test_scientra_v2_product_profile.py backend/tests/test_scientra_v2_integration.py evaluations/scientra_v2/root_cause_diagnostics_2026-12-04/*.py` | 0 | See `ruff-focused.txt`. |
| `ruff check --ignore E501 backend/app/research_harness/product_profile.py` | 0 | Other rules pass; inherited long-line findings are separately recorded. See `ruff-product-profile.txt`. |
| `backend/.venv/bin/ruff format --check backend/app/scientra_v2 backend/app/research_harness/product_profile.py backend/run_scientra_v2.py backend/tests/test_scientra_v2_model_transport.py backend/tests/test_scientra_v2_product_profile.py backend/tests/test_scientra_v2_integration.py evaluations/scientra_v2/root_cause_diagnostics_2026-12-04/*.py` | 0 | 18 files already formatted; see `ruff-format.txt`. |
| `backend/.venv/bin/python -m compileall -q backend/app/scientra_v2 backend/app/research_harness/product_profile.py backend/run_scientra_v2.py backend/tests/test_scientra_v2_model_transport.py backend/tests/test_scientra_v2_product_profile.py evaluations/scientra_v2/root_cause_diagnostics_2026-12-04/*.py` | 0 | Bytecode compilation passed. |
| `git diff --check` | 0 | No whitespace errors. |
| `backend/.venv/bin/ruff check --output-format concise backend` | 1 | Repository-wide check reports 832 findings, including pre-existing findings outside this change and 16 inherited line-length findings in `product_profile.py`; see `ruff-backend-full.txt`. |
| `backend/.venv/bin/ruff format --check backend` | 1 | 23 repository files would be reformatted; see `ruff-format-backend-full.txt`. |

The raw pytest files include actual progress, warnings, skip reasons and summary. No secrets or credentials are included.
