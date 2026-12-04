# Bounded live validation — PREVAC Sputtering (4 December 2026)

## Executive result

One canonical India-wide PREVAC Sputtering pipeline run completed in 14m 48s (10:16–10:31 IST), exit status 0. It discovered 30 seeds, consolidated them to 28 opportunity rows, screened four, and investigated two under the explicit campaign caps. One dossier completed research and independent validation; the other is a partial synthesis after bounded research and its validator timed out. Neither is a qualified buyer. No commercial opportunity met a validated actionable threshold.

This is a bounded product validation, not a full 20-screen/5-investigation evaluation. The existing baseline’s most important propagation and finalization paths were exercised: publication retrieval preceded investigation, evidence reached one validator and final dossier, the completed investigator reached a contract-valid dossier, and a different candidate’s partial synthesis remained explicitly incomplete. Broad batch extraction was not attempted in this run because the selected seed publications were reused; its timeout path therefore remains untested live. A candidate-specific independent-validator timeout remains a reliability limitation.

**Readiness:** use this run as a useful live integration checkpoint, not as proof of unrestricted commercial readiness. Fix or explicitly gate the waterfall representative omission and placeholder-name handling before relying on the population waterfall. Do not expand architecture based on this run; no production code changed.

## Scope and execution

- Product: PREVAC Sputtering Systems v1.0 brochure; SHA-256 `3d50a4c900a2faa2a7061fdfbd940f03910934becd6414e22d35b1924105f0e4`.
- Geography: India; original brochure and canonical pipeline; no manual seeds or benchmark institution hints.
- Caps: 60-minute wall clock, 20 screened maximum, 5 deep investigations maximum, 150 model calls, 2,000,000 tokens, and US$10 paid research-provider cost. Conservative run configuration screened at most 4 and investigated at most 2; one worker; 90-second candidate and 120-second validator timeout; TinyFish disabled due uncertain billing. This run did not consume the entire authorized screen/investigation allowance.
- Command and environment policy: see `run_manifest.json`. The actual canonical process exited 0. A preceding supervisor preflight setup failure occurred before spawning the canonical pipeline and made no provider calls; it is retained separately in `preflight_setup_failure.json`. The run marker prevented a second campaign.
- Timing: 2026-12-04 04:46:13–05:01:01 UTC (10:16:13–10:31:01 IST); 888.46 s supervisor elapsed.
- Product profile/retrieval: Keenable search and OpenAlex were used through the existing pipeline. TinyFish and Keenable fetch were not used. Exact-author retrieval ran before investigation. The final broad-enrichment status was `reused_seed_publications`; no broad paper extraction batch/progress file exists. This run does not verify the broad extraction timeout/release behavior.

## Pipeline results and commercial findings

| Stage | Result |
|---|---:|
| Discovery | 30 seed rows; 24 unique institutions |
| Consolidation | 28 opportunity rows; one three-seed alias cluster collapsed to one representative |
| Screening | 4 candidates screened; 2 promoted; 2 deferred by configured investigation cap |
| Deep investigation | 2 started; one completed; one partial/incomplete |
| Dossiers | 2 generated; one completed/validated, one marked partial with validator incomplete |
| Qualified buyers | 0 |
| High outreach priority | 0 |
| Validated actionable purchase opportunities | 0 |

Planner strategy sequence was emerging-demand (3 seeds), infrastructure (3), researcher-first (9), funding-first (9), funding-first (6). The pipeline’s `strategy_yields` field overwrites the first repeated funding-first yield and reports only 6 for that strategy; it is not a reliable total. The four screened candidates were Ajay Soni (IIT Mandi, score 26), D. Pamu (IIT Guwahati, 21), Anand Das (IISc MRC, 18) and Sanjay Singh (IIT BHU, 14). The last two were not investigated because the cap was reached.

### Investigated dossiers

