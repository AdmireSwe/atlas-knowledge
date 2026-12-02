#!/usr/bin/env bash
# Run from any directory. Check both the development install and the distributed wheel.
set -euo pipefail
cd "$(dirname "$0")/.."

uv sync --locked
uv run --locked ruff check .
uv run --locked ruff format --check .
uv run --locked mypy
uv run --locked python scripts/check-evaluation.py
study=benchmarks/results/field-manual-v1
(cd "$study" && sha256sum --strict --check public-index.sha256)
uv run --locked python scripts/verify-benchmark.py "$study/evidence.json.gz" \
    --dataset benchmarks/field-manual-v1 --repeat "$study/reproduction.json.gz" \
    --require-identical --summary "$study/summary.json" --review-file "$study/blind-review.json"
# The database gate runs these two suites against a migrated, disposable PostgreSQL instance.
uv run --locked python scripts/check-required-tests.py --ignore=tests/storage --ignore=tests/integration

scratch_dir=$(mktemp -d)
trap 'rm -rf -- "$scratch_dir"' EXIT
uv build --out-dir "$scratch_dir/dist"
uv export --locked --no-dev --no-emit-project --output-file "$scratch_dir/runtime.txt" > /dev/null
uv venv --python 3.12 "$scratch_dir/install"
wheel_python="$scratch_dir/install/bin/python"
uv pip sync --require-hashes --python "$wheel_python" "$scratch_dir/runtime.txt"
uv pip install --no-deps --python "$wheel_python" "$scratch_dir"/dist/*.whl
"$wheel_python" -I tests/wheel_smoke.py
