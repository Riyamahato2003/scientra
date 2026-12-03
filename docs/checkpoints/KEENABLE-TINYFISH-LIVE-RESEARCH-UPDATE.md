# Keenable Retrieval and Live Research Update — 4 December 2026

## Scope and baseline

This update continues the authorized bounded PREVAC/Korvus evaluation on branch `codex/keenable-tinyfish-retrieval`. The starting commit was `9529e9fb1f4141c7c9b0e1550ba8e1e6df1d483d`, which already contains publication persistence, publication-time affiliation, validator propagation, generic product queries, and protected finalization. Those mechanisms were inspected and not reimplemented. `main` was not changed. The pre-existing untracked `inputs/` directory is local manufacturer source material and remains uncommitted.

## Findings and changes

- Fixed screen-priority regression: structured screening now carries compact, evidence-backed priority fields into the waterfall. Ranking combines those fields with discovery evidence, records reasons for each score, and uses a stable opportunity-ID tie-break. Missing/unknown evidence adds no positive score; completed procurement is penalized. A synthetic regression test covers order independence and the absent-need gate.
- Preserved screen priority assessments in parsed worker results and the waterfall. This changed the PREVAC sputtering run's top-five order from discovery-order behavior to evidence-weighted ranking.
- Added a compact commercial opportunity type and technical/strategic engagement rationales to investigator output. These labels do not change buying-intent thresholds or claim an unverified purchase.
- Added `SCIENTRA_DISABLE_TINYFISH=1` support, used for live evaluation so all retrieval stayed on Keenable and did not invoke a potentially billable TinyFish fallback.
- Protected finalization now requests the investigator's dossier-consumed top-level schema and skips redundant synthesis when a complete structured investigation is already available. Finalization status is persisted. Compact scientific context retains OpenAlex work/author IDs and publication-time affiliation while fitting a bounded prompt.
- Validator evidence packets preserve identity and contradiction evidence and group duplicate claims without mixing opportunities.

## Live research evidence

### PREVAC MBE

The initial broad MBE run produced useful discovery and screening evidence but two promoted investigator attempts ended with structured-output failures because the old finalizer response was nested. That run was stopped before repeating the same failure. The prompt contract was corrected, then exercised with one bounded model call against retained evidence; it returned the required dossier keys.

A one-candidate canonical replay for Biswajit Khan completed investigator-to-dossier finalization and ran an independent validator. It persisted DOI `10.1002/smll.202504150`, OpenAlex work `W4415435652`, verified author `A5018917288`, publication-time IIT Delhi affiliation, and an abstract-only evidence scope. The dossier classified the case as strategic scientific engagement (outreach 49, buying confidence 43), not a qualified buyer. Evidence supported a shared IIT Delhi MBE facility and a tender timeline, but neither an individual purchase plan nor a link between that tender and the researcher. The replay used 20 model calls / 312,648 tokens, 4 OpenAlex calls, 6 Keenable searches, and no TinyFish calls. Two direct fetches failed. The independent validator's packet initially omitted OpenAlex IDs and publication-time affiliation; a regression test now verifies these fields survive compacting. That exact metadata fix has not yet been exercised in a subsequent live validator run.

### PREVAC sputtering

The next live run used `inputs/PREVAC-Sputtering-Systems-v1.0.pdf`, 20 candidate limit, five investigation slots, two workers, and TinyFish disabled. Discovery produced 20 raw seeds and 14 completed screens before the process entered paper enrichment. The waterfall promoted five candidates. Its leading evidence included a postdoctoral GaN-on-diamond project using magnetron-sputtered AlN (no documented equipment/funding/procurement need), and an official ANRF–PAIR retender for parts, installation, testing and commissioning on an existing sputtering unit (not a new system purchase). Other candidates lacked verified attribution or buying evidence. The updated priority order therefore preserves promising scientific work while surfacing verified equipment/procurement evidence and clearly penalizing unsupported demand.

The run's persisted ledger shows 104 model calls, 629,984 tokens, 13 OpenAlex calls, and 58 Keenable searches, all recorded as free requests; zero TinyFish and zero paid requests. It recorded 728 seconds execution time before interruption. The paper-enrichment model stream made no progress for roughly 12 minutes, with no active worker subprocess. It was interrupted; no investigator or validator ran for sputtering. Artifacts remain in ignored local directory `evaluations/v1_runs/overnight_commercial_validation/prevac_sputtering/`.