**Dr. D. Pamu (Dobbidi Pamu), IIT Guwahati — completed, hold, not a buyer.** The run found documented DC/RF sputtering experience and IIT Guwahati’s Centre for Nanotechnology listing an RF magnetron sputtering QPREP400 with Pamu and another faculty member as faculty in-charges. The cited BRNS AlN RF-window project ended 31 March 2020; it is not an active purchase signal. The project-to-sputtering need, current access or adequacy gap, equipment budget, procurement, and intent were not established. The independent validator completed (7 calls; 67,555 tokens), scored buying confidence 34/100, and preserved two material caveats: the grant was described as ongoing despite an official end date in 2020, and a 2025 Physics tender was not linked to Pamu. Classification is `scientific_prospect`; commercial type is `watchlist_unresolved_rejected`; disposition is hold; technical qualification is insufficient evidence. Recommendation: deprioritize active sales; retain as technical relationship only if a distinct current project emerges.

**Ajay Soni, IIT Mandi — partial, hold, not a buyer.** A current institutional project record shows an ANRF award of ₹90,56,160 from 21 March 2026 to 20 March 2029 concerning thermoelectric wearable materials. The inspected material did not establish sputtering as the project method, equipment budget, a capability gap, procurement, or buying intent. IIT Mandi’s C4DFED describes DC/RF sputtering services and bars external users from handling the instruments, but access, service turnaround, and adequacy for this project are unknown. The investigation reached its iteration bound; protected partial synthesis produced `synthesized_partial` and preserved the available evidence. Independent validation exceeded its 120-second boundary; the result is recorded incomplete/failed with one cancelled call and unknown usage, and the pipeline continued. No validated buying score was produced; outreach score 0; disposition hold; technical qualification only a plausible hypothesis. Recommendation: at most a low-pressure technical qualification conversation, not a purchase claim.

The four screened candidates and their outcomes, source-backed observations, run dossiers, and resource ledger are retained alongside this report. Primary-source URLs and retrieved excerpts are indexed in `source-index.json`. No current purchase requirement is inferred from scientific fit, funding, or existing equipment.

### Reviewer quality rubric (post-run, separate from pipeline scores)

A qualitative 100-point reviewer rubric was applied to the two investigated dossiers: Pamu 53/100 (commercial 6, evidence 15, actionability 10, scientific application 9, uniqueness 6, reliability 4, efficiency 3); Soni 54/100 (commercial 9, evidence 12, actionability 11, scientific application 9, uniqueness 8, reliability 2, efficiency 3). These are reviewer judgments, not model or validator scores. They indicate useful technical evidence but weak commercial timing/actionability and one incomplete validator; they do not imply a buyer.

## Previous retained Sputtering run comparison

| Measure | Earlier stalled run | This bounded live run |
|---|---:|---:|
| Seeds | 14 | 30 raw; 28 after consolidation |
| Candidate rows promoted | 5 (three aliases of one Kannur signal) | 2 of 4 screened after consolidation |
| Investigations reached | 0 | 2 |
| Dossiers / validators | 0 / 0 | 2 / 1 complete; 1 validator timed out |
| Model calls | 104 | 83 reported, plus 1 call with unknown usage |
| Reported tokens | 629,984 | 749,268, plus unknown validator usage |
| OpenAlex calls | 13 | 10 |
| Keenable searches | 58, reported free | 62, reported free |
| Direct fetch | 0 | 12, including 3 failures |
| Broad extraction | Stalled before investigation | Skipped/reused seed publications; no live timeout test |
| Qualified buyer | 0 | 0 |

The investigated candidates have no exact researcher, project, or opportunity-ID match to the earlier retained population. No exact opportunity ID overlaps. The run did not adjudicate freshness for every uninvestigated seed. Current 30 seed rows versus 14 earlier rows is not itself a like-for-like quality comparison.

## Reliability and propagation observations

