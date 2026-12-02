"""HTTP entry point for the ATLAS Knowledge service."""

from importlib.metadata import version
from typing import Literal

from fastapi import FastAPI
from pydantic import BaseModel

app = FastAPI(title="ATLAS Knowledge", version=version("atlas-knowledge"))


class HealthResponse(BaseModel):
    status: Literal["ok"]


@app.get("/api/v1/health")
async def health() -> HealthResponse:
    """Report API process liveness independently of storage and providers."""
    return HealthResponse(status="ok")
