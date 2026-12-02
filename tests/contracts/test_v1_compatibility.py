"""Preserve the deployed v1 wire contract from main at 91ec14fa7242eb46049ccb5ea4a4e21bbab73bc7."""

import gzip
import json
from pathlib import Path
from typing import Any

import pytest

from atlas_knowledge.api import app

BASE = json.loads(gzip.decompress(Path(__file__).with_name("m6-v1-openapi.json.gz").read_bytes()))
CURRENT = app.openapi()
DOC_FIELDS = {"description", "summary", "title", "example", "examples", "tags", "operationId"}
NAMED_MAPS = {"properties", "responses", "content", "headers"}


def same_wire_format(old: Any, new: Any, field: str = "") -> None:
    """Compare existing fields and constraints, allowing additive properties and response types."""
    if isinstance(old, dict):
        assert isinstance(new, dict), field
        if field in NAMED_MAPS:
            assert old.keys() <= new.keys(), field
            for name, value in old.items():
                same_wire_format(value, new[name])
        else:
            assert old.keys() - DOC_FIELDS == new.keys() - DOC_FIELDS, field
            for key in old.keys() - DOC_FIELDS:
                same_wire_format(old[key], new[key], key)
    elif isinstance(old, list):
        assert isinstance(new, list), field
        if field in {"required", "enum"}:
            assert set(old) == set(new), field
        else:
            for a, b in zip(old, new, strict=True):
                same_wire_format(a, b)
    else:
        assert old == new, field


@pytest.mark.parametrize("name", sorted(BASE["components"]["schemas"]))
def test_existing_v1_payload(name: str) -> None:
    same_wire_format(BASE["components"]["schemas"][name], CURRENT["components"]["schemas"][name])


@pytest.mark.parametrize(
    ("path", "method"), [(p, m) for p, methods in BASE["paths"].items() for m in methods]
)
def test_existing_v1_operation(path: str, method: str) -> None:
    previous = BASE["paths"][path][method]
    active = CURRENT["paths"][path][method]
    # New optional query parameters preserve calls made by existing clients.
    old_params = {(p["in"], p["name"]): p for p in previous.get("parameters", [])}
    new_params = {(p["in"], p["name"]): p for p in active.get("parameters", [])}
    for key, old in old_params.items():
        same_wire_format(old, new_params[key])
    for key in new_params.keys() - old_params.keys():
        assert not new_params[key].get("required"), key
    same_wire_format(
        {k: v for k, v in previous.items() if k != "parameters"},
        {k: v for k, v in active.items() if k != "parameters"},
    )


def test_authentication_scheme() -> None:
    for name, scheme in BASE["components"]["securitySchemes"].items():
        same_wire_format(scheme, CURRENT["components"]["securitySchemes"][name])