- **Publication and evidence propagation:** exact-author retrieval preceded researcher investigations. OpenAlex made 10 calls with 0 reported failures. Neither final dossier had a verified publication record or DOI, so the run verifies ordering and the validator/dossier evidence path with commercial and institutional observations, not a successful publication attribution end-to-end case.
- **Finalization:** Pamu’s completed investigation has `already_completed` finalization and a complete dossier/validator handoff. Soni’s bounded partial synthesis is explicitly marked incomplete and is not converted to completed research or buyer qualification. This supports the distinction between synthesis success, research completion, validation completion, and qualification.
- **Candidate isolation:** Pamu proceeded after Soni’s validator timed out, and the overall pipeline completed. This is observed continuation across validation failure; it does not directly exercise a broad-extraction failure.
- **Consolidation:** three IIT Ropar rows shared a specific URL path to a multi-source confocal symmetry RF/DC sputtering tender and were represented as one opportunity. Two alias rows record consolidation. The canonical representative (“Not specified”) is missing from the 29-row waterfall even though 30 raw candidates existed. The precise tender identifier/scope was not fetched in this run, so the evidence linking is partly verified.
- **Waterfall defect:** source inspection of `canonical_pipeline.py` shows the consolidated-member exclusion set includes the canonical representative; deferred-rank generation then excludes that representative from `waterfall_decisions.json`. The resulting waterfall has 29 rows for 30 raw candidate IDs and omits the canonical IIT Ropar opportunity. This makes the retained waterfall incomplete and may distort capacity/review accounting. No code was changed in this assignment.
- **Placeholder identity risk:** observed raw seeds include blank/unresolved/placeholders (7 of 30). Existing logic uses truthiness of `researcher_name` (`canonical_pipeline.py` around lines 379 and 1640), which can route strings such as “Not specified” or “Unidentified technical contact” as identified researchers. No such placeholder reached deep investigation here, so the behavior is a code-level risk, not a reproduced live investigator misroute.
- **Report accounting defects:** `pipeline_report.raw_seeds` is 28 because it reflects post-consolidation rows, whereas `planner_result.json` contains the 30 raw seeds. `screened_in` is promotion count (2), not screened count (4). Repeated strategy yield overwrote the first funding-first yield (9), showing 6 rather than aggregate 15. Use stage artifacts for the corrected counts above.

## Resource and execution accounting

| Resource | Observed | Interpretation / limitation |
|---|---:|---|
| Model calls | 83 recorded + 1 unknown-usage call | Under the 150-call cap based on returned accounting; the timed-out validator may have consumed unreported usage. |
| Tokens | 749,268 reported (724,372 input + 24,896 output) + unknown validator usage | Under 2M on reported usage; actual total is not exact. |
| OpenAlex | 10 calls, 0 failures | Provider billing was not reported. |
| Keenable search | 62 successes, 62 free requests, 0 paid requests reported | Ledger also reports a nominal `charge_usd_micros=248000` ($0.248). No invoice/billing console was checked, so actual billed cost is unknown; do not equate the nominal field with an invoice. |
| Keenable fetch / TinyFish | 0 / 0 calls | TinyFish was disabled due billing uncertainty. |
| Direct fetch | 12 calls, 3 failures | Cost not reported. |
| External paid cost | Unknown actual invoice amount | No paid calls were reported, within configured $10 research-provider cap; no billing portal was checked. |
| Model inference cost | Unknown | Local model usage ledger has no dollar cost. |
| Elapsed time | 888.46 s supervisor; 866.177 s ledger execution | Run completed well within 60 minutes. |

## Artifacts and repository state

Run directory: `evaluations/v1_runs/bounded_live_validation_2026-12-04/prevac_sputtering/`. `artifact_inventory.json` lists the credential-screened retained evidence. Provider account event logs (which contain account balance/credit details) and full fetched HTML/PDF source captures remain local and are intentionally not committed. The committed provider-event derivative removes financial/account and credential fields; `source-index.json` contains locators, observation excerpts, provenance, and retrieval metadata, not source snapshots.

