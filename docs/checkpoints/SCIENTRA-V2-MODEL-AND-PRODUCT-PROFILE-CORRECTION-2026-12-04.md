# Scientra V2 Model Execution and Product Profile Correction

Date: 4 December 2026
Branch: `feat/scientra-v2`
Starting commit: `9f285cf525bc001c1b34e5571296705ce9dc4a0a`

## Executive summary

The retained PREVAC Sputtering V2 run did not reach investigation. Its coordinator remained in Hermes' streaming monitor after continuation, iteration exhaustion, a summary attempt and an HTTP 500. The final run state was left `running`; the campaign closeout recorded 8 model reservations, 20,595 reported tokens, one usage-unknown request and one outstanding reservation. The retained product profile was a heuristic fallback with no extracted models, techniques, configurations or applications.

The V2 path now defaults to one non-streaming chat-completion request in a killable local process for each structured model decision. Hermes remains selectable for comparison. Deadlines reach coordinator, specialist, retrieval-timeout configuration, verifier and finalization paths. Live runs reject unusable product profiles before research starts. Page-level extraction from the supplied PREVAC brochure now yields a usable profile with 44 exact-quoted claims and page locators. A generic scope guard keeps substrate-holder fit and control/configuration features from being represented as deposition techniques.

The focused regressions and complete backend suite pass. This establishes reliable independent components and a usable manufacturer input; it does not demonstrate another end-to-end research run. A single supplied-lead experiment is reasonable after review, with an external wall-clock supervisor and provider-side usage/cancellation still treated as uncertain.

## Root-cause findings

### Model execution

**Confirmed:** `HermesCoordinatorModel.decide` called `_HermesTurnTransport.invoke`, which called `agent.run_conversation`. The retained stdout records truncation and automatic continuation, max-iteration exhaustion, summary generation, and an HTTP 500; stderr terminates in Hermes `_StreamingCall._monitor_loop` after the operator interrupt. V2's run loop did not pass its deadline or cancellation callback into `decide`, `verify`, or their transport calls. The model request could therefore remain inside Hermes' streaming lifecycle after V2's own execution budget had stopped making progress.

**Not established:** the HTTP 500's upstream cause, whether Hermes caused the provider's HTTP 500, and whether the provider stopped processing the request when the local operator stopped the run. The later successful Hermes short diagnostic shows the path can complete; it does not prove Hermes more reliable or less reliable than the direct path.

The first diagnostic direct call also returned HTTP 400, and that attempt's provider error body was not retained. After removal of the Hermes-agent construction probe and adoption of endpoint/model-appropriate token-limit parameters, the same configured deployment returned a valid short JSON response. The exact cause of that first 400 remains unresolved.

### Product profile

**Confirmed:** the retained `manufacturer_profile` was `brochure_heuristic`, had `extraction_usage_status="not_attempted"`, and contained empty models, supported techniques, configurations and applications. It was accepted as context for the live campaign. The old LLM extraction path used `agent.run_conversation` on a large selected brochure window, then broadly fell back to the heuristic profile without making the live entry point reject it.

The original PDF has 20 text-bearing pages. In the bounded diagnostic, the first page-chunk response used exactly the 1,600-token cap and failed JSON parsing; a 3,200-token retry again reached the cap. This confirms output truncation was one failure mode. A later 6,000-token, concise page-chunk extraction reached a `ValueError` after several valid chunks. Relaxing only the invalid fatal conflict between page-level product-family labels allowed the same extraction to complete. The earlier exact exception message was not persisted; that final root cause is inferred from the one behavioral change followed by success.

The profile itself was also semantically reviewed against the source PDF. A page 15 statement about plate holders for several deposition techniques was initially classified as a system-supported technique. It establishes holder/application compatibility, not that this instrument family performs every technique named. A generic category rule now routes that statement to compatibility. Page 11's multi-magnetron arrangement and page 17's automated/manual control statement are similarly categorized as configuration capabilities.

## Implementation summary

- `backend/app/scientra_v2/direct_transport.py`: added a single non-streaming OpenAI-compatible request in an isolated local worker; no SDK retries; explicit HTTP and absolute-operation limits; parent-enforced cancellation and termination; output-token and response-size checks; usage reporting and unknown-usage accounting. Output caps can be set by role. Provider-side cancellation remains unknown after local termination.
- `backend/app/scientra_v2/hermes_adapter.py`: retained the Hermes transport for comparison while allowing the typed V2 coordinator/specialist/verifier adapters to receive lifecycle controls.
- `backend/app/scientra_v2/coordinator.py` and `models.py`: propagate deadline/cancellation through coordinator and verifier calls, stop/finalize when a decision returns late, and persist interrupted, partial or failed states accurately after the run loop starts.
- `backend/app/scientra_v2/tools.py`: extracts the local brochure in page-grounded chunks; validates exact quotes and locators; records reported usage; refuses to cache or treat empty heuristic output as a successful profile; caps retrieval client timeouts to remaining operation time; and normalizes holder-use and configuration/control evidence categories.
- `backend/app/research_harness/product_profile.py`: adds source-located profile evidence, additional profile fields, a research-usability gate and summary propagation of cited brochure claims.
- `backend/run_scientra_v2.py`: starts its absolute deadline before bootstrap, uses the direct transport by default with Hermes selectable via `--model-transport hermes`, applies a 6,000-token cap only to brochure extraction, and refuses to start autonomous research with an unusable product profile.
- `backend/tests/test_scientra_v2_model_transport.py`, `backend/tests/test_scientra_v2_product_profile.py`, and `backend/tests/test_scientra_v2_integration.py`: exercise the actual local HTTP transport boundary, profile quality gates and lifecycle propagation.

