# Scientra V2 — Adaptive Multi-Agent Scientific Commercial Intelligence Architecture

**Status:** Isolated experimental implementation ready for controlled evaluation; stopped before unrestricted live commercial execution.
**Baseline preserved:** `backend/app/research_harness/canonical_pipeline.py` is unchanged and does not import `scientra_v2`.

## 1. Architecture Overview

Scientra V2 replaces the canonical waterfall's rigid score/top-N/slot allocation with a **coordinator-led, evidence-driven, hypothesis-driven** research organization:

```mermaid
flowchart TB
  B[Manufacturer Brochure PDF/HTML] --> P[ProductCapabilityProfile]
  P --> C[Primary Research Coordinator]
  C <--> S[(ResearchStateV2: Account-Centric Entities, Claims, Evidence Ledger)]
  C -->|Direct Retrieval| T[ScientraV2Tools -> ScientraRetrievalGateway]
  C -->|Dynamic Delegation / Bounded Concurrency| D[Specialist Workers: 10 Logical Capabilities]
  D --> T
  T --> S
  D --> S
  C -->|Stop & Synthesize| G[Deterministic Gates: Provenance + L1-L5 Policy]
  G --> V[Independent Claim Verifier]
  S --> V
  V --> O[Customer-Facing OpportunityDossierV2 + Deferred/Revisit List]
  EB[V2ExecutionBudget: Shared Pre-Transport Lock] -. enforces .-> C
  EB -. enforces .-> D
  EB -. enforces .-> V
  EB -. enforces .-> T
```

## 2. Reused vs Newly Implemented Components

### Reused Infrastructure
- `ProductCapabilityProfile` and `build_product_profile_from_brochure` (`backend/app/research_harness/product_profile.py`)
- `ScientraRetrievalGateway`, `TaskStore`, `ObservationStore`, `WebResearch`, `KeenableTinyFishProvider`, `DirectFetcher`, `OpenAlexClient`
- `DecisionJournalStore` (`backend/app/research_harness/opportunity_models.py`)
- Hermes `AIAgent` hardened request transport pattern (`hermes_runner.py`, `adaptive_controller.py`)

### Newly Implemented (`backend/app/scientra_v2/`)
- `models.py`: Account-centric entities (`AccountRecord`, `ResearcherRecord`, `EquipmentAsset`, `FundingRecord`, `ProcurementRecord`, `PublicationRecord`, `CollaborationRecord`, `ClaimRecord`, `OpportunityRecord`), `CoverageTracker`, `SpecialistTask`, `SpecialistResult`, `CoordinatorAction`, `CoordinatorDecision`, `OpportunityDossierV2`, `RecommendedSalesAction`, `VerificationResultV2`, `ResearchStateV2`, and `compute_dynamic_window_start()`.
- `budget.py`: `V2ExecutionBudget` — thread-safe, process-locked (`fcntl.flock`) pre-transport reservation ledger shared across coordinator, concurrent specialists, verifier, and tool calls. Never refunds failed or unknown-usage calls.
- `tools.py`: `ScientraV2Tools` — wraps `ScientraRetrievalGateway` with tool-call budget reservation and automatic `EvidenceItem` persistence (preserving `source_date`, `retrieved_at`, `evidence_scope`, `status`, `excerpt`, `content_sha256`).
- `context.py`: `build_coordinator_context`, `build_specialist_context`, `build_verifier_context` — compact, selective context projection that avoids dumping raw full-text corpora into every turn while preserving material claims and contradictions.
- `prompts.py`: Product-agnostic `COORDINATOR_SYSTEM_INSTRUCTIONS`, `SPECIALIST_ROLE_GUIDANCE` (for all 10 logical capabilities), and `VERIFIER_INSTRUCTIONS`.
- `coordinator.py`: `run_scientra_v2()` adaptive loop, single and bounded-concurrency batch specialist delegation (`ThreadPoolExecutor`), specialist timeout/failure isolation, entity/claim merging, `enforce_deterministic_gates()` (provenance + L1–L5 policy, forbidding AI L6 assignment), and independent verification orchestration.
- `hermes_adapter.py`: `HermesCoordinatorModel`, `HermesSpecialistWorker`, `HermesVerifier` backed by `_HermesTurnTransport` (`max_retries=0`, `_api_max_retries=1`, no fallback/auto-recovery, bounded 1-retry JSON repair).

## 3. Shared Research State & Commercial Methodology

- **No mechanical commercial scoring:** `score_seed_for_promotion()`, `_screen_priority_score()`, weighted sums, and top-N cutoffs are absent from `scientra_v2`.
- **Account-centric:** Multiple opportunities can exist within one institution; multiple researchers can link to one shared-equipment opportunity.
- **Temporal intelligence:** Dynamic 24-month lookback computed from `evaluation_date`; `source_date` and `retrieved_at` are strictly separated; expired grants do not imply current inactivity.
- **Qualitative dimensions:** `scientific_relevance`, `capability_gap_confidence`, `buying_confidence`, `outreach_value`, and `evidence_confidence` are evaluated independently without weighted summation.
- **L1–L6 deterministic gate:** `L5` requires an open/active `ProcurementRecord`; `L4` requires documented equipment demand or sanctioned equipment budget; `L3` requires verified active/announced funding; AI can never assign `L6`.

## 4. Entry Points

- CLI: `backend/run_scientra_v2.py` (defaults to `--dry-run`; requires `--execute-model` for live execution).
- Evaluation comparison: `backend/run_v2_vs_canonical_eval.py` (controlled reasoning comparison against canonical/V1 instructions under matched `V2ExecutionBudget`).
