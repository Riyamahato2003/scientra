# Experimental Hermes research harness evaluation

Date: 3 December 2026

Branch: `exp/hermes-harness-eval`
Status: implementation corrections committed for review; end-to-end scientific and commercial acceptance remains incomplete.

## Scope and outcome

This experimental branch was used to investigate the request in the supplied assignment: improve adaptive retrieval and evidence handling, run blinded historical cases, compare against prior runs, and report whether the harness is ready for further use. Main was not modified. Existing artifacts under `evaluations/v1_runs/` were retained and not overwritten.

The changes address several observed defects in the local harness, but live provider failures and an interrupted follow-up run prevented a valid historical benchmark or a live diagnostic from being completed. No new researcher, opportunity, or buying intent is established by this evaluation. The branch is not accepted as scientifically or commercially validated and is not production ready.

## Baseline evidence inspected

The retained baseline artifacts in `evaluations/v1_runs/` show:

- The 30 April 2026 blind Praveen case contained 9 seeds and 9 dossiers, but none met outreach priority 70 or the qualification threshold. Some attribution relied on unrelated or uncertain affiliations.
- Three live product runs contained 22 dossiers total (PREVAC MBE 10, PREVAC sputtering 8, Korvus 4). One dossier reached outreach priority 70; none reached buying confidence 80. The high-priority Jinu Job dossier described existing PREVAC MBE capability and no substantiated incremental equipment rationale, while the validator recorded `scientific_relevance_without_buying_rationale` and `uncertain_financial_capacity`. This exposed an inconsistent score/stage outcome.
- Historical April and June runs and strategy comparisons were preserved. They are not treated as evidence that current web pages were historically available at the respective cutoff.
- Previous runs consumed approximately 5.8 million model tokens. The corrected 30 April run below consumed 194,624 tokens but made no progress because the search providers failed.

## Changes made

- The central planner now selects an initial strategy, observes actual tool output, records a decision trace, and chooses a follow-up direction or stops. The next strategy prompt receives the prior objective and result.
- Candidate promotion now uses a deterministic evidence ranking and writes a waterfall record rather than promoting by list position.
- Observations and account evidence are scoped to an opportunity ID, preventing one product opportunity's evidence from silently being reused for another. Opportunity IDs are threaded through workers and validators.
- Historical evidence requires structured availability and verified pre-cutoff archival snapshots. A publication date or an event date mentioned in prose is not enough. Unverified/current pages are quarantined; post-cutoff material is excluded.
- Paper intelligence is integrated into the canonical run for a bounded set of top candidates, with exact author/institution matching before attachment. Historical runs skip current affiliation snapshots.
- Provider failure/access denial metrics and enrichment usage are surfaced in run ledgers. Outreach scores are capped when existing equivalent equipment lacks expansion evidence (39) or scientific relevance lacks buying rationale (49), and score breakdowns are rescaled consistently.
- Regression coverage was added for planner adaptation, deterministic ranking, opportunity isolation/persistence, temporal admissibility, archival reads, and the commercial caps.

Requirements mapping: these are local corrections relevant to the research harness, evidence integrity, opportunity qualification, and evaluation concerns in CP5/CP6/CP10. They do not establish completion or acceptance of those checkpoints, the broader L1–L6 requirements, all assignment experiments, or the remaining CPs.

## Corrected historical run

Run directory: `evaluations/v1_runs/corrected_architecture_2026-12-03/blind_historical/praveen_cutoff_2026-04-30/` (ignored local evaluation artifacts; retained as generated).

- Product: PREVAC MBE; geography: India; cutoff: 30 April 2026; prompts did not include known buyer names.
- Result: 0 raw seeds, 0 dossiers, no temporal evidence items. Historical status: `not_validated_no_dossiers`.
- Adaptive behavior: the planner chose emerging-demand-first; after observing five provider-stop results it chose researcher-first; after the same failure pattern it stopped. This verifies the local decision trace/adaptation path, not successful evidence-guided discovery.
- Parallel Search: 21 calls, 21 failures. Exa: 21 calls, 21 failures. OpenAlex: 16 calls, 0 reported failures. Direct fetch: 0 calls. Total ledger: 42 failed calls, 194,624 model tokens, 211.5 seconds elapsed.
- Scientific enrichment was skipped because the historical temporal snapshot was unverified. The empty output is a provider failure and a conservative evidence gate, not evidence that no relevant Indian researchers or opportunities existed.

The 1 April 2026 retry was interrupted after it stalled before planner/retrieval output. Only the product profile and a partial ledger were produced; no pipeline report or candidate result exists. It is classified as interrupted, not as a completed zero-result run. The remaining cutoff scenario and the requested bounded live diagnostic were not run after provider availability failed. No valid historical recall, ranking, advancement interval, or empirical temporal false-accept/reject rates can be calculated. Temporal tests are synthetic contract cases only.

## Commands and results

Run from `backend/`:

| Command | Result |
|---|---|
| `.venv/bin/pytest -q -rs` | 534 passed, 64 skipped, 5 warnings, 4 subtests passed (10.34s). Skips require a disposable migrated PostgreSQL database or retained/frozen evaluation corpora/artifacts unavailable in this checkout. |
| `.venv/bin/ruff check --select F,E9` on changed Python modules/tests | Passed. |
| `.venv/bin/python -m compileall -q app/research_harness app/commercial` | Passed. |
| `.venv/bin/ruff check .` | Failed with 596 findings, predominantly pre-existing line-length and style findings across the repository. |
| `.venv/bin/ruff format --check .` | Failed: 21 files would be reformatted; no mass-formatting was applied. |

The full lint and format failures are recorded as repository baseline limitations; the touched files pass the focused checks above. The live search integrations remain unverified because the two search providers failed during the corrected historical run.

## Remaining work and review gate

- Restore/diagnose Parallel Search and Exa provider availability, then perform a tightly bounded live diagnostic before spending tokens on the remaining full run matrix.
- Re-run all blinded cutoffs and the held-out cases with verified archival snapshots. Preserve original artifacts and report per-case evidence provenance, ranking, qualification, cost, and failure rates.
- Complete the assignment's remaining strategy/product comparisons and independently review dossier relevance, affiliation attribution, buying rationale, and compliance boundaries.
- Run database-backed persistence tests and corpus-backed CP2/CP4/CP5 checks with the required disposable database and read-only fixture bundles.
- Have an owner review the implementation and evaluation limitations before authorizing the next checkpoint. No merge, deployment, or checkpoint acceptance is implied.

## Files changed

Implementation: `backend/app/commercial/adaptive_qualification.py`, `backend/app/research_harness/adaptive_planner.py`, `canonical_pipeline.py`, `hermes_gateway.py`, `hermes_runner.py`, `hermes_validator.py`, `opportunity_models.py`, `paper_intelligence.py`, and `web.py`.

Tests: `backend/tests/test_v1_architecture_corrections.py`, `test_hermes_gateway_and_qualification.py`, and `test_scientra_v1.py`.

Documentation: this report and the status row in `docs/checkpoints/README.md`.
