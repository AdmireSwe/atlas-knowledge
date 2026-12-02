"""Supply explicit test-only identities and loopback model bindings to a private release stack."""

import hashlib
import json
import secrets
import sys
from pathlib import Path
from typing import Any


def configure(state: Path, dataset: Path, matrix_path: Path) -> None:
    config = state / "config"
    matrix = json.loads(matrix_path.read_bytes())
    chunk = matrix["chunkers"]["fixed"]
    canonical = json.dumps(
        [matrix["dataset_digest"], "development", chunk], sort_keys=True, separators=(",", ":")
    ).encode()
    collection = "eval-fixed-" + hashlib.sha256(canonical).hexdigest()[:20]
    documents = json.loads((dataset / "corpus.json").read_bytes())
    sources = sorted(k for k, v in documents.items() if v["split"] == "development")
    assert len(sources) == 12
    models = {
        "embedding": ["fixture-embedding"],
        "generation": ["fixture-generator", "fixture-failure", "fixture-slow"],
        "reranking": ["tinybert"],
    }
    broad = {"workspace_id": "museum", "collection_id": "guides", "providers": models}
    partial = {**broad, "sources": ["guide"], "providers": {}}
    assess = {
        "workspace_id": "eval-release",
        "collection_id": collection,
        "sources": sources,
        "providers": models,
    }
    credentials: list[dict[str, Any]] = []
    for name, role, grants in [
        ("writer", "writer", [broad]),
        ("reader", "reader", [partial]),
        ("analyst", "reader", [{**partial, "providers": {"generation": ["fixture-generator"]}}]),
        ("browser", "reader", [partial]),
        ("expired", "reader", [partial]),
        ("operator", "writer", [assess]),
        ("limited", "reader", [{**assess, "sources": sources[:1]}]),
    ]:
        token = secrets.token_urlsafe(32)
        token_file = state / f"{name}.token"
        token_file.write_text(token)
        token_file.chmod(0o600)
        credential = {
            "role": role,
            "principal": name,
            "grants": grants,
            "sha256": hashlib.sha256(token.encode()).hexdigest(),
        }
        if name == "expired":
            credential["expires_at"] = "2001-01-01T00:00:00Z"
        credentials.append(credential)
    access = json.loads((config / "access.json").read_bytes())
    access["credentials"][0]["grants"] = [
        broad,
        {"workspace_id": "other", "collection_id": "guides"},
    ]
    access["credentials"].extend(credentials)
    base = "http://127.0.0.1:8186/v1"
    common = {"kind": "openai-compatible", "base_url": base}
    configs = {
        "access": access,
        "endpoints": {"endpoints": [{"base_url": base}]},
        "embeddings": {
            "profiles": {
                "fixture-embedding": {
                    **common,
                    "model": "fixture-embedding",
                    "revision": "fixture-embedding",
                    "dimensions": 24,
                }
            }
        },
        "generation": {
            "profiles": {
                alias: {**common, "model": alias, "revision": alias}
                for alias in models["generation"]
            }
        },
    }
    for name, data in configs.items():
        path = config / (name + ".json")
        replacement = path.with_suffix(".new")
        replacement.write_text(json.dumps(data))
        replacement.chmod(0o444)
        replacement.replace(path)


if __name__ == "__main__":
    configure(*(Path(p) for p in sys.argv[1:4]))