### Korvus HEX

The Korvus run used `inputs/Korvus Brochure 2026.pdf`, the same limits, and TinyFish disabled. It produced 20 raw candidates, 19 completed screens, and a five-candidate evidence-weighted waterfall before entering paper enrichment. Leading candidates included IIT Roorkee GaN-on-diamond research using sputtered AlN and a Central University of Himachal Pradesh equipment expansion programme with an awarded funding pathway. The first three C.U. Himachal candidates largely describe the same programme and require deduplication/identity reconciliation before any investigator slot is spent; their shared evidence does not establish multiple independent buying opportunities.

The persisted ledger shows 120 model calls, 724,030 tokens, 34 OpenAlex calls, 66 Keenable searches (recorded free), and zero TinyFish or paid requests. It recorded 935 seconds execution time before interruption. The same paper-enrichment model stream made no progress for over 12 minutes, with no worker subprocess or enrichment artifacts. It was interrupted before investigators or validators ran. Artifacts remain in ignored local directory `evaluations/v1_runs/overnight_commercial_validation/korvus_hex/`.

The repeated live enrichment stall is the current blocker for completing PREVAC sputtering and Korvus HEX dossier evaluations. Do not infer either product failed scientifically or commercially. Resume only after diagnosing the shared live model-stream stall; the retained planner, screen, waterfall and provider ledgers remain available.

## Requirements mapped

- Scientific evidence remains tied to verified author identity, publication scope, publication-time affiliation, source locators and uncertainty.
- Shared facilities, tenders for components, and publications are not treated as purchase intent or proof of a new system purchase.
- Commercial type and technical/strategic engagement are separate from buying confidence and outreach qualification.
- Bounded retrieval stayed on Keenable; TinyFish fallback was disabled for these runs.
- The pipeline retains deterministic validation and protected finalization; no live customer technical commitment was produced.

## Commands and actual results

- Focused regressions from `backend/`: `.venv/bin/pytest tests/test_v1_architecture_corrections.py tests/test_hermes_gateway_and_qualification.py tests/test_retrieval_providers.py -q` — **83 passed**.
- Changed-file lint from `backend/`: `.venv/bin/ruff check --select F ...` — **All checks passed**.
- Full backend suite from `backend/`: `.venv/bin/pytest -q -rs` — **605 passed, 64 skipped, 4 subtests passed, 5 warnings**. Skips include unavailable disposable PostgreSQL and retained historical fixtures; see pytest output for individual reasons.
- Live sputtering command: `SCIENTRA_DISABLE_TINYFISH=1 backend/.venv/bin/python evaluations/v1_runs/overnight_commercial_validation/scripts/run_product.py --brochure inputs/PREVAC-Sputtering-Systems-v1.0.pdf --product-key prevac_sputtering --out-dir evaluations/v1_runs/overnight_commercial_validation/prevac_sputtering` — interrupted during paper enrichment after about 12 minutes without model-stream progress; no final pipeline report.
- Live Korvus command: `SCIENTRA_DISABLE_TINYFISH=1 backend/.venv/bin/python evaluations/v1_runs/overnight_commercial_validation/scripts/run_product.py --brochure "inputs/Korvus Brochure 2026.pdf" --product-key korvus --out-dir evaluations/v1_runs/overnight_commercial_validation/korvus_hex` — same paper-enrichment stall after about 12 minutes without model-stream progress; no final pipeline report.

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

## Deviations and remaining work

- Live PREVAC sputtering and Korvus evaluations remain incomplete due to the repeated shared enrichment stall. Do not treat completed discovery/screening as a validated dossier evaluation.
- The latest compact-validator identity fix has deterministic test coverage but needs live validator confirmation on the next successful product run.
- The retained MBE investigator-to-dossier finalization was live-verified; the first MBE broad attempt's finalization contract failed before the correction.
- Production integration, historical blind recall, provider reliability, broad independent adjudication, and all checkpoint acceptance gates remain open. No checkpoint is marked accepted.
