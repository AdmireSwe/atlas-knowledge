# Running and reading an evaluation

Run the commands below from the repository root using Bash. The public study uses the Field Manual corpus. The operator CLI also accepts private datasets and stores their evidence in the operator’s PostgreSQL database. [Evaluation methodology](methodology.md)

## Verify the published results offline

Run the standard-library verifier with Python 3.12. It audits both archived trials against the frozen corpus, judgments and matrix, recomputes the metrics, and checks the published summary and standalone review ballots. The original pair matched exactly on ordered rankings, scores, answers and citations. The archived-results check requires that exact agreement. [Primary evidence](../../benchmarks/results/field-manual-v1/evidence.json.gz) · [Independent reproduction evidence](../../benchmarks/results/field-manual-v1/reproduction.json.gz) · [Blind review](../../benchmarks/results/field-manual-v1/blind-review.json)

```bash
dataset=benchmarks/field-manual-v1
release=benchmarks/results/field-manual-v1
(cd "$release" && sha256sum --strict --check public-index.sha256)
python scripts/verify-benchmark.py "$release/evidence.json.gz" \
    --dataset "$dataset" --repeat "$release/reproduction.json.gz" \
    --require-identical --summary "$release/summary.json" \
    --review-file "$release/blind-review.json"
```

The released PostgreSQL index snapshot has SHA-256 `c22f86a5de6f5b892486887f758dbf7afd49e0e33e24871922d3957c4fce2e27`. It preserves the public document, version and representation IDs used to resolve score ties. [Index snapshot](../../benchmarks/results/field-manual-v1/public-index.dump) · [Checksum](../../benchmarks/results/field-manual-v1/public-index.sha256)

## Run a fresh held-out pair with the models

Use a clean checkout, Linux x86-64 with AVX2, Python 3.12, uv and Docker with the Compose plugin. Provisioning needs network access and disk space for the pinned spaCy, MiniLM, TinyBERT and Qwen models. On a pull request, the first job starts with an empty database, ingests all source texts, computes all three embedding indexes and uploads its new snapshot as part of `field-manual-primary`. A second Ubuntu runner downloads that artifact, verifies its checksum and restores it into a fresh volume, preserving the IDs that break score ties. Both jobs submit all 72 query/variant requests to the production API. `field-manual-repeat` contains the second trial’s evidence. [Workflow definition](../../.github/workflows/public-benchmark.yml)

Fresh public trials run the pinned b6800 llama.cpp binary with its Haswell AVX2 CPU kernel, one inference and prompt-processing thread, one slot and seed 42. The provisioning script checks which kernel the server actually mapped. Its SHA-256, filename and inference settings appear in `environment.model_provisioning`. This fixes the kernel choice across x86-64 runner generations. The archived M4 runs retain their recorded settings.

The TinyBERT worker in each public trial uses ONNX Runtime's x64 quantization precision mode inside the same emulated Haswell-v1 CPU. Provisioning needs `dpkg-deb` and extracts the static x86-64 QEMU binary from the checksum-pinned Debian Bookworm `qemu-user-static` package (QEMU 7.2.22, GPL-2.0). Both the package and executable digests appear in the model manifest. Each worker verifies the executable before use and retains its CPU, memory and elapsed-time budgets. The emulator adds latency to the public reranker measurements. Ordinary API deployments use native execution. [Debian QEMU package](https://packages.debian.org/bookworm/qemu-user-static)


```bash
study_dir=$(mktemp -d)
./scripts/setup-benchmark-models.sh "$study_dir/models"
source "$study_dir/models/models.env"
trap 'kill "$ATLAS_BENCHMARK_SERVER_PID" 2>/dev/null || true' EXIT
./scripts/run-public-benchmark.sh "$study_dir/cold"
./scripts/run-public-benchmark.sh "$study_dir/restored" "$study_dir/cold/public-index.dump"
python scripts/verify-benchmark.py "$study_dir/cold/evidence.json.gz" \
    --dataset benchmarks/field-manual-v1 --repeat "$study_dir/restored/evidence.json.gz" \
    --require-equivalent
```