The run changed no production code and introduced no architecture. Working branch at evaluation start: `codex/keenable-tinyfish-retrieval`, HEAD `9a71aba289b0c5f7292419dde396597c4804a148`, synchronized with its remote. The unrelated untracked `inputs/` directory is preserved. `main` and `origin/main` were at `4c952e38da1ad4401356c1a3f7b05cb669fd8cc5` at start. Final repository status and any documentation-only closure commit are recorded in the commit/verification record.

## Readiness and next experiment

The run demonstrates that the corrected live pipeline can discover, consolidate, screen, investigate, preserve a partial synthesis, complete one validator, and produce two dossiers without exceeding the wall-clock guard. It does **not** establish broad-extraction timeout behavior, reliable validator completion, correct complete waterfall accounting, or commercial buyer discovery. The priority before using full-population results is a narrow fix/regression for canonical representatives disappearing from waterfall output, plus placeholder identity handling; do not hardcode benchmark institutions. No architecture expansion is justified.

A later comparison may run the corrected existing pipeline against a simplified direct agentic research baseline using the same manufacturer brochures, geography, commercial objectives, research budgets, and evaluation criteria: discovery relevance, freshness, scientific application understanding, evidence quality, commercial relevance, uniqueness, actionability, unsupported conclusions, reliability, cost per useful opportunity, and total effort. This experiment is documented only and was not executed here.

## Reliability gate matrix

| Gate | Status | Evidence |
|---|---|---|
| A — Product profile and autonomous discovery | **Partially verified** | Brochure-derived product profile and normal planner run generated 30 seeds via five strategy invocations. Population quality is limited by unresolved/placeholder identities and incomplete comparative freshness adjudication. |
| B — Opportunity consolidation and screening | **Partially verified** | 30 seeds became 28 opportunity rows and aliases did not occupy three separate investigation slots. The complete raw-population waterfall supplement exposes one canonical representative omitted from the official 29-row waterfall. Specific tender scope was not fetched; no overconsolidation of distinct needs was observed. |
| C — Researcher retrieval and extraction reliability | **Partially verified** | Identified researchers reached investigation after author-specific retrieval; one validator timeout did not terminate the other candidate. Broad extraction was skipped because seed publications were reused, so timeout/termination/reaping and unresolved-candidate enrichment were **not exercised live**. |
| D — Deep commercial investigation | **Partially verified** | Two investigations used the allocated capacity. Pamu completed; Soni hit the iteration bound and was retained as partial. Two further screened candidates were deferred by configured cap. |
| E — Validation and finalization | **Partially verified** | One complete research/validator/dossier path (Pamu); one explicit partial synthesis with incomplete validator after timeout (Soni). The specific malformed-output retry path was not observed in this live run. |
| F — Commercial quality | **Failed to establish actionable demand** | Both dossiers were held, zero qualified buyers, zero high-priority outreach, and zero validated actionable purchases. This is a valid negative commercial finding, not evidence of pipeline failure by itself. |
| G — Resource and execution limits | **Passed on reported accounting; usage uncertainty remains** | 888.46 seconds; 83 calls and 749,268 tokens recorded; one validator call had unknown usage. Paid Keenable requests reported 0, but invoice cost was not checked and model inference cost is unavailable. |
| H — Artifact and state preservation | **Passed** | Run artifacts, raw planner seeds, dossiers, observations, resource ledger, sanitized event derivative, source index and closure documents retained. Inputs and prior runs preserved. Raw account events and complete downloaded sources remain local. |

## Commercial rubric evidence by dossier

The post-run rubric uses the requested dimension maxima (25/20/20/15/10/5/5). **Pamu 53/100:** commercial relevance 6/25 because the only named project signal is closed and no active need is linked; evidence 15/20 because institutional pages substantiate role, methods, facility and dates but not a purchase; actionability 10/20 because a distinct active project must first be identified; scientific application 9/15 because DC/RF sputtering relevance is documented but not tied to the cited project; uniqueness 6/10 because the researcher is a distinct technical contact but not a current opportunity; reliability 4/5 because research and validation completed and contradictions were preserved; efficiency 3/5 due 12 research and 7 validation calls. **Soni 54/100:** commercial relevance 9/25 because current funding exists but equipment need and budget do not; evidence 12/20 because official project/access sources support context, but there is no independently validated dossier and some relevant equipment detail was only surfaced in a search snippet; actionability 11/20 because a precise project-method/access qualification is possible; scientific application 9/15 because thermoelectric materials are product-adjacent but sputtering use is unproven; uniqueness 8/10 because a current distinct funded programme is evidenced; reliability 2/5 because investigation remained partial and validator timed out; efficiency 3/5 for 13 research calls with no completed validator. These scores are evaluator judgments, not product scores.

