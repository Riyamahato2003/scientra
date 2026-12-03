# Keenable and TinyFish retrieval integration

Date: 4 December 2026
Scope: provider authentication, bounded search/fetch comparison, and the existing Hermes retrieval contract.

## Result

The local Hermes retrieval runner now uses authenticated Keenable REST search and fetch as its primary provider, with TinyFish Search and Fetch as the fallback. The fallback runs when Keenable errors, returns no usable search hits, or cannot extract the requested page. Existing direct HTTP/PDF retrieval, OpenAlex and research tools remain available. The runner no longer constructs Parallel or Exa clients. This does not mark the experimental harness commercially or operationally accepted.

The agent-facing `scientra_web_search` and `scientra_fetch_source` contracts remain in place. Keenable fetch requests ask for source text without prompt summarization and request live retrieval. TinyFish fetch requests ask for Markdown and live retrieval (`ttl: 0`). TinyFish search is capped at 25 attempts per run, below its documented 30 requests/minute free rate limit. TinyFish per-URL batch failures are treated as extraction failures and may trigger the fallback.

## Provider checks

- Keenable `GET /v1/auth/user`: HTTP 200. Response/account details were not recorded.
- Keenable `/v1/billing`: HTTP 200. The API exposed billing balance and prices but did not expose remaining free monthly allowance or auto-top-up settings in the returned fields. The console-only allowance and auto-top-up state remain unverified; no top-up or paid operation was initiated.
- Keenable Search: three India-focused queries, all HTTP 200 with 10 results each. Per-query keyword relevance proxy counts were 10/10, 10/10, and 10/10. These counts are lexical screening only, not human relevance judgments. Publication-date fields appeared on 3, 0 and 9 results. Every response reported `paid: false`.
- TinyFish Search: the same three queries, all HTTP 200 with 10 results each. Per-query keyword relevance proxy counts were 10/10, 7/10, and 10/10. These counts are lexical screening only, not human relevance judgments. Date fields appeared on 3, 1 and 9 results. TinyFish responses did not expose billing usage fields.
- Keenable live Fetch: HTTP 200, source content returned (1,365 characters) for an arXiv page.
- TinyFish live Fetch: HTTP 200, source content returned (3,607 characters), with no per-URL errors, for the same arXiv page.

The small probe establishes that both keys authenticate for the tested endpoints and that both providers can return scientific-source text. It does not establish broad scientific recall, extraction accuracy, or comparative production quality.

## Configuration and security

- Added `KEENABLE_API_KEY` and `TINYFISH_API_KEY` empty names to `.env.example`.
- Stored the supplied keys in the existing ignored `.env`, preserving its other variables; permissions are `0600`. `.env` is not tracked by Git.
- No provider key was added to source, reports, journals, prompts or tracked environment examples.
- The optional TinyFish coding-agent CLI/MCP setup was not installed; the application uses REST as assigned.
- Auto-top-up and wallet settings were not changed. The Keenable endpoint did not expose the actual setting, so that setting needs a console check before high-volume use.

## Files changed

- `backend/app/research_harness/web.py`: REST adapter, provider fallback, preserved search metadata, and fetch final-URL/title/provider provenance.
- `backend/app/research_harness/hermes_runner.py`: use the new adapter instead of Parallel/Exa and cap provider search at 25 calls per run.
- `backend/tests/test_retrieval_providers.py`: fallback contract coverage.
- `.env.example`: empty variable names.
- `.env`: local secrets only; ignored and mode 0600.
- This report.

## Verification

- Focused regressions after the final corrections: **117 passed**.
- Full backend suite: `backend/.venv/bin/python -m pytest backend/tests -q -rs` — **586 passed, 64 skipped, 5 warnings, 4 subtests passed**. Skips require disposable PostgreSQL or retained historical fixtures.
- `ruff check --select F` on the changed Python modules and new test — **passed**. Broad Ruff still reports existing import/style findings across the experimental modules; the changed lines introduce no Ruff findings. Unrelated legacy lint cleanup was not performed.
- The earlier low-volume provider checks described above passed. No canonical research run was dispatched during that first integration pass.

## Requirements and remaining work

