# Operational telemetry

Every backend HTTP response includes fresh `X-Correlation-ID` and `X-Execution-ID` UUIDs, including denials. Use either response header to find that request in the API container’s stderr. The server assigns both IDs. A client can safely report one to an operator when a request fails. Neither ID grants access to source evidence. Each line from `atlas.operations` is one JSON event with an ISO 8601 UTC timestamp and a route template. Unmatched routes have a null template.

A `request` event gives the HTTP status, a stable diagnostic code when available, wall time in milliseconds and measured stage durations. `null` means a measurement is unavailable. A `stage` event records an individual attempt and its outcome. Timings use a monotonic clock. Ingestion spans parsing through publication. Retrieval includes profile resolution, query embedding when selected, and the database read. Reranking covers the bounded cross-encoder call and result validation. Generation covers the bounded prompt, provider call and answer validation. Query and index embedding events each cover one provider batch. Reusing an existing index skips inference. Durations overlap where a retrieval includes an embedding and must be interpreted accordingly.

For model stages, `model_sha256` identifies the pinned provider, model and revision without emitting private endpoint or model names. To match a stage to an operator-held identity, compute SHA-256 of `json.dumps({"provider": provider, "model": model, "revision": revision}, sort_keys=True, separators=(",", ":")).encode()` in Python. `provider_timeout`, `provider_unavailable`, `invalid_model_output`, `storage_unavailable`, `access_denied` and `error` distinguish failed attempts. An interrupted or timed-out model call can incur a charge whose amount remains unknown.

Readiness events distinguish admission, database, access, provider and pricing configuration errors, incompatible migration history and unavailable storage. The public readiness response contains only service status.

Set `ATLAS_RATE_CARD_FILE` to an operator-managed M4 rate card to price generation and embedding attempts. Record the date, currency, source and decimal-string prices per million tokens. Match the exact provider, model and revision. The following example illustrates the file format with synthetic prices.

```json
{
  "as_of": "2026-11-19",
  "currency": "USD",
  "unit": "million_tokens",
  "source": "Illustrative fixture contract",
  "rates": [{
    "model": {"provider": "fixture", "model": "reader", "revision": "1"},
    "input": "2", "cached_input": "1", "output": "4", "embedding": "0.5"
  }]
}
```

Each inference event reports provider-supplied counts, a decimal-string estimated cost when calculable, currency, the card date and SHA-256 of the exact file bytes. Keep the corresponding card with deployment records. Requests pin the card when first pricing an attempt. A missing token count or rate leaves the affected estimate null. Cached input is a subset of input. An unknown cache split can still be priced when both rates are known and equal. A malformed card fails configuration validation. If a running request encounters a malformed price card, the event marks pricing `invalid` and leaves the cost unavailable. Sum distinct generation and embedding attempts, group by currency, and report unknown attempts separately. The [evaluation methodology](../evaluation/methodology.md) defines these conventions.

`GET /api/v1/admin/metrics` requires an administrator bearer credential. It returns PID, uptime and CPU seconds, Linux peak resident bytes, concurrent requests, completed requests by HTTP status and stage attempts by stage/outcome. Counters start with the backend process. Active requests include the metrics request itself. Collect each worker separately if operating more than one process.

The API event schema omits request/response bodies, authorization headers, model messages, tokens used as credentials, user-supplied identifiers, raw request targets and provider diagnostics. Keep raw access, query and body logging disabled on upstream HTTP/TLS proxies and restrict access to container logs. Set retention and rotation at the log collector. Historical evaluation evidence and authorized source-level traces are available through the scoped v1 data APIs.
