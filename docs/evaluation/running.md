# Running and reading an evaluation

Run the commands below from the repository root using Bash. The public study uses the Field Manual corpus. The operator CLI also accepts private datasets and stores their evidence in the operator’s PostgreSQL database. [Evaluation methodology](methodology.md)

## Reproduce the public study

Use Linux x86-64 with AVX2, Python 3.12, uv and Docker with the Compose plugin. Model provisioning needs network access and disk space for the pinned model files. Use the same repository revision as the run you want to reproduce. The hosted workflow runs the primary and repeat trials on separate Ubuntu runners. [Public benchmark workflow](../../.github/workflows/public-benchmark.yml)

```bash
study_dir=$(mktemp -d)
./scripts/setup-benchmark-models.sh "$study_dir/models"
source "$study_dir/models/models.env"
trap 'kill "$ATLAS_BENCHMARK_SERVER_PID" 2>/dev/null || true' EXIT

./scripts/run-public-benchmark.sh "$study_dir/primary"
python scripts/verify-benchmark.py "$study_dir/primary/evidence.json.gz" \
    --dataset benchmarks/field-manual-v1
```

The first command provisions spaCy static vectors, a MiniLM sentence encoder, the TinyBERT reranker and a local Qwen generator. The benchmark script creates its own access policy and fresh PostgreSQL volume, indexes the frozen held-out sources, and invokes the production answers endpoint for each query and variant. It saves results in the empty output directory, then removes the volume.

The cold trial produces `public-index.dump`, a PostgreSQL snapshot of the public documents and index. Repeat from this snapshot to preserve immutable publication and chunk identities used to break score ties. The repeat executes retrieval, reranking and generation again. Its indexing measurements include reuse. Use only a snapshot from this public study.

```bash
./scripts/run-public-benchmark.sh "$study_dir/repeat" "$study_dir/primary/public-index.dump"
python scripts/verify-benchmark.py "$study_dir/repeat/evidence.json.gz" \
    --dataset benchmarks/field-manual-v1
```

Each output directory contains `evidence.json.gz` with run configuration, versions, publications, raw observations and a report. The standalone verifier recomputes metrics from these observations. The `blind.json` packet contains claims, quotes and passages for independent support judgments. The public workflow names the two artifacts `field-manual-primary` and `field-manual-repeat`.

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
