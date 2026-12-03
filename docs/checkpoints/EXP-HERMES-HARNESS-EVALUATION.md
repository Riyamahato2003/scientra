# Experimental Hermes research harness evaluation

Date: 3 December 2026

Branch: `exp/hermes-harness-eval`
Status: implementation corrections committed for review; end-to-end scientific and commercial acceptance remains incomplete.

## Scope and outcome

This experimental branch was used to investigate the request in the supplied assignment: improve adaptive retrieval and evidence handling, run blinded historical cases, compare against prior runs, and report whether the harness is ready for further use. Main was not modified. Existing artifacts under `evaluations/v1_runs/` were retained and not overwritten.

The changes address several observed defects in the local harness. Live provider failures and an interrupted follow-up run prevented a valid historical benchmark; a bounded live diagnostic did complete its pipeline with an incomplete, low-confidence dossier held for evidence. No new researcher, opportunity, or buying intent is established by this evaluation. The branch is not accepted as scientifically or commercially validated and is not production ready.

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
- Historical OpenAlex retrieval now quarantines records without a valid exact publication date or usable publication year, and cutoff-year records with only year precision. A year-only record is admissible only if the entire publication year precedes the cutoff year. This rule is applied to general OpenAlex discovery, fallback results, and author-publication results; regression tests cover all three retrieval paths.
- Final dossier temporal records now keep document date, event date, public availability date, archive snapshot date and verification, and retrieval date in distinct fields. A post-cutoff retrieval can remain admissible only when the availability and verified content snapshot are pre-cutoff; the dossier contract test covers this distinction.
- Paper intelligence is integrated into the canonical run for a bounded set of top candidates, with exact author/institution matching before attachment. Historical runs skip current affiliation snapshots.
- Provider failure/access denial metrics and enrichment usage are surfaced in run ledgers. Outreach scores are capped when existing equivalent equipment lacks expansion evidence (39) or scientific relevance lacks buying rationale (49), and score breakdowns are rescaled consistently.
- Regression coverage was added for planner adaptation, deterministic ranking, opportunity isolation/persistence, temporal admissibility, archival reads, and the commercial caps.
- A further waterfall correction separates the shallow screen capacity from deep investigation capacity. The pipeline now defaults to screening up to 16 candidates from the CLI and promoting at most 12 completed, evidence-ranked screens to the expensive investigation stage. An incomplete screen is kept in the candidate population with an explicit deferred decision; rejection, uncertainty, and bounded-capacity deferral are recorded distinctly. The bound is configurable with `--max-investigations` and the canonical API's `max_investigations` argument.
- Paper retrieval queries now use the seed's research programme or scientific signal; researcher/institution identity is enforced afterward by the existing exact author–institution pair gate. The previous query combined quoted researcher name, quoted institution, and generic topic words and returned zero OpenAlex results in all prior live diagnostics.
- Source-matched scientific evidence already attached to a seed is reused rather than redundantly fetched. Up to three records are compacted in DOI-first order for investigation and validator prompts, while the full structured records remain in the dossier and duplicate DOIs are removed. Investigator-produced publication JSON is not accepted as a new verified record without going through the source-matching enrichment stage.
- The live run exposed additional defects and they are now corrected in code: a stale `running` screening task was treated as a pass on resume, the worker ledger omitted Exa failures and some provider failure totals, and profile extraction had no durable usage metadata. Worker timeouts now terminate the worker process group; interrupted work is retried or recovered from a persisted stage result instead of being silently passed or dropped. Product profiles now retain reported extraction usage and mark legacy cache usage as unknown/reused rather than counting it again. A negation-aware waterfall check no longer awards an equipment-change signal for a sentence explicitly saying that no facility constraint is evidenced.
- Independent validation now runs in its own process with a default 180-second stage cap (`--validator-timeout`). A timed-out or failed validator yields an explicit incomplete/hold dossier with the failure in remaining uncertainties; the ledger separately records the cancelled stage and one unknown-usage call. Validator observations and source captures are reloaded before dossier assembly.
- Stage assignment now requires an evidence-backed equipment need (at least 18/30) and purchase timing (at least 12/30) before a high aggregate or outreach score can label a dossier an `emerging_sales_opportunity`. Research compatibility and activity without those commercial signals remains `scientific_prospect`; this prevents outreach-priority scoring from being presented as a sales stage.

Requirements mapping: these are local corrections relevant to the research harness, evidence integrity, opportunity qualification, and evaluation concerns in CP5/CP6/CP10. They do not establish completion or acceptance of those checkpoints, the broader L1–L6 requirements, all assignment experiments, or the remaining CPs.

## Corrected historical run

Run directory: `evaluations/v1_runs/corrected_architecture_2026-12-03/blind_historical/praveen_cutoff_2026-04-30/` (ignored local evaluation artifacts; retained as generated).

