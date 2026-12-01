# Data design and access policy

CP1 provides the vector extension and schema marker. Draft migration 002 adds the CP2–CP4 relational evidence graph and import ledger; it is implemented on the integrated review branch and has only been exercised against a disposable PostgreSQL 16/pgvector database. It is not production data or a production migration.

## Logical schema

| Entity | Fields / relationships |
|---|---|
| source_registry | id, name, access_method, rights_status, allowed_use, review_date, rate_limit |
| source_snapshot | source_id, canonical_url, retrieved_at, published_at (nullable), hash, object_key, version, extraction status |
| evidence | snapshot_id, locator, exact excerpt, observed_at, claim support state |
| institution / lab / researcher | stable UUID, canonical identifiers, aliases, country; dated affiliation and lab membership links |
| publication | DOI/OpenAlex ID, title, date, authorship and institution links |
| research_project / grant | funder, recipient, project, award status/date, amount/currency, equipment allocation if documented |
| equipment_installation | lab, equipment class, manufacturer/model, observed date, installation date nullable, evidence |
| procurement | authority, reference, item, route, publication date, deadline, amendments, status, eligibility, award details if verified |
| organization / membership / partner_grant | tenant, user, role, explicit permitted manufacturer/distributor scope |
| product / profile_version | tenant, product family, application taxonomy, source, documented specs, unknowns |
| research_run / job | tenant, profile version, as_of, state, budget, lease, retry, idempotency key |
| claim / verification | subject, predicate, object, evidence links, fact/inference, confidence category, conflict and verdict, version |
| product capability / method / parameter | model-scoped manufacturer observations, research methods and parameters with evidence and verification state |
| match / alignment / compatibility assessment | replayable assessment rows with evidence, unknowns, scope and non-publishable-by-default compatibility state |
| tool call / budget ledger | sanitized call and resource records; optional atomic PostgreSQL call reservations |
| opportunity / revision | tenant, product, account, qualification L1–L6, demand, fit, freshness, eligibility, gaps, next action, verification |
| feedback / outcome | tenant, opportunity, authorized actor, event, RFQ/order values if permitted, date, known-account marker |
| compliance_audit / discrepancy | tenant, original documents, requirement/response locators, quantities, units, result, clarification |
| audit_event | actor, organization, entity/version, action, timestamp, minimal non-sensitive metadata |

Use UUID PKs, foreign keys, explicit uniqueness on stable external IDs, indexed dates and tenant keys. Append versioned snapshots and preserve conflicting claims. Null means unknown, never zero. UTC times; preserve date precision. Publication date and retrieval date separate for leakage-free evaluation. Use migrations, constraints, parametrized SQL and scoped reads. Entity resolution imports use exact stable IDs and exact institution identifiers/names; ambiguous person identifiers are stored as conflicts and names never merge people. Embedding dimensions and model version selected with benchmark; no arbitrary vector columns until then.

The CP2–CP4 importer persists saved artifacts, CP2 institutional/funding/equipment/temporal observations, CP4 product/research observations, independent review decisions, and the HEX dimensional replay. It does not establish current employment from an undated page, individual equipment ownership/operation, remaining budget, installed product configuration, or purchase intent. `PersistentCallBudget` is available for a provider adapter that opts into the PostgreSQL ledger; the current replay itself makes no live provider calls.

## Source policy

OpenAlex is first candidate for API and licensing review. ROR/Crossref evaluated. Institutional pages, public funding announcements, I-STEM, ANRF, SERB-PRISM, GeM and CPPP are candidates, not approved bulk feeds. Verify actual access, coverage, source terms, reuse and redistribution; maintain registry and rate limits. No bypass of authentication/CAPTCHA, no restricted grant databases. Keep private manufacturer files isolated and authorized; no employer records by default. Store minimal excerpts and official URLs in accordance with rights. No source access has been tested in CP1.
