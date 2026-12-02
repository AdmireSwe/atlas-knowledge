# Measured 0.1.0 release wheel

On 2 December 2026 the integrated candidate completed all 56 frozen performance checks. The measured wheel `atlas_knowledge-0.1.0-py3-none-any.whl` has SHA-256 `c9f6c95491dffa916b93943c05d152025d7a0e43c358ada689f1ad1dda3c45f3`. The packaging review independently matched this digest to the release wheel. The 1,074 measured requests include 384 first publications, 384 cold embedding builds and 306 queries. Every measured request succeeded. The independent single-request admission and timeout probes separately returned the expected HTTP 429 with a 60-second Retry-After and HTTP 504. [Measured revision](https://github.com/AdmireSwe/atlas-knowledge/commit/c821e090c0a4210aee90f6c3b11b2a85f0633d37) · [Hosted run](https://github.com/AdmireSwe/atlas-knowledge/actions/runs/46920242886) · [Protocol freeze](https://github.com/AdmireSwe/atlas-knowledge/commit/b50ddc3)

The public Ubuntu 24.04 runner exposed four logical CPUs on an AMD EPYC 7763 and 16,760,320,000 bytes of RAM. The deployment used Python 3.12.16, PostgreSQL 17.10 and pgvector 0.8.2. The corpus contained 384 original synthetic documents, 390,161 input bytes and 2,299 chunks.

| HTTP operation | Clients | Requests | p50 ms | p95 ms | p99 ms | Successful requests/s |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| Ingest | 2 | 384 | 139.44 | 161.78 | 189.84 | 11.94 |
| Embed document | 2 | 384 | 44.33 | 56.23 | 68.83 | 23.75 |
| Lexical search | 1 | 48 | 23.42 | 29.33 | 36.24 | 23.69 |
| Lexical search | 4 | 48 | 44.22 | 58.76 | 62.32 | 42.89 |
| Semantic search | 1 | 48 | 41.49 | 51.29 | 53.65 | 16.40 |
| Semantic search | 4 | 48 | 74.95 | 94.62 | 113.28 | 32.06 |
| Hybrid search | 1 | 48 | 50.47 | 57.89 | 59.89 | 14.42 |
| Hybrid search | 4 | 48 | 94.42 | 115.54 | 119.15 | 28.19 |
| Hybrid plus TinyBERT rerank | 1 | 12 | 367.44 | 371.31 | 372.38 | 2.59 |
| Lexical plus Qwen answer | 1 | 6 | 2812.33 | 2831.88 | 2832.18 | 0.35 |

The isolated chunker processed 423,908 chunks/s across five full passes. The deployed service generated and committed 142.17 embeddings/s including cold initialization. Rebuilding the populated lexical GIN index took 15.40 ms at p95 across three attempts. The full database occupied 14,844,431 bytes. The table holding exact pgvector embeddings occupied 3,194,880 bytes excluding indexes. Public relation indexes totalled 1,310,720 bytes, including 147,456 bytes of lexical GIN. [Measured summary](summary.json)

| Process tree | CPU seconds | Mean CPU cores | Peak sampled RSS bytes |
| --- | ---: | ---: | ---: |
| API, parser and reranker | 61.31 | 0.656 | 387,702,784 |
| PostgreSQL | 25.84 | 0.277 | 253,894,656 |
| Qwen/llama.cpp | 26.58 | 0.284 | 1,158,803,456 |

The single-host study uses small plain-text documents, repeated queries and a warmed model. Six answered requests and twelve reranks provide coarse tail estimates. Stage measurements give p95 of 314.98 ms inside the cross-encoder and 2,808.64 ms inside generation. Client throughput includes full batch elapsed time, connection setup and scheduling. Warm-ups and deliberate faults have their own records. [Workload and accounting definitions](../README.md)

The raw gzip archive has SHA-256 `53b23f4633b9b70578a06f4b1643a38f1da8acb88b24206faacdb97068d8bc41`; the summary has SHA-256 `260c6a4d437009f11f5249bbdc8de70d44cbfd114c9b5a0677ba15fe50c848ed`. The checked-in files retain the exact bytes from the hosted artifact. Later pull-request revisions publish their own measurements under each tested SHA. [Raw observations](raw.json.gz) · [Workflow artifact](https://github.com/AdmireSwe/atlas-knowledge/actions/runs/46920242886/artifacts/15626249552)

```bash
python benchmarks/performance/report.py benchmarks/performance/results/raw.json.gz \
  --check-summary benchmarks/performance/results/summary.json \
  --revision c821e090c0a4210aee90f6c3b11b2a85f0633d37
```
