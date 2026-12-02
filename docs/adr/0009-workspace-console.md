# ADR 0009 · Workspace management and discovery

**Status** Accepted for M5.

**Context.** The web client needs to discover granted workspaces, select models, inspect immutable sources and save workspace defaults. Operators already provision bearer credentials, collection and source grants, and model endpoints. The self-hosted deployment supplies the production role and model policy. [M6 deployment](https://github.com/AdmireSwe/atlas-knowledge/pull/6)

**Decision.** Reuse the shared reader, writer and administrator role contract and the existing server-side grant resolver. Legacy development credentials retain writer permissions. Only the operator can grant new scopes. Within a granted scope, an administrator can save names and revision-checked defaults. Requests for model selection use registered aliases. The application stores no provider credentials or connection strings in workspace settings. Visibility filtering precedes catalog pagination, including the complete source pool for every evaluation. A keyed scope revision lets the client invalidate previously fetched private data after a policy change without publishing a source list.

**Integration.** The console and inference routes share credential and expiry checks. The same middleware applies request limits and records telemetry for both. Index builds require a write role and the relevant model grant. The settings route filters model aliases and saved defaults against the selected collection and its source grants. A change in model permissions changes the scope revision. The browser then discards previously displayed private data.

The M6 installer recognizes migration 5 and grants `atlas_api` permission to insert workspace labels, collection labels and defaults. It limits updates to `name` on label tables and `revision, settings` on defaults. The deployment check verifies these permissions on installation and restore. The web image serves the console assets, and the proxy sends `Cache-Control: no-store` on API responses. [M6 integration commit](https://github.com/AdmireSwe/atlas-knowledge/commit/2e964cdb8bb1e7639b0986a116b2b161604e96bb) · [Acceptance criteria](../../specs/acceptance-criteria.md)