The workflow checks each archived index operation against the held-out source list and matrix. It expects 48 new publications and 72 embedding builds in the cold trial, with every chunk sent to its embedding provider. The restored trial must reuse all 120 operations and infer zero document vectors. Both trials must record the tested commit and their respective index conditions. Each trial also saves a blinded support-review packet for its generated claims.

For live comparisons, `--require-equivalent` checks candidate ordering, identities, ranks, status, generated claims and citations exactly. It allows numeric differences only in candidate scores and reranker retrieval scores using Python’s `math.isclose` with relative tolerance `1e-6` and absolute tolerance `1e-7`. The verifier reports cells with score drift. Indexing and latency measurements are reported for each execution. A fresh cold publication assigns new IDs and can change the order of tied candidates. Compare that trial with the restored copy from the same pair.

## Replay the original publication identities

The published cold and restored trials ran on separate Ubuntu runners at revision `9d9f35b`. The reviewed archives retain those observations and add independent assessments computed at `c57ab16`. Two later workflow runs qualified metering and replay against the released index. Both jobs in each of those two runs restored the existing snapshot, so their indexing timings measure reuse. [Original cold and restored trials](https://github.com/AdmireSwe/atlas-knowledge/actions/runs/46876245128) · [First restored-only qualification](https://github.com/AdmireSwe/atlas-knowledge/actions/runs/46877357760) · [Second restored-only qualification](https://github.com/AdmireSwe/atlas-knowledge/actions/runs/46879450032)

To reproduce the published measurement, run the original revision against its released index. Run this example in a fresh shell with the model-server port available.

```bash
release=$(realpath benchmarks/results/field-manual-v1)
study_dir=$(mktemp -d)
git worktree add --detach "$study_dir/measured" 9d9f35b35b3f9a64037002a2302f69386281f459
"$study_dir/measured/scripts/setup-benchmark-models.sh" "$study_dir/models"
source "$study_dir/models/models.env"
trap 'kill "$ATLAS_BENCHMARK_SERVER_PID" 2>/dev/null || true' EXIT
"$study_dir/measured/scripts/run-public-benchmark.sh" "$study_dir/restored" "$release/public-index.dump"
python scripts/verify-benchmark.py "$release/evidence.json.gz" \
    --dataset benchmarks/field-manual-v1 --repeat "$study_dir/restored/evidence.json.gz" \
    --require-equivalent
```

The frozen dataset digest is `b3f309c09efc2ce6f301af3a67c026a9078422c489c1b728d997134b15ad6a85`. The held-out split has 24 documents and 12 queries. Six variants yield 72 scheduled query observations per trial. Each trial runs at concurrency one with zero warm-up queries. The matrix fixes K at 3 and specifies the two embedding profiles, chunkers and candidate limits. [Dataset provenance and review](../../benchmarks/field-manual-v1/README.md) · [Frozen matrix](../../benchmarks/field-manual-v1/matrix.json) · [Study protocol](../../benchmarks/field-manual-v1/protocol.json)

## Run in a private workspace

Prepare a schema-2 dataset and a matrix whose `dataset_digest` matches it. Start a migrated PostgreSQL instance. The trusted CLI and loopback API processes both need `ATLAS_DATABASE_URL`, `ATLAS_ACCESS_FILE` and the model configuration for the selected aliases. The API listens at `http://127.0.0.1:8173` by default in these examples. Supply the bearer to the CLI through `ATLAS_EVAL_TOKEN`. Use model endpoints approved for the source content. [Database and credential setup](../../README.md#ingest-and-inspect-a-document) · [Embedding profiles](../../README.md#search-the-indexed-collection) · [Generation and reranking profiles](../../README.md#generate-a-cited-answer)

Assign a dedicated workspace whose ID begins with `eval-`. The evaluation credential needs a source-restricted grant for each derived collection containing exactly the selected split’s document IDs. The following example prints the grant objects to add to that credential in the access file. To use your own corpus or profiles, set the dataset and matrix paths accordingly.

```bash
dataset=benchmarks/field-manual-v1
matrix="$dataset/matrix.json"
workspace=eval-private-development
split=development

uv run --locked --extra local-embeddings --extra reranking python - "$dataset" "$matrix" "$workspace" "$split" <<'PY'
import json
import sys
from pathlib import Path
from atlas_knowledge.evaluation.contracts import Matrix
from atlas_knowledge.evaluation.dataset import load_corpus
from atlas_knowledge.evaluation.runner import collection_plan

dataset, matrix, workspace, split = sys.argv[1:]
corpus = load_corpus(Path(dataset))
config = Matrix.model_validate_json(Path(matrix).read_text())
sources = sorted(key for key, doc in corpus.documents.items() if doc.split == split)
grants = [
    {"workspace_id": workspace, "collection_id": collection, "sources": sources}
    for collection in collection_plan(corpus, config, split).values()
]
print(json.dumps(grants, indent=2))
PY
```

The example matrix uses aliases `spacy`, `minilm`, `tinybert` and `qwen`. To use these exact local profiles, run the model provisioning step above and load its environment in both processes before starting the API. Start it with the same extras as the CLI using `uv run --locked --extra local-embeddings --extra reranking uvicorn atlas_knowledge.api:app --host 127.0.0.1 --port 8173`. Run the operator CLI from the same checkout. Keep private datasets, reports, packets and ballots in storage accessible to the authorized reviewers.

```bash
umask 077
private_dir=$(mktemp -d)
evaluate=(uv run --locked --extra local-embeddings --extra reranking python -m atlas_knowledge.evaluation
    --dataset "$dataset" --workspace "$workspace")
run_id=$("${evaluate[@]}" run --matrix "$matrix" --split "$split")
"${evaluate[@]}" report "$run_id"
"${evaluate[@]}" report "$run_id" --format json > "$private_dir/report.json"
"${evaluate[@]}" tasks "$run_id" "$private_dir/tasks.json"
```

Here `private_dir` is a new access-controlled directory. The `tasks` command creates a new file with mode 0600. The CLI’s Markdown view summarizes the run. Its JSON report includes per-query scores, outcome counts, timing distributions and separate indexing costs. An authorized client can also read the full immutable record at `GET /api/v1/workspaces/{workspace_id}/evaluations/{run_id}` using its bearer. Retrieval requires current access to every recorded source and collection. Raw records and review packets include source text.

Give the same packet independently to two authorized reviewers. Each ballot is a JSON object with `rubric_version` from the packet, a unique `reviewer_id`, `reviewer_kind` (`human` or `ai`), a description of the `method`, and `labels` keyed by task ID. AI reviewers also record their `model`. For each task record one `claim` label, one entry per citation in the `citations` array in packet order, and a brief `rationale`. The accepted labels are `supported`, `unsupported` and `contradicted`. A third independent reviewer may adjudicate disagreements with a ballot in the same format.

```bash
reviewed_id=$("${evaluate[@]}" review "$run_id" \
    --ballot "$private_dir/reviewer-a.json" --ballot "$private_dir/reviewer-b.json" \
    --adjudication "$private_dir/adjudication.json")
"${evaluate[@]}" report "$reviewed_id"
```

Omit `--adjudication` when appropriate. Review creates a new result ID linked to the original. Unresolved judgments remain unknown. For pricing, place `--rate-card PATH` before the subcommand. Prices must match the measured model identity, currency, billing units and dated card. An unpriced local model has unknown monetary cost. [Dated rate card example](../../benchmarks/rate-cards/openai-2025-04-14.json)
