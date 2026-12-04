# Scientra V2 — first autonomous PREVAC Sputtering evaluation (4 December 2026)

## Executive result

The single authorized India campaign started on the expected `feat/scientra-v2` baseline and was stopped after 693.939 seconds because the coordinator made no observable progress while one model request remained reserved for more than ten minutes. The campaign did **not** complete synthesis or independent verification. It produced no opportunity records, dossiers, or specialist assignments, and therefore no sales-ready lead. No product or production code was changed. No campaign was restarted.

The run demonstrated autonomous initial product-oriented search and a procurement-oriented pivot. It did not demonstrate a complete autonomous commercial research workflow, useful specialist delegation, contextual comparison of opportunities, or sales actionability. The isolated evaluation does not establish V2 superiority or readiness for another live campaign.

## Assignment and boundary

- Product: `inputs/PREVAC-Sputtering-Systems-v1.0.pdf`; geography India.
- Starting branch/commit: `feat/scientra-v2` / `aa3f535f74741f9462a43649fccfd6eee08c16de`.
- Campaign ceilings: 60 model requests, 600,000 conservative reserved tokens, 120 logical research tools, 1,800 seconds external wall time, and at most three specialists.
- TinyFish was disabled because its billing/free status was not established. Keenable auth and billing preflight returned HTTP 200. The user reported a 100,000-request monthly free allowance. The billing endpoint did not expose remaining monthly allowance. It showed USD 397.952 account balance and nominal list price USD 0.004 per search/fetch. The model deployment was configured, but its service credit and dollar cost were unavailable from local credentials.
- The coordinator received the brochure, geography, and research objective. Historical candidate populations were not supplied. Existing V1 results were consulted only after the V2 run ended for comparison.
- Main, canonical V1, original inputs, and historical artifacts were not modified.

## Execution and observed behavior

The external process supervisor launched `backend/run_scientra_v2.py --execute-model` with the configured V2 budget and disabled TinyFish. The coordinator's first action searched for PREVAC sputtering specifications. Its next action fetched the manufacturer brochure. It then pivoted to Indian sputtering procurement and fetched an IIT Ropar multi-source RF/DC sputtering tender document. There were no specialist assignments, no OpenAlex calls, and no follow-up to establish whether the tender was active, awarded, withdrawn, or otherwise current.

The local state file still records `status=running`, `execution_status=running`, `synthesis_status=not_started`, and `verification_status=not_started`; it is retained without relabeling it complete or partial. It contains zero opportunity objects and zero dossiers. Its product profile is heuristic/incomplete and lists no parsed configurations, techniques, or supported capabilities. Thus the run did not establish manufacturer-specific capability-gap reasoning, temporal research intelligence, installed-base reasoning, external-facility dependence, or sales actionability.

After no state or ledger progress for more than ten minutes, the final model request remained reserved despite a configured 45-second request timeout. Earlier coordinator output included a response truncated with `finish_reason='length'`, a continuation attempt, and an HTTP 500 internal server error. The operator sent SIGINT to the local child process group at 693.939 seconds; the child exited 1. The external 30-minute deadline was not reached. Local PIDs/process group were confirmed exited. This only establishes local termination: provider-side cancellation of the outstanding request is **not confirmed**.

### Tender signal (deferred, not qualified)

The coordinator's procurement search returned and fetched the official IIT Ropar tender PDF for “Supply and Installation of A Multi-Source (Confocal Symmetry) RF/DC Sputtering System,” Tender Reference `CTP-EE/PA/2/2026-RnD`, Tender ID `2026_IITRP_918977_1`. The retained 29-page document states publication on 24 July 2026, bid submission ending 14 August 2026, and bid opening on 17 August 2026. Those procurement dates had passed by the 4 December evaluation date, so this was a historical tender signal, not a current open procurement opportunity. The award/withdrawal outcome, vendor fit, decision-makers, and an account-specific PREVAC differentiator were not established. The coordinator did not progress to a follow-up decision that interpreted this chronology. V1 retained IIT Ropar alias rows for the same tender, so this is not a newly established unique opportunity. No sales contact or buying intent was verified.

## Commercial output

- Actionable opportunities: **none established**.
- Qualified buyers or validated purchase opportunities: **none**.
- Completed or partial dossiers: **none**.
- Deferred signal: IIT Ropar tender above; lifecycle and PREVAC fit unverified.
- Rejected opportunities: none formally evaluated; the coordinator did not reach candidate assessment.

No unsupported funding, buying intent, current procurement status, or equipment gap is asserted.

