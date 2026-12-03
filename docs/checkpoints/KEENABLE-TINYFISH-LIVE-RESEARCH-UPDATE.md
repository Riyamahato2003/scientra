# Keenable Retrieval and Live Research Update — 4 December 2026

## Scope and baseline

This update continues the authorized bounded PREVAC/Korvus evaluation on branch `codex/keenable-tinyfish-retrieval`. The starting commit was `9529e9fb1f4141c7c9b0e1550ba8e1e6df1d483d`, which already contains publication persistence, publication-time affiliation, validator propagation, generic product queries, and protected finalization. Those mechanisms were inspected and not reimplemented. `main` was not changed. The pre-existing untracked `inputs/` directory is local manufacturer source material and remains uncommitted.

## Findings and changes

- Fixed screen-priority regression: structured screening now carries compact, evidence-backed priority fields into the waterfall. Ranking combines those fields with discovery evidence, records reasons for each score, and uses a stable opportunity-ID tie-break. Missing/unknown evidence adds no positive score; completed procurement is penalized. A synthetic regression test covers order independence and the absent-need gate.
- Preserved screen priority assessments in parsed worker results and the waterfall. This changed the PREVAC sputtering run's top-five order from discovery-order behavior to evidence-weighted ranking.
- Before correction, the reported MBE top five tied at 10 and were ordered lexicographically. In the live sputtering waterfall, top-five scores now differ (27, 24, 22, 21, 20); Korvus shows 29, 26, 26, 26, 24. The Korvus tie and multiple Kannur/CUHP aliases show why deterministic tie-breaking does not replace opportunity deduplication.
- Added a compact commercial opportunity type and technical/strategic engagement rationales to investigator output. These labels do not change buying-intent thresholds or claim an unverified purchase.
- Added `SCIENTRA_DISABLE_TINYFISH=1` support, used for live evaluation so all retrieval stayed on Keenable and did not invoke a potentially billable TinyFish fallback.
- Protected finalization now requests the investigator's dossier-consumed top-level schema and skips redundant synthesis when a complete structured investigation is already available. Finalization status is persisted. Compact scientific context retains OpenAlex work/author IDs and every publication-time affiliation while fitting a bounded prompt.
- Validator evidence packets preserve identity and contradiction evidence and group duplicate claims without mixing opportunities.

## Live research evidence

### PREVAC MBE

The broad MBE run discovered 24 seeds and screened 20. Two promoted investigator attempts ended with structured-output failures because the earlier finalizer response was nested; no validator or dossier was produced in that run. We stopped further investigators after the first repeated contract failure, corrected the finalizer contract, and verified it with one bounded model call on retained evidence.

