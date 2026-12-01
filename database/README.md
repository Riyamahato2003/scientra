# Database

PostgreSQL 16 + pgvector. Migrations 001–005 define the foundation, scientific knowledge graph, activation-budget events, equipment parameters and restore semantics. Fresh Compose databases apply them in filename order.

For an existing database, review its version markers and back it up before applying missing migrations. Never reinitialize a valuable volume. The local development user is not a production role. Tenant authorization, data isolation and a restricted application role remain production gates.

Verify the schema: `SELECT version FROM schema_versions ORDER BY version;` should include 1 through 5; `SELECT extversion FROM pg_extension WHERE extname='vector';` should return a version.