- Product: PREVAC MBE; geography: India; cutoff: 30 April 2026; prompts did not include known buyer names.
- Result: 0 raw seeds, 0 dossiers, no temporal evidence items. Historical status: `not_validated_no_dossiers`.
- Adaptive behavior: the planner chose emerging-demand-first; after observing five provider-stop results it chose researcher-first; after the same failure pattern it stopped. This verifies the local decision trace/adaptation path, not successful evidence-guided discovery.
- The trace records the objective change explicitly: first “Identify evidence of emerging demand in India … including relevant research programs, facility investments, and application areas”; after five `search_budget_or_provider_stopped` results, it changed to “Identify Indian researchers, laboratories, and programs working in MBE-relevant areas …”; after another five provider-stop results, it selected `stop`. OpenAlex evidence was not converted into a completed opportunity in that historical run. This is an observed direction change, but the retrieval failure means it does not validate successful research adaptation.
- Parallel Search: 21 calls, 21 failures. Exa: 21 calls, 21 failures. OpenAlex: 16 calls, 0 reported failures. Direct fetch: 0 calls. Total ledger: 42 failed calls, 194,624 model tokens, 211.5 seconds elapsed.
- Scientific enrichment was skipped because the historical temporal snapshot was unverified. The empty output is a provider failure and a conservative evidence gate, not evidence that no relevant Indian researchers or opportunities existed.

The 1 April 2026 retry was interrupted after it stalled before planner/retrieval output. Only the product profile and a partial ledger were produced; no pipeline report or candidate result exists. It is classified as interrupted, not as a completed zero-result run. The 1 June Santanu Manna historical scenario remains unrun. A later bounded live diagnostic is documented below. No valid historical recall, ranking, advancement interval, or empirical temporal false-accept/reject rates can be calculated. Temporal tests are synthetic contract cases only.

## Bounded live diagnostic and failure recovery

Run directory: `evaluations/v1_runs/corrected_architecture_2026-12-03/live_diagnostic/prevac_mbe/` (ignored local artifacts, preserved).

