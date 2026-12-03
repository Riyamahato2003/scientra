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
