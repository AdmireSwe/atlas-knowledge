# Operate a self-hosted ATLAS Knowledge instance

## Install and verify

Use Linux with Docker Engine, Compose 2.23.1 or later and Python 3 for the bootstrap and smoke commands. Run from a checkout at the intended commit. The production stack builds the locked Python and React packages, serves the compiled client and API on one origin, and stores PostgreSQL 17/pgvector data in a named volume. The development database remains available through `deployment/compose.yaml`.

```bash
export COMPOSE_PROJECT_NAME=atlas-production
export ATLAS_STATE_DIR="/srv/atlas/production"
# Choose a new directory under a parent writable by the operator.
python3 deployment/init.py "$ATLAS_STATE_DIR"
dc=(docker compose -f deployment/production.yaml)
"${dc[@]}" config --quiet
"${dc[@]}" build db api web
"${dc[@]}" up -d --wait --wait-timeout 180
curl -fsS http://127.0.0.1:8090/api/v1/health
curl -fsS http://127.0.0.1:8090/api/v1/ready
```

Open `http://127.0.0.1:8090/` on the host. A TLS-terminating reverse proxy is required to serve remote clients safely. Set `ATLAS_WEB_PORT` to change the loopback port. The production stack publishes only the web listener. API and web processes run without Linux capabilities, with read-only roots and bounded temporary files. The application connects to an internal database network. The one-shot migration job holds the administrator secret, installs ordered checksum-verified migrations and grants the runtime role its DML permissions. The API can read the migration history. It can insert document/index rows and update the active publication pointer. Migrations run before a new API container serves requests.

The bootstrap creates a random administrator bearer in `$ATLAS_STATE_DIR/bootstrap.token` scoped to workspace `example` and collection `manuals`. Its initial provider grants are empty. Choose **Connect workspace** in the web console, enter the scoped bearer and select a workspace and collection. The instance can ingest and search lexically without a model. Protect this bearer and both the Docker daemon and host operator account. Issue named credentials before retiring the bootstrap credential. The configuration directory is mounted read-only and supports atomic policy replacement on the host.

Keep the state directory outside the repository and restrict traversal to the operator (mode 0700). Its mounted configuration subtree and individual database password files must be readable by the corresponding non-root container UIDs. The bootstrap sets those files read-only inside the private parent. Never mount the parent into the API. Files containing bearer tokens remain mode 0600 outside the mounted subtree. Compose derives service credentials from secret files at runtime. Environment inspection of running processes is privileged operator access.

For a corporate build proxy, set `ATLAS_BUILD_CA_FILE` to the absolute path of a trusted PEM bundle and append `-f deployment/build-ca.yaml` to the Compose arguments for builds. The package installs use a temporary BuildKit secret. Production bases use pinned digests. Both lockfiles must match for the build to succeed.

## Identities and model configuration

Grant each credential a role (`reader`, `writer`, `admin`) and an exact list of workspace/collection grants. An optional `sources` list restricts a grant to named documents. Readers can use authorized query surfaces and writers can publish documents and build indexes. Administrators can update labels and defaults in **Settings** and access operational metrics. Their data access is still scoped. Revocation and expiry apply to subsequent authorization checks. To issue, rotate or revoke using the version-matched host checkout:

```bash
cat > "$ATLAS_STATE_DIR/reader-grants.json" <<'JSON'
[{"workspace_id":"example","collection_id":"manuals","sources":["field-guide"]}]
JSON
uv run --locked python -m atlas_knowledge.credentials --policy "$ATLAS_STATE_DIR/config/access.json" \
    issue --principal analyst --role reader --grants "$ATLAS_STATE_DIR/reader-grants.json" \
    --token-file "$ATLAS_STATE_DIR/analyst.token"
# Use the digest printed by issue for rotate. Use the digest printed by rotate for revoke.
uv run --locked python -m atlas_knowledge.credentials --policy "$ATLAS_STATE_DIR/config/access.json" \
    rotate --digest "$OLD_DIGEST" --token-file "$ATLAS_STATE_DIR/analyst-next.token"
uv run --locked python -m atlas_knowledge.credentials --policy "$ATLAS_STATE_DIR/config/access.json" \
    revoke --digest "$NEW_DIGEST"
```

Keep `config/access.json` readable by the API UID after replacement. Add `--expires-at` with a timezone-aware timestamp when issuing time-limited access. An operator can add an explicit provider policy to each grant, for example `"providers":{"embedding":["embed"],"generation":["answer"],"reranking":["tinybert"]}`. Source text and request parameters cannot select endpoints or expand those lists. Every remote transfer rechecks the selected embedding or generation profile, including transfers following Ollama inventory checks. Removing or changing the alias stops an in-flight call at its next transfer boundary with HTTP 503. A new request resolves the current profile.

