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

- Focused tests: `backend/.venv/bin/python -m pytest backend/tests/test_retrieval_providers.py backend/tests/test_adaptive_research.py backend/tests/test_hermes_gateway_and_qualification.py -q` — **99 passed**.
- `ruff check` on the changed Python files — **failed** with 68 findings, largely existing findings in the legacy runner and web module; new code also has formatting findings. No lint cleanup was included because it would expand this minimal integration change.
- Live provider checks described above passed. No canonical research run was dispatched; the current project baseline says not to resume research runs without owner authorization, and provider smoke checks plus offline compatibility tests were used instead.

## Requirements and remaining work

- Provider REST schemas and authentication: implemented against official API documentation.
- Search and fetch fallback: implemented within the existing provider contract; research prompts and scientific reasoning were not changed.
- Broad benchmark: pending a larger, human-reviewed corpus and a predeclared relevance/extraction rubric.
- Verify Keenable's remaining account allowance and auto-top-up in its billing console; the API response did not expose those fields.
- Confirm TinyFish account's actual free quota/wallet behavior in its console if usage beyond the verified free probes is planned.
- The canonical scientific pipeline was not dispatched; no end-to-end research propagation claim is made.