- Provider REST schemas and authentication: implemented against official API documentation.
- Search and fetch fallback: implemented within the existing provider contract; research prompts and scientific reasoning were not changed.
- Broad benchmark: pending a larger, human-reviewed corpus and a predeclared relevance/extraction rubric.
- Verify Keenable's remaining account allowance and auto-top-up in its billing console; the API response did not expose those fields.
- Confirm TinyFish account's actual free quota/wallet behavior in its console if usage beyond the verified free probes is planned.
- The canonical scientific pipeline was not dispatched; no end-to-end research propagation claim is made.

## Final corrections and current run gate — 4 December 2026

The provider adapter was corrected to classify `HTTPError` before `URLError`, distinguish protocol decoding failures from transport failures, and maintain separate Keenable/TinyFish circuits for search and fetch. Authentication/quota failures stay suppressed for the run; rate limits honor numeric or HTTP-date `Retry-After`; transient network/server failures cool down and may recover. Empty search and partial extraction results fall back to TinyFish without marking the source absent or permanently denied. Redirected extraction URLs are checked with the existing public-destination validator.

Per-provider search/fetch calls, successes, failures, fallbacks, cache hits, reported credits and monetary charges are recorded in the existing journals/provider resource usage. The active gateway counters no longer increment Exa metrics. File-backed versions of the existing shared budgets now enforce search, managed fetch, direct-fetch and TinyFish search caps across subprocess workers. Keenable retains its separate 350-call shared provider-search ceiling; TinyFish receives a separate 25-search run cap, below its published per-minute free limit.

Billing console check was read-only. Keenable showed 99,991/100,000 monthly free requests remaining, $0 prepaid balance and auto top-up off. TinyFish did not display remaining free allowances; its wallet showed $9 and automatic top-ups off, with paid spending available from that wallet. Therefore, Keenable use is verified against its free balance, but TinyFish requests cannot be guaranteed free. The larger benchmark and canonical pipeline run were stopped before provider calls, as required by the paid-overage gate. Details are in the local ignored artifact `evaluations/v1_runs/keenable_tinyfish_2026-12-04/billing_gate.md`.

The bounded comparison still outstanding is the exact 15-query list in the assignment plus ten same-source extraction documents; no comparison scores or provider recommendation are claimed. The authorized PREVAC MBE canonical run also remains unstarted. Continue only after TinyFish's paid wallet spending is disabled or the owner otherwise verifies sufficient remaining free quota and prevents wallet-funded overage.

## Authorized retrieval benchmark and canonical run — 4 December 2026

The owner supplied new evidence that Keenable had 99,991 free requests remaining, zero prepaid balance, and auto-top-up disabled. The owner also supplied TinyFish's Hobby allowances and authorized checking its Search run history and Fetch usage endpoint. The owner explicitly authorized proceeding with both providers if free capacity was sufficient, and directed that uncertainty not block Keenable-only evaluation. The documented TinyFish history was checked read-only: 38 Search records and 12 Fetch records for the current UTC day window, one page each with `has_more=false`. All 15 benchmark queries appeared twice in TinyFish history (30 calls total), an unplanned repeated pass; ten selected URLs appeared in Fetch history with `completed` status. This established sufficient capacity for the bounded assignment. No paid service, top-up, or auto-reload was used.

The paired benchmark ran all 15 prescribed queries with top-ten results and all ten selected public extraction URLs. The retained response set contains 15 successful Search calls per provider (average latency 1.084s Keenable and 1.264s TinyFish). Manual review found strengths by source type: TinyFish more often surfaced official ANRF/PAIR, Indian spintronics, and IGCAR MBE pages; Keenable did better on deposition-equipment planning, the I-STEM sputtering equipment record, and primary INOX/lab sources. Recruitment was near-tied. Both providers missed on the IIT Bombay procurement PDF; TinyFish returned CAPTCHA text for I-STEM while Keenable extracted the record. Keenable returned MITS PDF content but attributed the returned URL to the site homepage; TinyFish preserved the PDF URL. Full query-level judgment counts and raw responses are in ignored local artifacts `evaluations/v1_runs/keenable_tinyfish_2026-12-04/evaluation_report.md` and `search_benchmark/`.

