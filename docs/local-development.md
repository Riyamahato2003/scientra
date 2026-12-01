# Local development and research workflow

Use only public or expressly authorized documents. The application is local-only and is not a multi-tenant production service.

## Database

Start a dedicated PostgreSQL 16/pgvector container from the repository root:

```sh
docker run -d --name scientra-workflow-db \
  -p 127.0.0.1:55432:5432 \
  -e POSTGRES_USER=scientra -e POSTGRES_PASSWORD=scientra_dev_only \
  -e POSTGRES_DB=scientra \
  -v "$PWD/database/migrations:/docker-entrypoint-initdb.d:ro" \
  pgvector/pgvector:pg16
```

Initialization applies migrations 001–005 to a new database. Choose an unused port if necessary. Never run integration tests against a database containing valuable application records. Preserve existing volumes and apply missing migrations through a reviewed upgrade rather than reinitializing them.

## Backend and frontend

Use one newly generated local token (at least 24 characters) in both service environments. Keep its value outside Git.

Backend, from `backend/`:

```sh
uv sync --frozen --python 3.12
export DATABASE_URL='postgresql://scientra:scientra_dev_only@127.0.0.1:55432/scientra'
export SCIENTRA_SHOWCASE_TOKEN='<same fresh local token in both terminals>'
export SCIENTRA_WORKFLOW_DATA_DIR="$HOME/.local/share/scientra/workflow"
uv run --frozen uvicorn app.main:app --host 127.0.0.1 --port 8000
```

Frontend, from `frontend/`:

```sh
npm ci
export BACKEND_URL='http://127.0.0.1:8000'
export SCIENTRA_SHOWCASE_TOKEN='<same fresh local token in both terminals>'
npm run dev -- --hostname 127.0.0.1 --port 3137
```

Open http://127.0.0.1:3137/workflow. Check http://127.0.0.1:8000/health/ready for real migration and pgvector readiness.

## Authorized research

1. Upload the authorized public brochure and create an investigation with explicit limits.
2. The execution path remains blocked without a matching server-owned authorization file. The owner supplies the grant at the absolute path configured by SCIENTRA_INVESTIGATION_AUTHORIZATION; never put the grant or token in Git.
3. Review the cited interpretation and assignment, acknowledge any warnings, and start authorized research.
4. Inspect candidate statuses, supporting evidence, missing facts and commercial qualification, and export the report.

The authorization schema is implemented in the backend. It binds the exact investigation ID, authorization ID, future expiry, permitted provider, local Hermes installation and permitted document/source scope. The app uses the authorized GPT-6 Luna App Server route only. Source restrictions, paid-provider exclusions and durable usage accounting remain enforced. A failed or interrupted stage does not justify resetting the usage ledger.

The historical foundation activation runner predates this workflow; it is disabled unless an explicit SCIENTRA_LEGACY_ACTIVATION_ENV is supplied for a separately authorized historical experiment. Do not use it as an application inference fallback.

## Historical fixtures and verification

SCIENTRA_HISTORICAL_FIXTURE_ROOT may point to a read-only retained corpus checkout. SCIENTRA_CP2_R4_FIXTURE_ROOT can override the CP2 fixture directory, and SCIENTRA_WORKFLOW_RUNS_ROOT can point to retained historical run artifacts. These are private local inputs, not bundled public data. Do not invent substitutes. Tests report missing historical inputs as skips.

Set DATABASE_URL and SCIENTRA_TEST_DATABASE_URL to a newly created, disposable database with all migrations before the full backend integration suite. The CI workflow runs fresh-checkout verification; a passing CI does not establish scientific lead quality.
