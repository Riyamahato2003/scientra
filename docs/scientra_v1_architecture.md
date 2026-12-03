# Scientra V1 — Hybrid Agentic Scientific & Commercial Intelligence Architecture

## 1. Before-and-After Architecture Comparison

| Dimension | Previous Experimental Architecture | Scientra V1 Hybrid Architecture |
|---|---|---|
| **Product Input** | Hardcoded 3-line `PRODUCT_SPECS` summaries in `hermes_runner.py` | Brochure-driven `ProductCapabilityProfile` (`product_profile.py`) extracting models, techniques, materials, vacuum/temp/sample specs, and separating standard / optional / custom / unsupported capabilities |
| **Discovery Strategy** | Disconnected `population_pipeline.py` (fixed paper/signal queries) vs `hermes_runner.py` (3 fixed lanes) vs `adaptive_scout_comparison.py` | Unified `adaptive_planner.py` selecting across Strategies A (Researcher-first), B (Emerging-demand-first), C (Funding-first), D (Infrastructure-first), and E (Agent-generated) with Indian institutional coverage tracking |
| **Unit of Intelligence** | Researcher-institution pair (`account_key`) | Opportunity-centric `OpportunitySeed` and `OpportunityDossier` (`opportunity_models.py`) supporting multiple projects per PI, consortium roles (hub/spoke/purchaser/destination), and relocation |
| **Investigation Loop** | Single-shot investigation prompt | Hypothesis-driven cross-questioning loop (`canonical_pipeline.py`) persisting `ResearchDecisionRecord` steps via `scientra_record_decision` (`decision_journal.json`) |
| **Author Disambiguation** | Free-text OpenAlex/web searches causing name collisions | `scientra_search_author_publications` using `verify_openalex_author` + OpenAlex `author_id` + `to_publication_date` cutoff |
| **Commercial Scoring** | Single 0–100 buying potential score | Dual independent scoring: **Score A (Sales Outreach Priority, 30/25/25/20)** + **Score B (Buying Confidence, 20/30/35/15 with mandatory caps & 80/100 threshold)** + 9 explicit `OpportunityStage`s + `AcquisitionStrategy` (`buy_turnkey` vs `indigenous_build` vs `upgrade_component` vs `shared_facility`) |
| **Temporal Hygiene** | Partial year-only check on Parallel search only | Strict `before_date` cutoff across OpenAlex, Parallel, fallback Exa search, planner seeds, and observations, with `excluded_sources.jsonl` audit log |
| **Runtime & Accounting** | In-process sequential workers in `population_pipeline.py`; partial token tracking | Isolated subprocess workers (`--worker-json`) with `backend/.venv` Python 3.12 isolation, `TaskStore` resume, and incremental `ResourceLedger` (`resource_ledger.json`) by stage, strategy, and opportunity |

## 2. Canonical End-to-End Execution Path

Entry point: `python -m app.research_harness.canonical_pipeline --brochure <pdf> --product-key <key> --out-dir <dir>`

1. **Product Intelligence (`product_profile.py`)**: `extract_document` (up to 60 MB PDFs) -> LLM extraction into `ProductCapabilityProfile` (cached by brochure SHA-256).
2. **Level 1 — Adaptive Broad Discovery (`adaptive_planner.py`)**: Executes Strategies A–E, deduplicates into `OpportunitySeed`s, tracks 12 Indian institutional categories.
3. **Level 2 — Technical Screening (`canonical_pipeline.py`)**: Subprocess Hermes workers (`max_iters=4`, `timeout=55s`) reject only affirmative mismatches while retaining `uncertain`.
4. **Levels 3–4 — Targeted Enrichment & Hypothesis-Driven Cross-Questioning**: Subprocess Hermes workers (`max_iters=16`, `timeout=160s`) alternate between `scientra_search_author_publications`, `scientra_web_search`, `scientra_fetch_source`, `scientra_read_source`, `scientra_record_decision`, and `scientra_record_observations_batch`.
5. **Level 5 — Independent Validation (`hermes_validator.py`)**: Challenges weakest claims, checks indigenous builds, relocations, consortium attribution, and existing equipment; supports bounded backward reinvestigation (`allow_reinvestigate=True`).
6. **Level 6 — Dual Scoring & Dossier Synthesis**: Produces `dossiers.json`, `pipeline_report.json`, `decision_journal.json`, `resource_ledger.json`, and `excluded_sources.jsonl`.

## 3. Production Integration Assessment (Milestone H)

To connect the validated `canonical_pipeline.py` engine to the customer-facing brochure-upload application (`backend/app/workflow_execution.py` + PostgreSQL/pgvector + Next.js frontend):
1. **Brochure Upload API (`/v1/products`)**: Wire uploaded PDF storage (S3/local) to `build_product_profile_from_brochure` and persist `ProductCapabilityProfile` JSONB into PostgreSQL.
2. **Async Job Queue (`/v1/research-runs`)**: Enqueue `run_scientra_v1_pipeline` via PostgreSQL-backed worker leasing (`workflow_execution.py`), streaming `TaskStore`, `DecisionJournalStore`, and `ResourceLedger` updates to job status endpoints.
3. **Tenant Isolation & Auth**: Enforce organization-scoped RLS on `product_profiles`, `opportunities`, `evidence`, and `decision_journals` before any multi-tenant pilot.
4. **Dossier & Watchlist UI (`/v1/opportunities`)**: Surface dual scores (Outreach Priority vs Buying Confidence), 9 commercial stages, decision journal trail, and human sales confirmation (`L6`) feedback loop.
5. **LangGraph / Deep Agents Alignment**: Keep `canonical_pipeline.py` wrapped as a bounded LangGraph node/tool-orchestrated job if required by the production runtime contract, preserving subprocess isolation for Hermes workers.
