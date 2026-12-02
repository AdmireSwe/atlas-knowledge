from pathlib import Path

from fastapi.testclient import TestClient

from atlas_knowledge.api import app


def test_public_summary_is_the_exact_committed_release() -> None:
    canonical = (
        Path(__file__).resolve().parents[1] / "benchmarks/results/field-manual-v1/summary.json"
    )
    with TestClient(app) as client:
        response = client.get("/api/v1/benchmarks/field-manual-v1/summary")
    assert response.status_code == 200
    assert response.headers["content-type"] == "application/json"
    assert response.content == canonical.read_bytes()