No canonical V1 execution route, database schema, external search provider, or commercial-scoring behavior was changed. The Sputtering campaign was not restarted.

## PREVAC profile result

The retained raw model extraction is `evaluations/scientra_v2/root_cause_diagnostics_2026-12-04/run_20261204T095611Z/prevac_product_profile_retry.json`. It contains 44 page-located claims, 10 model/configuration names and reported extraction usage of 9,225 prompt plus 10,474 completion tokens. A derived, reviewed profile is in `prevac_product_profile_reviewed.json`; `profile_scope_review.json` records each deterministic category correction. The raw extraction remains intact.

Among the brochure-supported evidence are DC/RF/pulsed-DC and reactive sputtering, a semi-industrial configuration with electron-beam evaporation, stated base-vacuum options, gas-line configuration, listed substrate heating ranges, optional plasma emission monitoring, in-situ characterization options, and sample-holder sizes. These are brochure statements, not claims that every model includes every option. The brochure also says technical specifications can be customized; no configuration-specific quote, price, delivery commitment or capability beyond the quoted pages is inferred.

## Bounded model diagnostics

The diagnostic artifacts are retained under `evaluations/scientra_v2/root_cause_diagnostics_2026-12-04/`. There was no live search, fetch, Keenable, TinyFish, or commercial discovery request.

| Diagnostic | Result |
|---|---|
| Short direct structured response | First pre-fix request failed HTTP 400 with unknown usage; a later direct request returned valid JSON (26 prompt, 14 completion tokens). |
| Coordinator packet | Completed in 9.0 seconds and selected a primary IIT Ropar tender source read as the next action. This used retained V2 state; it was not a new discovery or tender verification. |
| Retained V1 evidence packet | Completed in 7.4 seconds; corrected the stale “ongoing” label for a BRNS project documented as ending 31 March 2020, kept need and budget unknown, and recommended hold. |
| Local PREVAC brochure | Completed from all page groups after bounded retries and scope normalization; usable profile, 44 located source claims. |
| Hermes short-prompt comparison | Completed in 4.7 seconds with valid JSON. This one short response is not a reliability comparison. |

Across all diagnostic attempts, the shared ledger records 17 model invocation reservations (16 direct transport invocations and one Hermes invocation), 194,101 conservatively reserved tokens, 52,145 provider-reported tokens, and one invocation whose usage is unknown. The reported total is not a cost estimate. The configured model endpoint did not expose price or account-credit data. The standalone direct transport made one HTTP chat-completion request per invocation in local boundary tests; the pre-fix attempt and Hermes SDK may make additional non-model metadata requests, so total physical provider HTTP traffic cannot be confirmed from this ledger alone. Total supervised diagnostic elapsed time across attempts was about 407 seconds, below the cumulative 15-minute limit. No local worker remained after each supervisor closed.

## Verification

### Deterministic regressions

Failure-injection coverage includes a delayed HTTP response that proves the local worker exits at its absolute timeout; cancellation that kills the worker; HTTP 500 without retry; a provider response exceeding output limits; `finish_reason="length"`; malformed coordinator JSON with one bounded repair; role-specific cap reservation and transmission; run-loop deadline expiry; coordinator/verifier lifecycle propagation; interrupted-state persistence; empty brochure extraction; and rejection of incomplete profile-cache reuse. The focused model/profile/coordinator/integration suite passed: **47 passed**.

### Full backend suite

`cd backend && .venv/bin/pytest -q -rs` completed with **683 passed, 64 skipped, 5 warnings, and 4 subtests passed**. The skipped tests require a disposable PostgreSQL database or historical fixture corpora that were unavailable in this checkout. Raw output is in `verification/backend-pytest.txt`.

Changed-scope Ruff lint passed, with `E501` ignored only when checking the already-modified legacy `product_profile.py`; the current file has 16 inherited long-line findings (the branch's HEAD version had 24). Changed-scope Ruff formatting passed. The complete backend Ruff check still reports the repository's existing broad lint backlog (832 findings at the time of the full check); complete backend format-check reports 23 files would be reformatted. Full outputs are retained in `verification/ruff-backend-full.txt` and `verification/ruff-format-backend-full.txt`. `git diff --check` passed. Python bytecode compilation passed for changed Python modules and verification scripts.

Database-dependent integration behavior, live retrieval timeouts, provider-side cancellation, and another end-to-end supplied-lead run remain unverified.

## Readiness recommendation

The system is ready for review before **one bounded supplied-lead experiment**, not an autonomous discovery campaign. Keep the lead and source packet frozen, use the corrected V2 direct path, put an external absolute-deadline supervisor over the complete process, reserve explicit synthesis/verification budget, and stop if profile quality or usage accounting is unknown. Continue to report provider-side cancellation and unpriced model usage as unknown. The experiment should judge whether the fixed product facts and a single real lead can flow through research, validation and finalization; it should not be treated as evidence of general V2 superiority or commercial lead-generation performance.
