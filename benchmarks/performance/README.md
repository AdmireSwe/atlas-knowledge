# Workshop Register performance protocol

This release benchmark measures a warm, single-worker, CPU-only service on the public GitHub-hosted Ubuntu 24.04 x86-64 runner class with an isolated PostgreSQL 17/pgvector 0.8.2 container on loopback. The run records actual CPU model, logical cores, RAM, kernel, runner image, package versions, lock and model digests, database versions, settings and revision. It uses the candidate wheel, the genuine pretrained spaCy English static vectors, native ONNX TinyBERT and the pinned single-thread Qwen2.5 0.5B/llama.cpp deployment. The small deterministic HTTP failure provider runs only in the separate fault probe. [Frozen machine, controls and thresholds](workload.json)

The authored Workshop Register contains 384 unique UTF-8 documents, over ten times the 36-document Field Manual. There are 2,299 paragraphs and fixed-window chunks. The corpus generator enumerates station, task and panel combinations without randomness. SHA-256 covers ordered source keys and binary content digests. Eight overlapping search prompts exercise both common and selective terms. One short FAQ isolates the cost of generating a grounded answer to a repeated prompt. This is a cache-warm performance workload with synthetic prose. Quality is measured in the independent [Field Manual study](../results/field-manual-v1/report.md). [Corpus and prompts](corpus.py)

Start from a fresh database. Publish all 384 documents at concurrency two using the HTTP ingestion endpoint. Build the genuine 300-dimensional embeddings over the same publications at concurrency two. Include the first model load. Separately time five full passes of the installed chunker over the pre-split corpus to isolate CPU chunking. Rebuild the populated PostgreSQL lexical GIN index three times using REINDEX and run ANALYZE. The vector search is exact. Record the embedding table and its B-tree indexes separately from lexical GIN bytes and total database storage. No ANN build is claimed.

Run lexical, semantic and hybrid searches at one and four closed-loop clients with zero think time. Each configuration receives one excluded warm-up then three batches of sixteen requests. Use three batches of four hybrid reranks and three batches of two lexical answers, each at concurrency one after one warm-up. Keep HTTP client timeouts, codes, model rejections and all scheduled attempts. Never retry measured requests. Record end-to-end wall distributions for each cell, stage durations when exposed, completed successes per batch wall time and success/error/timeout/429 denominators. Quantiles use sorted samples and linear interpolation at (n−1)p. Tail estimates from six answers and twelve reranks are descriptive. A repeated prompt can benefit from the model server's prefix cache.

Record machine and process-tree CPU seconds and sampled peak resident bytes for the API (including parser and reranker children), generator and database during the workload. RSS sums can count shared pages more than once and short-lived children can fall between samples. Record sampling interval and raw samples. Collect relation totals and each index size from PostgreSQL. Recompute the checked summary from archived raw evidence. A separate bounded failure provider must trigger a typed inference timeout. An API process with one request per minute must admit one request, reject the next with HTTP 429 and a positive Retry-After. These probes are excluded from normal throughput/error figures.

The minimum ingest and cold embedding rates budget about three minutes apiece for this corpus. The isolated chunking floor allows 0.23 s per full corpus pass. Search budgets allow interactive responses on a shared runner, with additional headroom for exact vector scoring and fusion. The concurrent rate floor requires multiple completed requests per second. The foreground reranker and CPU generator have larger interaction budgets of nine and thirty seconds at p95. Infrastructure faults, normal timeouts and rate limits fail the gate. At most one of the six measured generations may return typed invalid model output (20% ceiling); every successful measured answer must carry a claim with a resolvable quote. Memory ceilings leave room for the rest of the runner and use conservative summed RSS. Storage limits allow PostgreSQL catalog overhead and index maintenance without permitting unbounded growth. These are release acceptance budgets for this machine class and corpus; other deployments need their own capacity tests.

## Reproduction

Use a clean checkout, Linux x86-64 with AVX2, Docker Compose, Python 3.12 and uv 0.13.9. The provisioning script fetches checksum-pinned public artifacts. Choose private scratch and an empty evidence directory outside the checkout. The load script owns a disposable PostgreSQL container, installs the candidate wheel and starts a loopback API with an explicit role, source and model policy. The production migrator provisions its restricted API database role. The HTTP client bypasses the web reverse proxy for these API measurements.

```bash
scratch=$(mktemp -d)
./scripts/setup-benchmark-models.sh "$scratch/models"
source "$scratch/models/models.env"
trap 'kill "$ATLAS_BENCHMARK_SERVER_PID" 2>/dev/null || true' EXIT
./benchmarks/performance/run.sh "$scratch/evidence"
python benchmarks/performance/report.py "$scratch/evidence/raw.json.gz" \
  --check-summary "$scratch/evidence/summary.json" --revision "$(git rev-parse HEAD)"
```

The raw archive holds every measured request, execution IDs, validated outcomes, sampled process counters, relation sizes, software identities and the two deliberate fault responses. Service stage durations come from the API's monotonic telemetry matched to client calls by execution ID. End-to-end durations come from the HTTP client. Throughput divides successful operations by total batch wall time, including failed attempts. Rebuilding the summary also verifies the pre-measurement manifest digest. [Release performance workflow](../../.github/workflows/performance.yml)

[Measured release-wheel results and hardware](results/README.md)