Embedding and generation have separate configuration files. Example for an operator-selected HTTPS embedding endpoint and loopback Ollama generation (replace endpoint, model, dimension and revision placeholders with actual values):

```json
{"profiles":{"embed":{"kind":"openai-compatible","base_url":"https://embedding.example/v1","api_key_env":"EMBED_KEY","model":"embedding-model","revision":"release-1","dimensions":768}}}
```

Write the above to `config/embeddings.json`. For `config/generation.json`:

```json
{"profiles":{"answer":{"kind":"ollama","base_url":"http://127.0.0.1:11434","model":"local-model","revision":"sha256:<64-hex-model-digest>","timeout_seconds":45}}}
```

Authorize the normalized base URLs and their credential bindings in `config/endpoints.json`:

```json
{"endpoints":[{"base_url":"https://embedding.example/v1","api_key_env":"EMBED_KEY"},{"base_url":"http://127.0.0.1:11434"}]}
```

For the provider secret, create `$ATLAS_STATE_DIR/embed-key` in the protected state directory, readable by the API container, and apply an operator-managed Compose override:

```yaml
services:
  api:
    environment:
      EMBED_KEY_FILE: /run/secrets/embed_key
    secrets: [embed_key]
secrets:
  embed_key:
    file: ${ATLAS_STATE_DIR}/embed-key
```

Append `-f /absolute/path/provider.yaml` to `dc` and recreate the API after changing mounts or the environment. Keep each provider key bound only to its intended endpoint. Model aliases and credentials live on the server. Configure upstream firewalls or an egress proxy for the approved destinations. Revalidate profile files after intentional changes with `"${dc[@]}" exec -T api python -m atlas_knowledge.operations`. Readiness checks policy, profiles and installed database schema. Liveness remains independent of those dependencies. For attributable estimates, save the dated M4 rate card at `config/rates.json`, export `ATLAS_RATE_CARD_FILE=/etc/atlas/rates.json` and recreate the API. Missing usage or price remains unavailable. Configure per-process limits with `ATLAS_REQUESTS_PER_MINUTE` and `ATLAS_MAX_IN_FLIGHT`. PostgreSQL suppresses statement and parameter diagnostics below PANIC, and the proxy discards raw URL logs. Keep each service log within operator access controls. A healthy API can still receive a provider timeout during inference. [Operational telemetry](operations/telemetry.md)

For optional local Ollama, include `-f deployment/ollama.yaml`. The service shares the API network namespace and listens on `127.0.0.1:11434`. Its model store has a separate persistent volume. Provision an approved model with `"${dc[@]}" exec ollama ollama pull MODEL`, record its full digest from the local Ollama tags API and configure it in the chosen embedding and/or generation profile. Check the model licence. No checkpoint is installed by the default stack. For in-process spaCy, MiniLM or TinyBERT, set `ATLAS_BUILD_LOCAL_MODELS=true` before building the API, allow enough memory (`ATLAS_API_MEMORY`), and mount the exact checksummed model artifacts read-only at the paths used by the profiles. For TinyBERT set `ATLAS_RERANKER_MODEL_FILE` to the mounted archive. [Provider configuration and pinned model examples](../README.md)

### Security checks for the installed images

Build the production images with the same Compose files and options used to start the service. Run the advisory check from the checkout. It scans the locked dependencies and the images listed by Compose. For an Ollama deployment, pull the pinned optional image first and include its overlay in the Compose command. Rebuild the API with the chosen local-model extras before scanning that variant. A proxy with a private CA can supply an absolute trust bundle in `ATLAS_SCAN_CA_BUNDLE`.

```bash
mapfile -t installed_images < <("${dc[@]}" config --images | sort -u)
./scripts/check-security.sh "${installed_images[@]}"
```

The check fails on fixable high and critical package advisories. A successful result can coexist with published advisories for which the distributor has no fixed package. The default CI job scans the three core service images. Scanning models and optional provider runtimes remains the operator's responsibility for the variants deployed.

## Backup, restore and restart

A logical database dump contains private documents, historical versions, lexical and vector indexes, evaluation results, workspace and collection labels, saved workspace defaults and migration history. Use encrypted, access-controlled storage with an independent copy. Save the same release revision and operator state separately, including current access policies, endpoint bindings, price tables, keys and model artifact identities. A database dump excludes credentials and model volumes. Apply current revocations when restoring an older policy backup. Keep the recovered stack isolated until those checks finish.