The canonical PREVAC MBE / India pipeline then completed: 19 raw seeds, five screened, two promoted for deep investigation, and two final dossiers. The dossiers are Ankush Bag (current IIT Guwahati affiliation after an IIT Mandi move; buying confidence 38, outreach 49, hold) and Malleswararao Tangi / IIT Guwahati QMEL (existing commissioned MBE; buying confidence 20, outreach 25, disqualify for a new-system sale). No dossier reached the 80 buying-confidence or 70 outreach thresholds. Scientific enrichment returned 15 deduplicated papers from 16 OpenAlex hits, but exact author–institution matching attached no publication to either dossier. Both investigation tasks are incomplete: Ankush Bag reached the 16-iteration limit and Malleswararao Tangi's worker was killed at timeout. Two first-step decisions were saved, but no observation records were persisted and neither cross-questioning loop completed. Independent validation completed for both dossiers. Therefore this run does not verify complete evidence propagation or end-to-end acceptance.

The canonical resource ledger records 1,181,197 tokens across 116 model calls, 80 successful Keenable Search calls all marked free, 16 successful OpenAlex calls, and 32 direct-fetch calls with two failures. Pipeline wall time was 1,119.99 seconds. TinyFish was not invoked by the canonical run because Keenable remained healthy; its independent search and fetch behavior was exercised by the comparative benchmark. Keenable usage metadata showed no paid requests. The retained comparison pass shows 15 Keenable Search calls and nine successful Fetch result rows; TinyFish's complete history confirms two benchmark Search passes, but the first pass response bodies were not retained. TinyFish returned no per-request charge data, and the model resource ledger does not expose model-provider charges.

Artifacts are under `evaluations/v1_runs/keenable_tinyfish_2026-12-04/` (ignored local evaluation outputs). No code, planner, scoring, qualification, or architecture changes were made. The integration is not marked end-to-end accepted: the incomplete investigation and absent observation/publication propagation must be reviewed as a separate research-quality issue. This run did not rerun the backend suite. `main` remains unchanged.

## Final scientific-evidence verification — 4 December 2026

The targeted follow-up used only the retained Ankush Bag and Malleswararao Tangi opportunities; no broad discovery ran. Known-researcher publication lookup now accepts the resolver's `resolved` status (the former caller expected `verified`, so author-specific lookup could be skipped), and it filters returned works by exact OpenAlex author ID before attaching verified attribution. The investigator prompt requests identity and affiliation verification before author-ID retrieval and selects papers against PREVAC MBE capabilities. Broad topic enrichment remains available for unknown identities but is skipped for these controlled known-identity seeds.

The second bounded attempt produced an author-specific OpenAlex identity for each candidate and selected one paper for Ankush Bag (DOI `10.1063/1.4902090`) and four for Malleswararao Tangi (DOIs `10.1117/1.jnp.12.043511`, `10.1016/j.nanoen.2018.10.031`, `10.1063/1.4995976`, `10.1186/s11671-019-2870-9`). The returned records assert per-work author match and preserve DOI, title, date, methods and abstract passages. Affiliation context is in the investigator narrative (IIT Mandi → IIT Guwahati for Bag; KAUST publication affiliations and MPI 2022–23 context for Tangi), but the selected-work rows do not retain a structured per-work publication-time affiliation field. All five records are abstract-only; full text/scientific passage extraction remains unavailable in this run. This is a documented evidence-quality limitation.

Both actual Hermes investigators autonomously invoked author-resolution/retrieval and the observation tool. Quote-backed observation totals are 3 for Bag and 11 for Tangi in the retained observation store; the Tangi count includes observations from both bounded attempts. Durable decision journaling contains three entries across the two opportunities. The independent validators received the original observation packet and returned complete assessments: Bag, 49/100, `reinvestigate` because current IITG MBE access, a specific gap, funding and timing remain unverified; Tangi, 32/100, `hold` because QMEL reports an eleven-material UHV MBE, 1300 °C heating and connected XPS commissioned in 2023, with no incremental need established. Neither was forced to qualify as a buyer. Dossiers and validation output are retained locally.

Completion handling now reconciles a missing final result with durable task state so a timed-out/running worker is classified incomplete rather than `not_run`; the existing journals preserve observations on interruption. Nevertheless, both investigator tasks exhausted 14 iterations on attempt 2 and remain `incomplete` with stop reason `max_iterations`, even though each returned a structured assessment consumed by its independent validator. Thus evidence propagation and validator receipt are demonstrated, but successful Hermes stop/completion and completion of the adaptive follow-up loop are not. The iteration ceiling was not raised further; no additional run was started.