- Configuration: canonical pipeline, PREVAC MBE brochure, India, live mode, researcher-first/emerging-demand-first adaptive planning, one deep-candidate slot, one worker, 35-second per-worker limit, and 240-second overall process-group timeout.
- The planner retrieved seven literature-derived candidate seeds and changed direction from researcher-first to emerging-demand-first after observing its retrieval results. It stopped after demand-first retrieval also repeatedly failed. The seed list includes MBE publications and researchers, but those metadata signals are not verified lab, funding, infrastructure, or buying evidence.
- The evidence-ranked first candidate was screened `uncertain`, because the author could not be uniquely verified and web search failed. It was promoted for bounded follow-up, not treated as qualified. No validated dossier was completed.
- Scientific enrichment retrieved a paper-evidence artifact; the worker prompt did not receive a matched structured record for the selected candidate. This run therefore does not demonstrate complete scientific evidence propagation.
- At timeout the investigation worker had made three model calls (18,226 tokens) and had not written a result. The process group was stopped. The run has no `pipeline_report.json` or final dossier and is explicitly partial/interrupted.
- The persisted resource ledger recorded 85,735 model tokens, 16 Parallel calls/15 failures, 16 Exa calls/15 failures, and 7 OpenAlex calls. The screen worker's own result recorded its Parallel and Exa calls as failed, but the aggregate ledger omitted those failure counts due to missing aggregation fields. Correcting from the stage result gives 16/16 failures for each search provider and 32 failed search requests total. The retained ledger is not rewritten; the accounting discrepancy is documented here. The profile and discovery stages consumed 74.72 and 103.08 seconds; screen took 28.51 seconds; the run hit the 240-second outer timeout while investigation was in progress.
- The 85,735-token ledger total is incomplete: product-profile extraction took 74.72 seconds, but the extractor does not return model usage and the run ledger recorded zero model calls/tokens for that stage. See the raw-preserving reconciliation artifact `evaluations/v1_runs/corrected_architecture_2026-12-03/live_diagnostic/prevac_mbe/evaluation_notes.json` for the seven seeds, complete decision trace, worker evidence, and call-count reconciliation.
- This run discovered a further waterfall scoring error: a review seed explicitly said it was not evidence of a facility constraint, yet the lexical scorer awarded an equipment/infrastructure-change reason for the word “facility.” The scorer now ignores explicitly negated/unknown signals, with a regression test.
- The investigation identified stale-task recovery and provider-failure accounting defects. Regression tests now ensure interrupted screening is not assumed to pass and completed investigation responses are loaded back into the canonical dossier path. Worker timeout termination now targets the whole process group.
- A recovery execution was then run in a separate copy of the interrupted artifacts, using the saved seven seeds via the canonical pipeline's controlled `seeds_override` input. This checks pipeline stage recovery, not independent rediscovery. The screen again returned uncertain; investigation timed out and validation completed with the incomplete evidence. It produced one low-confidence scientific-prospect dossier: technical qualification `insufficient_evidence`, commercial disposition `hold`, outreach priority 34, buying confidence 25, no relevant-publication records, and no funding, timing, or incremental-equipment rationale. The recommended action is to verify the active experimental programme and equipment gap before purchase-led contact. No 70+ outreach or 80+ buying-confidence result was produced. The dossier is internally consistent with the validator's hold disposition.
- Recovery artifacts and a record of stage statuses, scores, uncertainties, and incremental usage are in `evaluations/v1_runs/corrected_architecture_2026-12-03/live_diagnostic/prevac_mbe_recovery/`. This run added 84,636 tokens and took 108.66 seconds wall-clock. Its ledger is cumulative with the preserved source run and therefore shows 170,371 tokens; do not treat the cumulative figure as recovery-only spend.
- A further single-seed canonical diagnostic classified the provider failures safely: Parallel returned HTTP 402 (`payment_required`) on 3/3 requests, Exa returned rate-limited on 3/4 requests, and OpenAlex succeeded on 2/2 requests. The provider used for Parallel requires payment on this route; Exa's keyless route is rate-limited. These failures explain the empty web-search path; they do not prove that Praveen's public recruitment source or other target evidence was unavailable. The run and raw-preserving provider note are at `evaluations/v1_runs/corrected_architecture_2026-12-03/live_diagnostic/provider_root_cause_retry/`. Its one incomplete dossier remained on hold, not qualified.
- The same diagnostic's validation ledger now records 3/3 Parallel failures, 3/4 Exa failures, 2 OpenAlex calls, and six failed search requests. Validator token totals are now split into input/output usage for future runs. The earlier run artifacts cannot recover token splits that were never recorded.
- A topic-query follow-up used the saved literature-derived PREVAC MBE seed via `seeds_override` in the canonical pipeline, with screening skipped, one investigation slot, and a 30-second worker limit. OpenAlex returned six topic hits; four passed abstract screening and were retrieved as full text. Paper extraction used 15,376 tokens (8,809 input, 6,567 output), 2 model calls, 1 OpenAlex call, and 4 successful direct fetches. The four records had zero exact author–institution matches for the seed, so none was attached to it. Investigation timed out after 3 calls/17,809 recorded tokens. The in-process independent validator exceeded the bounded diagnostic runtime and was terminated before a dossier or final pipeline report was written; its attempted usage is unavailable and is not included in the ledger. The artifact `evaluations/v1_runs/corrected_architecture_2026-12-03/live_diagnostic/topic_paper_retry/evaluation_notes.json` records the partial outcome, while `scientific_enrichment/paper_evidence.json` and its TEI files preserve the four retrieved records. This confirms topic-based retrieval works, but does not demonstrate exact attribution or three-paper propagation for the seed.
- A second controlled canonical run seeded the three OpenAlex records with exact author–IIT Delhi pairs from `evaluations/v1_runs/corrected_architecture_2026-12-03/live_diagnostic/three_paper_propagation/scientific_enrichment/paper_evidence.json`. The investigation prompt, 1,370-character independent-validator input, and final dossier each retain all three DOIs: `10.48550/arxiv.2605.02646`, `10.48550/arxiv.2506.00971`, and `10.1021/acsaelm.4c02214`. The canonical run emitted one dossier with all three full structured records. The 20-second investigation and 45-second validator each timed out; the dossier therefore has no buying score and is held with low evidence confidence. The ledger reports 11,823 tokens and one unknown-usage call for the terminated validator. This demonstrates record propagation, not a completed independent commercial validation or an established purchase opportunity. The raw-preserving note is `evaluations/v1_runs/corrected_architecture_2026-12-03/live_diagnostic/three_paper_propagation_retry/evaluation_notes.json`.

## Commands and results

Run from `backend/`:

| Command | Result |
|---|---|
| `.venv/bin/pytest -q -rs` | 552 passed, 64 skipped, 5 warnings, 4 subtests passed (8.34s) after the commercial-stage threshold and historical publication-date gate corrections. Skips require a disposable migrated PostgreSQL database or retained/frozen evaluation corpora/artifacts unavailable in this checkout. |
| `.venv/bin/ruff check --select F,E9` on changed Python modules/tests | Passed. |
| `.venv/bin/python -m compileall -q app/research_harness app/commercial` | Passed. |
| `.venv/bin/ruff check .` | Failed with 596 findings, predominantly pre-existing line-length and style findings across the repository. |
| `.venv/bin/ruff format --check .` | Failed: 21 files would be reformatted; no mass-formatting was applied. |