## Resource ledger

| Resource | Observed use | Limit / uncertainty |
|---|---:|---|
| Model requests | 8 reserved | 60 maximum; one request remained reserved/outstanding at stop |
| Reported model tokens | 20,595 total: 18,801 prompt + 1,794 completion | 205,541 conservative tokens reserved; 600,000 maximum |
| Unknown model usage | 1 request | One usage-unknown request and one still-reserved request; actual provider-side completion/billing is unknown |
| Logical research tools | 4: two `search_web`, two `fetch_source` | 120 maximum |
| Keenable | 2 successful search calls; both reported `paid=false` | USD 0.008 nominal list value; reported paid amount USD 0. No Keenable fetch calls. Actual invoice not available; user reports these calls fall under free monthly allowance, remaining quota not exposed. |
| Direct source fetching | 2 tool calls, one successful tender fetch and one failed fetch | One failed call recorded in retrieval progress; provider charge not separately known. |
| OpenAlex / TinyFish | 0 / 0 calls | TinyFish disabled; OpenAlex unused. |
| Wall time | 693.939 seconds | 1,800-second external deadline; stopped by operator for nonprogress |
| Specialists | 0 assignments/results | Maximum concurrency 3 |

These are local harness/provider-ledger observations. They do not establish cancellation or final billing for the outstanding model request. No model dollar cost is known; unknown cost is not reported as zero.

## Comparison with retained V1 campaign

The retained canonical V1 Sputtering run lasted 888.46 seconds (14m48s), screened four and investigated two, and retained two dossiers: one completed with independent validation and one partial with validator timeout. It reported zero qualified buyers and zero validated purchase opportunities. The V1 summary documents identity-placeholder risk and that the IIT Ropar tender representative was omitted from its final waterfall despite multiple alias rows.

V2 independently selected a product-oriented search followed by procurement discovery and fetched the same IIT Ropar tender signal. It did not verify lifecycle or fit and did not turn it into an opportunity. V2 had no specialists, dossiers, or validator output; V1 had two dossiers and one completed validator. Both runs established zero buyers. This is an exploratory comparison with different execution budgets and stopping outcomes, not a controlled comparison or evidence of architectural superiority.

## Direct answers and readiness

- **Did the coordinator operate autonomously?** Yes, for initial brochure/specification discovery and a procurement-first pivot; no manual research findings were injected.
- **Did specialists contribute useful research?** No specialists were assigned before the stall.
- **Did V2 demonstrate temporal and capability-gap intelligence?** Only the raw fetched source permits us to classify the tender as historical from its passed bid dates. The coordinator itself did not reach a follow-up decision demonstrating that interpretation. It did not establish ongoing science, installed base, or a product-specific gap. Product-profile extraction remained heuristic.
- **Did it produce a lead an experienced technical salesperson should pursue?** No verified, actionable lead. IIT Ropar is a deferred procurement signal requiring status and fit verification.
- **What prevented stronger results?** A non-progressing model request persisted beyond the configured request timeout; prior truncation/continuation and HTTP 500 behavior preceded the stall. Synthesis, independent verification, opportunity assessment, and dossier finalization never began.
- **Is V2 ready for another autonomous live campaign?** No. Preserve this failure evidence and review the model-request timeout/cancellation behavior and run lifecycle before any separate authorization. This report does not authorize another run or start an engineering correction cycle.

## Artifacts and verification commands

Raw campaign files, local state, source receipts, budget ledger, product-profile cache, process supervisor record, stdout/stderr, and closeout accounting are under [`evaluations/scientra_v2/first_autonomous_sputtering_2026-12-04/`](../../evaluations/scientra_v2/first_autonomous_sputtering_2026-12-04/). The supervisor wrapper is evaluation-only; no V2 production files changed. It now classifies a nonzero child exit as `child_failed` instead of incorrectly retaining the default `completed` reason.

Commands executed / checks recorded:

- `python run_supervisor.py` — exit 2 after operator SIGINT and child exit 1; runtime 693.939 seconds. No campaign restart.
- `git rev-parse HEAD` — `aa3f535f74741f9462a43649fccfd6eee08c16de` at start.
- `git status --short --branch` — feature branch at upstream baseline before artifacts; only this evaluation folder and pre-existing untracked `inputs/` afterward.
- `ps -p 8112,8113 -o pid=,stat=,command=` — no remaining campaign processes at closeout.

The run's untracked original brochures remain excluded from the commit. This report is a failure/partial-execution record, not checkpoint acceptance or production validation.
