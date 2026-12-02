"""Public read-only release data, independently of any authenticated workspace."""

import gzip
from functools import cache
from importlib.resources import files

from fastapi import APIRouter, Response

router = APIRouter(prefix="/api/v1/benchmarks", tags=["published benchmarks"])


@cache
def _release() -> bytes:
    # Package the frozen public release even when a deployment copies only the installed wheel.
    asset = files("atlas_knowledge.evaluation").joinpath("field_manual_summary.json.gz")
    return gzip.decompress(asset.read_bytes())


@router.get("/field-manual-v1/summary", response_class=Response)
def field_manual_summary() -> Response:
    """Return the reviewed Field Manual comparison shipped with this release."""
    return Response(_release(), media_type="application/json")