A one-candidate canonical replay for Biswajit Khan completed investigator-to-dossier finalization and independent validation. It persisted DOI `10.1002/smll.202504150`, OpenAlex work `W4415435652`, verified author `A5018917288`, IIT Delhi publication-time affiliation, and an `abstract_only` evidence scope. The dossier classified the case as strategic scientific engagement (outreach 49, buying confidence 43), not a qualified buyer. The [paper](https://arxiv.org/html/2502.13261v2) reports W/Te flux control challenges; the [IIT Delhi CRF MBE page](https://crf.iitd.ac.in/All-Facilities-/MBE_Lab.html) documents an installed shared Vinci system with W/Te sources and RHEED, optimized published recipes, and booking limits. An [IIT Delhi MBE tender](https://home.iitd.ac.in/public/storage/tenders/NIQ_1790590811.pdf) is separate institutional procurement; no link to Khan's programme or purchase plan was established. Recommended action is a technical qualification discussion about WTe2 recipe access, substrate and throughput needs, and whether the shared facility meets the programme. The replay used 20 model calls / 312,648 tokens, 4 OpenAlex calls, 6 Keenable searches, and no TinyFish calls; two direct fetches failed. The validator packet in this earlier replay predated the metadata fix described below.

### PREVAC sputtering

The normal brochure run used the PREVAC Sputtering brochure, a 20-seed target, five slots and two workers, with TinyFish disabled. It yielded 14 distinct seeds and 14 completed screens. The evidence-weighted waterfall promoted five; the first five included a strong scientific match, a parts re-tender and several aliases of the same Kannur procurement signal. That duplication consumed promotion capacity and is a remaining ranking/identity issue. The run reached broad paper enrichment and stalled in the first non-empty extraction batch; it did not reach investigators or validators. Its ledger recorded 104 model calls / 629,984 tokens, 13 OpenAlex calls, 58 Keenable searches (recorded free), zero paid/TinyFish calls, and 728 seconds. The in-flight enrichment request did not return usage, so its consumption is not represented in that ledger.

Three targeted author-first evaluations then used candidates already discovered and screened; they did not hardcode names into discovery:

1. **Ramesh Chandra, IIT Roorkee:** incomplete investigation, partial synthesis, independent validator complete, 0 verified publications, scores 35/25, disposition hold. The official [IIT Roorkee fellowship notice](https://iitr.ac.in/Careers/static/Post_Doctoral_Fellowship/IIC/2026/adv26102026.pdf) specifies GaN-on-diamond work using RF magnetron-sputtered AlN. Chandra's [2026 CV](https://iitr.ac.in/Centres/Institute%20Instrumentation%20Centre/static/IIC/CV/Faculty/Ramesh_Chandras_CV_2026.pdf) says his lab developed seven sputtering systems and three PLD systems. This strongly weakens an assumption of new-system need; capability, access, current appointment and project funding remain unknown. Recommended action is a qualification discussion only if there is a concrete AlN capability gap.
2. **Kannur University Chemistry Department, identity unresolved:** incomplete investigation, partial synthesis, independent validator complete, 0 publications, scores 38/25, disposition hold. The official [February 2026 re-tender](https://kannuruniversity.ac.in/media/documents/Retender_NIT.pdf) requests a 2 kW DC supply, repair of an existing Seren supply, RF cables and other parts for an existing sputtering unit; its deadline passed. Official [Syndicate minutes of 23 April 2026](https://kannuruniversity.ac.in/media/documents/4._Minutes_23.04_1.pdf) record ratification of purchase orders for parts to that existing unit. This is completed/late-stage maintenance procurement, not a new-system lead. The dossier's recommendation is to verify fulfillment and incumbent interfaces, and to pursue component compatibility only if PREVAC has a relevant offer.
3. **Pratiksha Pratap, current affiliation unresolved:** incomplete investigation with partial synthesis, independent validator complete, two verified publications, scores 49/35, disposition hold. The 2023 [NbTiN study](https://doi.org/10.1088/1361-6668/ace3fa) and a 2025 work (DOI `10.1088/1402-4896/ae2397`) were persisted with OpenAlex work IDs `W4383092709` / `W4416588176`, author ID `A5077299613`, publication-time affiliations, original passages and `abstract_only` scope. The abstracts document reactive sputtering in Ar/N2, varying nitrogen partial pressure and deposition temperature. Neither current equipment, an unmet process need, a budget nor a purchasing route was verified. Recommended action: qualify current affiliation and facility access, Ar/N2 control, heater limits and any real capability gap; do not treat the papers as a purchase lead.

The targeted Ramesh, Kannur and Pratiksha runs used 27 Keenable searches total (14, 5 and 8 respectively), all recorded free, with no paid or TinyFish usage. Their model usage was 36 / 362,176 tokens, 21 / 204,821 tokens and 21 / 236,175 tokens respectively. A post-fix validator-only replay on Pratiksha's exact retained assessment then completed with both publications and all publication-time affiliations in its input: 7 model calls / 76,731 tokens, 4 Keenable searches and zero paid requests. It returned a complete validator assessment, score 41, disposition hold. This replay does not replace or mutate the original dossier (score 35). Artifacts are retained under `targeted_author_first/`, `targeted_procurement_followup/`, `targeted_scientific_followup/` and `targeted_scientific_followup/validator_after_affiliation_fix/`.

### Korvus HEX

The normal Korvus brochure run yielded 18 distinct seeds and 18 completed screens. The five highest evidence-weighted candidates included a funded Central University of Himachal Pradesh (CUHP) DREAMS laboratory build-out; three top-ranked entries represented the same programme through department/PI aliases. The run then stalled in the same non-empty broad paper-extraction batch before investigation. Its ledger recorded 120 model calls / 724,030 tokens, 34 OpenAlex calls, 66 Keenable searches (recorded free), zero paid/TinyFish calls, and 935 seconds. The in-flight extraction usage is unknown.

A targeted author-first run investigated the CUHP department identity from the existing screened population. The investigator timed out after 12 calls / 300,401 tokens; five quote-backed observations and six decisions remained persisted. The original canonical dossier correctly records `investigation_status=incomplete`, `finalization_status=worker_timeout`, no publications and no buying score. A bounded timeout recovery then used only those retained observations and decisions, ran protected synthesis and independently validated that exact synthesis. The separate recovery dossier remains `investigation_status=incomplete`, `finalization_status=synthesized_partial`, 0 publications, 5 evidence items, watchlist/unresolved category, outreach 70, buying confidence 57 (heuristic, not probability), disposition `reinvestigate`. It distinguishes the funded DREAMS programme (₹10.46 crore) from any equipment budget; the department lists planned PLD and thermal/e-beam evaporation, while the PI CV describes a custom thin-film deposition setup of unknown location/status. The [department equipment page](https://cuhimachal.ac.in/index.php/SPMS/department/dept_nano_science_materials), [project listing](https://cuhimachal.ac.in/index.php/SPMS/nano_projects/dept_nano_science_materials), [DREAMS consortium page](https://iitrpr.ac.in/dreams/) and [PI CV](https://cuhimachal.ac.in/admin/assets/uploads/faculty/20240328110935c4bef843f4.pdf) support a qualification hypothesis, not a buyer. A separate IIT Ropar sputtering tender is not evidence of CUHP procurement or access.

The saved recovery used one protected finalizer call / 6,718 tokens and seven validator calls / 72,668 tokens. One earlier recovery script also made calls but crashed after validation due to an import error; that attempt's usage was not persisted and is not included in the ledger. The raw recovery artifacts, exact synthesis, validation result and resource ledger are under `korvus_hex/targeted_author_first/timeout_recovery/`. Do not treat the recovery as a completed investigation or commercially validated lead.

### Shared enrichment stall

Inspection of `run_paper_intelligence` shows the stall occurs after it finds non-empty selected papers, inside a batched `AIAgent.run_conversation` extraction call with no stage-level timeout. MBE had 17 raw topic hits but zero passed its scientific paper screen, so it made no extractor call and proceeded via author-specific retrieval. Sputtering and Korvus both selected papers and stopped at the same call path. Both runs were interrupted after more than 12 minutes without progress. This repeated path is stopped; the assignment prohibits extending limits to force it. Research continues through the existing author-specific pathway on retained candidates. No source restriction or paid provider fallback was involved.

## Requirements mapped

- Scientific evidence remains tied to verified author identity, publication scope, all publication-time affiliations, source locators and uncertainty. Pratiksha's pre-fix live validator packet retained DOI, work ID, author ID and `abstract_only` scope but exposed loss of the third publication-time affiliation in one record. The follow-up code fix preserves all affiliation entries; the focused regression test covers three affiliations, and the post-fix live validator-only replay completed with both works and all three affiliations present.
- Shared facilities, tenders for components, and publications are not treated as purchase intent or proof of a new system purchase.
- Commercial type and technical/strategic engagement are separate from buying confidence and outreach qualification.
- Bounded retrieval stayed on Keenable; TinyFish fallback was disabled for these runs.
- The pipeline retains deterministic validation and protected finalization. A timeout recovery demonstrated retained observations can support a partial structured assessment, while preserving the investigator timeout status. No live customer technical commitment was produced.

## Product-quality review and commercial readiness

| Product | Normal discovery and screen | Targeted deep work | Sales interpretation |
|---|---|---|---|
| PREVAC MBE | 24 seeds; 20 screened | 2 broad investigators failed structured output; one replay completed with one verified publication and a complete validator assessment | A credible technical-engagement hypothesis, not a purchase opportunity. Existing shared MBE capability is relevant, but the institute tender is not linked to this researcher. |
| PREVAC Sputtering | 14 seeds; 14 screened | 3 partial investigations; each received a complete independent validator assessment. Two verified publications on the third candidate. | Best follow-up is qualification of Pratiksha Pratap's current affiliation, facility access, reactive-gas control and heating needs. No current purchase, equipment gap, or funding path is established. The Kannur procurement is for parts on an existing system and has passed its tender stage. |
| Korvus HEX | 18 seeds; 18 screened | One investigator timed out; a separate retained-evidence recovery produced a partial assessment and a complete validator assessment. No verified publications. | Funded lab build-out may merit qualification, but the identified lab list already names PLD and evaporation, a custom deposition setup exists with unknown status, and no Korvus-specific gap or equipment budget is established. |

The dossiers are not ready for a live sales pipeline. The strongest deliverables are an evidence-backed technical conversation hypothesis for WTe2 growth, an evidence-backed caution against treating the Kannur parts order as a new-system sale, and a specific qualification agenda for NbTiN reactive sputtering. The first and third cases could save a salesperson research time if they first verify the named investigator and facility. None is a qualified buyer. Scores are heuristic evidence assessments, not probabilities.

Quality limitations visible in the actual outputs: the normal sputtering waterfall promoted three aliases of one Kannur tender; the Korvus waterfall promoted three aliases of the CUHP DREAMS programme; two broad product evaluations stopped before investigations because the same extractor call stalled; one Korvus investigator timed out; and one earlier timeout-recovery script failed to persist its finalizer result after an import error. The successful recovery was rerun and saved with its own usage ledger. No outreach was sent.

## Commands and actual results

- Focused regressions from `backend/`: `.venv/bin/pytest tests/test_v1_architecture_corrections.py tests/test_hermes_gateway_and_qualification.py tests/test_retrieval_providers.py -q` — **83 passed**.
- Changed-file lint from `backend/`: `.venv/bin/ruff check --select F ...` — **All checks passed**.
- Full backend suite from `backend/`: `.venv/bin/pytest -q -rs` — **605 passed, 64 skipped, 4 subtests passed, 5 warnings**. Skips include unavailable disposable PostgreSQL and retained historical fixtures; see pytest output for individual reasons.
- Live sputtering command: `SCIENTRA_DISABLE_TINYFISH=1 backend/.venv/bin/python evaluations/v1_runs/overnight_commercial_validation/scripts/run_product.py --brochure inputs/PREVAC-Sputtering-Systems-v1.0.pdf --product-key prevac_sputtering --out-dir evaluations/v1_runs/overnight_commercial_validation/prevac_sputtering` — interrupted during paper enrichment after about 12 minutes without model-stream progress; no final pipeline report.
- Live Korvus command: `SCIENTRA_DISABLE_TINYFISH=1 backend/.venv/bin/python evaluations/v1_runs/overnight_commercial_validation/scripts/run_product.py --brochure "inputs/Korvus Brochure 2026.pdf" --product-key korvus --out-dir evaluations/v1_runs/overnight_commercial_validation/korvus_hex` — same paper-enrichment stall after about 12 minutes without model-stream progress; no final pipeline report.
- Targeted author-first canonical replays used one selected seed from each existing planner/screen population, `seeds_override`, `skip_screen=True`, and one investigation slot. PREVAC sputtering: three replays, three partial syntheses, three independent validator reports. Korvus: one worker timeout, followed by one saved protected-finalization recovery and a complete independent validator report; the research status remains incomplete.
- The post-fix validator-only replay on Pratiksha retained OpenAlex work IDs `W4383092709` / `W4416588176`, author ID `A5077299613`, abstract-only scopes and the third publication-time affiliation. Its independent assessment completed (score 41, hold); this is a separate validation run, not a rewrite of the original dossier.

## Files changed

- `backend/app/research_harness/canonical_pipeline.py`
- `backend/app/research_harness/hermes_gateway.py`
- `backend/app/research_harness/hermes_runner.py`
- `backend/app/research_harness/opportunity_models.py`
- `backend/app/research_harness/web.py`
- `backend/tests/test_hermes_gateway_and_qualification.py`
- `backend/tests/test_retrieval_providers.py`
- `backend/tests/test_v1_architecture_corrections.py`
- `docs/checkpoints/README.md`
- `docs/checkpoints/KEENABLE-TINYFISH-LIVE-RESEARCH-UPDATE.md`

The latest implementation change additionally removes the affiliation-array truncation in `canonical_pipeline.py`; its regression assertion is in `test_v1_architecture_corrections.py`.

## Deviations and remaining work

- The shared topic-extraction call has no stage-level timeout and hung twice on non-empty paper batches; that broad extraction path was stopped per the assignment's repeated-failure rule. B and C have targeted partial dossiers, but neither normal brochure run completed an end-to-end product evaluation.
- The pre-fix live validator packet exposed third-affiliation truncation; the fix now passes the three-affiliation regression and a post-fix live validator-only replay on retained publication evidence.
- The retained MBE investigator-to-dossier finalization was live-verified; the first MBE broad attempt's finalization contract failed before correction. The normal Sputtering targeted dossiers are partial and validator-complete. The Korvus timeout recovery is partial and validator-complete, but the main pipeline dossier remains correctly marked worker-timeout.
- Opportunity-alias deduplication still needs work before allocating deep slots from these two waterfalls; do not treat repeated seed aliases as independent prospects.
- Production integration, historical blind recall, provider reliability, broad independent adjudication, and all checkpoint acceptance gates remain open. No checkpoint is marked accepted.