```bash
export COMPOSE_PROJECT_NAME=atlas-production
export ATLAS_STATE_DIR=/srv/atlas/production
deployment/backup.sh /secure/backup/atlas.dump
# Existing source keeps running. Pick a fresh project, state directory and host port.
export COMPOSE_PROJECT_NAME=atlas-recovery
export ATLAS_STATE_DIR=/srv/atlas/recovery
export ATLAS_WEB_PORT=8091
python3 deployment/init.py "$ATLAS_STATE_DIR"
# Install the reviewed current config and any provider secrets into the new private state.
# Preserve the new database passwords. Use a valid token associated with that policy.
deployment/restore.sh /secure/backup/atlas.dump
docker compose -f deployment/production.yaml up -d --wait --wait-timeout 180
```

The backup script takes a consistent PostgreSQL snapshot and publishes it without replacing an existing archive. Restore uses `pg_restore --single-transaction --exit-on-error`. It refuses running clients or a populated destination. The next migration job reapplies grants and binds the fresh project’s passwords. Only restore trusted archives. Test a known authorized historical publication and a search hit before changing a proxy destination or accepting traffic. A corrupt or failed restore leaves the target transaction uncommitted. Keep the source deployment available until independent verification succeeds.

For service restarts, `"${dc[@]}" down` followed by `"${dc[@]}" up -d --wait` reuses the named volume and runs the migration job. Adding `--volumes` removes data and is reserved for disposable projects. For upgrades, take a backup, test the target checkout on a restored copy and rebuild before bringing up the new stack. Keep the prior checkout and snapshot for rollback.

Rehearse the full procedure using `./scripts/check-deployment.sh`. It builds the production images, starts from two new volumes, records two revisions, verifies exact IDs, content digests and a lexical hit after restart, takes a dump, writes a later document, rejects an in-place restore, rolls back a damaged dump, restores under different database passwords, and verifies that the later document is absent while the original authorized evidence is retrievable. The script removes only its unique disposable projects and volumes.

## Private M4 evaluation runner

A trusted operator can enable `deployment/evaluation.yaml` for the duration of a run. It exposes PostgreSQL on a loopback-only random host port. Use the locked checkout on the same host, an independently issued writer bearer restricted to the exact evaluation split and model aliases, and the same model configurations and artifacts as the API. The evaluation DB login can read the frozen publications and insert immutable evaluation rows. PostgreSQL also requires UPDATE on a document column for the runner’s `FOR SHARE` snapshot lock. This login has UPDATE on `active_revision`. Its password is held by the trusted operator and migration job.

```bash
dc=(docker compose -f deployment/production.yaml -f deployment/evaluation.yaml)
"${dc[@]}" up -d --wait
address=$("${dc[@]}" port db 5432)
export ATLAS_DATABASE_URL="host=127.0.0.1 port=${address##*:} dbname=atlas user=atlas_evaluator"
export PGPASSWORD=$(cat "$ATLAS_STATE_DIR/db-evaluator")
export ATLAS_EVAL_TOKEN=$(cat "$ATLAS_STATE_DIR/eval.token")
export ATLAS_ENVIRONMENT=production
export ATLAS_ACCESS_FILE="$ATLAS_STATE_DIR/config/access.json"
export ATLAS_EMBEDDING_PROFILES_FILE="$ATLAS_STATE_DIR/config/embeddings.json"
export ATLAS_GENERATION_PROFILES_FILE="$ATLAS_STATE_DIR/config/generation.json"
export ATLAS_PROVIDER_ENDPOINTS_FILE="$ATLAS_STATE_DIR/config/endpoints.json"
# Set matching credential file bindings and model artifact paths for this trusted process.
uv run --locked --all-extras python -m atlas_knowledge.evaluation \
    --dataset "$DATASET" --workspace "$WORKSPACE" run --matrix "$MATRIX" \
    --split development --api "http://127.0.0.1:${ATLAS_WEB_PORT:-8090}"
unset PGPASSWORD ATLAS_EVAL_TOKEN ATLAS_DATABASE_URL
docker compose -f deployment/production.yaml up -d --wait
```

Report reads on the HTTP API require the current grants for the recorded source pool. The M4 study documentation describes dataset, matrix, provenance and review requirements. For local models, use matching artifact paths and hashes in both processes. [Evaluation instructions](evaluation/running.md)