After the historical publication-date gate correction, the full suite passed with 552 passed, 64 skipped, 5 warnings, and 4 subtests. Focused Ruff (`--select F,E9`) and `compileall` passed for the changed gateway and research harness.

The deep-investigation capacity correction has targeted coverage for evidence-ranked promotion, incomplete screen deferral, and `skip_screen` behavior; its focused tests passed (19 tests including the existing architecture correction module). The current full-suite result above includes these changes.

The full lint and format failures are recorded as repository baseline limitations; the touched files pass the focused checks above. The live search integrations remain unverified because the two search providers failed during the corrected historical run.

## Three-publication controlled validation

Run directory: `evaluations/v1_runs/corrected_architecture_2026-12-03/live_diagnostic/three_paper_validation/` (controlled `seeds_override`, reusing three real source-matched publications; not blind discovery).

- OpenAlex supplied three full-text publication records with exact Abir Mukherjee–IIT Delhi author/affiliation pairs. The independent validator completed in 47.71 seconds after 7 calls and 48,688 tokens. The investigator stage timed out at 30 seconds after 5 calls and 36,508 recorded tokens. Aggregate ledger: 12 calls, 85,196 tokens, 6 failed Parallel calls, 8 Exa calls, one cancelled investigator call, zero unknown-usage calls, 77.816 seconds recorded execution time.
- The dossier retains all three DOIs. Only one paper reports MBE growth; the other two use CVD or sputtering/CVD. The MBE paper reports successful existing research and does not establish an equipment-access gap or incremental need. No purchase intent, funding pathway, or timing was established. Qualification remains `insufficient_evidence`, disposition `reinvestigate`, evidence confidence `medium`, buying confidence 51/100, and outreach priority 69/100. The scores are not probabilities.
- The captured dossier's stage was `emerging_sales_opportunity`; this contradicted its own 16/30 equipment-need and 10/30 timing dimensions. The subsequent deterministic classifier correction now requires at least 18/30 need and 12/30 timing for that stage. Thus, under the corrected rule, this case would be a `scientific_prospect`; the preserved run artifact is not rewritten. Added unit cases cover both the research-only and threshold-satisfying stage paths.
- This result validates evidence propagation and independent report generation for one controlled seed. It does not validate independent discovery, market demand, purchase intent, or checkpoint acceptance. Raw output and full ledger remain preserved; `evaluation_notes.json` records the run caveats.

## Remaining work and review gate

- Use an authorized search route that is available under the current provider conditions (Parallel is returning HTTP 402; keyless Exa is rate-limited), and then perform the remaining bounded historical/held-out evaluations. Do not treat provider failure as evidence of source unavailability.
- Re-run all blinded cutoffs and the held-out cases with verified archival snapshots. Preserve original artifacts and report per-case evidence provenance, ranking, qualification, cost, and failure rates.
- Complete the assignment's remaining strategy/product comparisons and independently review dossier relevance, affiliation attribution, buying rationale, and compliance boundaries.
- Run database-backed persistence tests and corpus-backed CP2/CP4/CP5 checks with the required disposable database and read-only fixture bundles.
- Have an owner review the implementation and evaluation limitations before authorizing the next checkpoint. No merge, deployment, or checkpoint acceptance is implied.

## Files changed

Implementation: `backend/app/commercial/adaptive_qualification.py`, `backend/app/research_harness/adaptive_planner.py`, `canonical_pipeline.py`, `hermes_gateway.py`, `hermes_runner.py`, `hermes_validator.py`, `opportunity_models.py`, `paper_intelligence.py`, `product_profile.py`, and `web.py`.

Tests: `backend/tests/test_v1_architecture_corrections.py`, `test_hermes_gateway_and_qualification.py`, and `test_scientra_v1.py`.

Documentation: this report and the status row in `docs/checkpoints/README.md`.

## April 1 historical retry (incomplete)

A fresh PREVAC MBE / India canonical run for Praveen Kumar at the 1 April 2026 cutoff was started with up to eight candidates and one deep-investigation slot. Unlike the earlier stalled attempt, it began writing `excluded_sources.jsonl` (281 exclusions were present at interruption), primarily quarantining pages without verified cutoff-safe archived snapshots. The Hermes planner remained inside a tool call for approximately five minutes despite a five-iteration cap. The process was interrupted before `planner_result.json`, dossiers, or a final pipeline report were written. The artifact's ledger is partial and cannot report usage; actual model/provider consumption is unknown. The scenario outcome is `not_evaluated`, not a rediscovery failure and not evidence that the recruitment source was unavailable. See `evaluations/v1_runs/corrected_architecture_2026-12-03/blind_historical/praveen_cutoff_2026-04-01_retry/evaluation_notes.json` and the preserved exclusion log.