For this retained run, the resource ledger reports 865,891 model tokens across 74 model calls, 688.143 seconds of aggregate recorded execution, seven OpenAlex calls, 25 successful Keenable Search calls (all marked free; zero paid requests), zero TinyFish calls, and no provider-reported monetary charge. Ledger `charge_usd_micros` is an estimated Keenable unit value, not a reported or incurred charge; the authoritative `paid_requests` count is zero. Keenable Fetch was not used. Artifacts, including the two investigator results, observation/decision journals, validators, dossiers and pipeline/resource reports, are under `evaluations/v1_runs/keenable_tinyfish_2026-12-04/final_scientific_evidence/` (ignored local outputs).

The final full backend suite `backend/.venv/bin/pytest -q` passed: 592 passed, 64 skipped, 4 subtests passed, and 5 warnings in 8.80 seconds. Skips are existing environment/fixture skips. A preliminary host-Python invocation lacked project dependencies and was discarded; the repository virtual-environment run is authoritative. No further architecture or scoring changes were made; `main` is unchanged. Remaining blockers are successful agent completion/adaptive follow-up and structured publication-time affiliation persistence.

## Final integration closure corrections — 4 December 2026

This closure used retained evaluations and deterministic regressions only; no broad discovery, two-researcher rerun, or model finalization call was made. The saved 2026-12-04 dossiers remain historical outputs and are not rewritten by these code changes.

`ObservationStore` now persists author-verified OpenAlex works under each opportunity as `scientific_publications`, including DOI/work ID, verified author ID, publication-time affiliations, publication date, evidence scope, and original abstract passages. The gateway writes these records directly from the author-publication tool response after exact author-ID authorship filtering. The canonical live path retains topic-first paper discovery, then runs profile-directed author-ID retrieval for each promoted known researcher. Controlled seeds and ordinary live discovery use the same path. Investigator summaries are not the source of dossier publication identity. The persisted records are attached to the seed, passed in full to independent validation (all matching publications, not only the previous three-record default), and included in final dossiers.

The validator packet now includes all scoped observations instead of silently truncating to ten; it explicitly reports that material contradictions are included. Dossier publication IDs come from persisted verified records. Generic investigator publication objectives are formed from the uploaded product family/profile; the hardcoded MBE query instruction was removed.

The Hermes worker now caps research turns below the supplied ceiling and then reserves one bounded finalization turn with `enabled_toolsets=[]`. That call receives the captured research response, persisted verified publication records and quote-backed observations. It cannot invoke search/fetch tools. The worker separately records `research_completed`, `synthesis_completed`, and `synthesis_status` (`completed`, `synthesized_partial`, or `failed`); the existing investigation completion state remains tied to research execution, so successful synthesis does not relabel budget-exhausted research as complete. The outer worker timeout includes a fixed 45-second finalization reserve.

Focused deterministic integration tests: 53 passed across the gateway and architecture-correction suites, covering tool-to-store persistence and reload, candidate-key consistency, dossier and validator propagation, publication passages and affiliation, more than ten observations including a contradiction, product-derived search objectives, and one-turn no-tool finalization. Full backend regression suite: 597 passed, 64 skipped, 4 subtests passed, 5 warnings in 9.05 seconds. The final structured-assessment guard and synthesis-error fallback refinements were checked by the focused gateway/architecture suites (55 passed before a concurrent screen-priority test appeared in the shared worktree). After the final publication-store identity guard, the eight integration-specific tests passed. A later broad focused run reported 54 passed and one failure in that concurrent screen-priority test, which is outside this assignment and was not staged. The final integration corrections are source changes only; no new evaluation artifact was generated. The retained evidence inputs remain under `evaluations/v1_runs/keenable_tinyfish_2026-12-04/final_scientific_evidence/`. Known limits: OpenAlex returns abstract excerpts rather than guaranteed full text; publication relevance is bounded by the product-directed OpenAlex query; the existing retained dossiers are not retroactively mutated; live end-to-end finalizer behavior is verified deterministically, not by a new model call.
