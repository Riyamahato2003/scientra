# Scientra

**Scientific revenue intelligence for the instrumentation industry.**

An India-first, evidence-backed research prototype that connects manufacturer product understanding, scientific discovery, independent verification and commercial qualification.

## Current status

The local application is integrated: public PDF intake, cited research assignments, owner-authorized adaptive investigation, candidate review, PostgreSQL persistence, evidence inspection and report export. Scientific lead-generation effectiveness and production security are not yet established. Results can be provisional, unresolved or rejected; publication relevance is not purchasing intent.

See [development status](docs/checkpoints/README.md), [local setup](docs/local-development.md), [architecture](docs/architecture.md), [product requirements](docs/product-requirements.md), and [data model and source policy](docs/data-design.md).

## Local development

Use Python 3.12, Node.js 22, uv, and Docker with Compose v2.

For a basic service smoke test:

```sh
docker compose up --build --wait
```

Open http://localhost:3000 and check http://localhost:8000/health/ready. Fresh databases initialize migrations 001–005; do not reset existing database volumes just to apply new migrations.

The full owner-gated research workspace requires the host-side setup described in [local development](docs/local-development.md). It uses the authorized local Codex App Server Luna route and permitted public sources. It is **not** a production or multi-tenant service.

## Verify

```sh
cd backend
uv sync --frozen --python 3.12
uv run --frozen ruff check .
uv run --frozen ruff format --check .
uv run --frozen pytest -q -rs
cd ../frontend
npm ci
npm run lint
npm run build -- --webpack
npm run typecheck
```

Use a disposable database for integration tests, setting both DATABASE_URL and SCIENTRA_TEST_DATABASE_URL. Retained historical scientific corpora are not included in this public source repository. Their tests explicitly report skips when the required historical data is unavailable. See [evaluation guidance](evaluations/README.md). No scientific acceptance follows from synthetic or historical replay tests.

Do not expose local prototype endpoints or process private customer documents. Production tenant isolation, source reuse permissions, human scientific acceptance and commercial pilots remain release gates.