## Stage accounting and normalized campaign metrics

| Stage | Calls | Reported tokens | OpenAlex | Direct fetch (failed) | Elapsed seconds |
|---|---:|---:|---:|---:|---:|
| Product profile | 1 | 11,210 | 0 | 0 (0) | 69.643 |
| Discovery | 34 | 245,718 | 3 | 0 (0) | 308.580 |
| Screening | 16 | 80,670 | 3 | 0 (0) | 91.381 |
| Author publication retrieval | 0 | 0 | 2 | 0 (0) | 0 |
| Investigation | 25 | 344,115 | 2 | 9 (2) | 218.806 |
| Independent validation | 7 | 67,555 | 0 | 3 (2) | 177.767 |
| **Total** | **83** | **749,268** | **10** | **12 (3)** | **866.177 ledger seconds** |

The resource ledger records four failed calls overall (three failed direct fetches and one validator timeout), zero retries, zero cache hits, one cancelled call, and one unknown-usage call. Keenable had 62/62 successful searches, all marked free and zero paid; its nominal charge field is $0.248. Using that ledger field only as a provisional numerator gives $0.062 per screened candidate, $0.124 per investigated candidate, and $0.248 per completed end-to-end dossier. Actual external invoice cost remains unknown. The nominal cost per commercially actionable opportunity and per qualified buyer is undefined (zero denominator). Inference cost is unknown. Campaign reported tokens per completed end-to-end dossier are 749,268 (one complete path); tokens per dossier file if averaged over both generated dossiers are 374,634, but that average includes shared discovery and the incomplete case and is not a marginal cost. Elapsed time per completed end-to-end dossier is the full 888.46-second campaign because shared stage costs cannot be attributed reliably. These metrics are descriptive, not efficiency improvements over the prior run.

## Before-and-after counts (with unavailable values explicit)

| Metric | Previous retained Sputtering run | This bounded run |
|---|---:|---:|
| Raw discovered seeds | 14 | 30 |
| Unique opportunities | Not recorded on a directly comparable basis | 28 post-consolidation rows |
| Candidates screened | 5 promoted; screened-row count unavailable | 4 |
| Duplicate investigation allocations | 3 of 5 promoted rows were Kannur aliases | No three-slot alias allocation observed; 2 promoted after consolidation |
| Deep investigations initiated | 0 | 2 |
| Completed / partial investigations | 0 / 0 | 1 / 1 |
| Independent validations completed | 0 | 1 (one timed out) |
| Dossiers | 0 | 2, one complete and one partial |
| Commercially actionable opportunities | 0 | 0 |
| Qualified buyers | 0 | 0 |
| New opportunities | Not adjudicated | Both investigated candidates have no exact identity/project/opportunity match; full population not adjudicated |
| Model calls | 104 | 83 recorded + 1 unknown usage |
| Total tokens | 629,984 | 749,268 + unknown validator usage |
| External research cost | Paid requests reported 0; nominal charge $0.232; invoice unknown | Paid requests reported 0; nominal charge $0.248; invoice unknown |
| Execution time | 728.045 s | 888.46 s supervisor |
| Blocking broad extraction | Yes, before investigation | Not observed; broad extraction was skipped, so this is not a like-for-like fix verification |

The principal observed improvement is that investigations and dossiers were reached and candidate-level timeout did not stop the pipeline. Commercial intelligence did not establish demand. Resource use and discovered seed counts increased, and broad extraction recovery was not tested in this run.
