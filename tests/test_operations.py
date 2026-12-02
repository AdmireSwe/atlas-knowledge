import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from atlas_knowledge.api import app
from atlas_knowledge.operations import Admission, AdmissionSettings, install_operations


def test_capacity_is_bounded_across_peers_and_recovers() -> None:
    gate = Admission(AdmissionSettings(1, 1))
    start = 38.002977142  # Monotonic time observed at the failing window boundary.
    assert gate.enter("a", start)
    assert not gate.enter("b", start)
    gate.leave()
    assert not gate.enter("a", start)
    for peer in ("b", "c", "d"):
        assert gate.enter(peer, start)
        gate.leave()
    assert not gate.enter("e", start)
    assert not gate.enter("a", start + 59.999)
    assert gate.enter("a", start + 60)
    gate.leave()


def test_api_budget_uses_transport_peer_and_preserves_liveness(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("ATLAS_REQUESTS_PER_MINUTE", "1")
    limited = FastAPI()
    install_operations(limited)

    @limited.get("/api/v1/health")
    def health() -> dict[str, str]:
        return {"status": "ok"}

    with TestClient(limited) as client:
        assert client.get("/absent").status_code == 404
        denied = client.get("/absent", headers={"X-Forwarded-For": "192.0.2.5"})
        assert denied.status_code == 429
        assert int(denied.headers["Retry-After"]) > 0
        assert denied.headers["Cache-Control"] == "no-store"
        assert denied.headers["X-Atlas-Pre-Inference-Rejection"] == "1"
        assert client.get("/api/v1/health").status_code == 200


def test_readiness_redacts_configuration_and_keeps_health_available(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("ATLAS_DATABASE_URL", "private-configuration-sentinel")
    with TestClient(app) as client:
        response = client.get("/api/v1/ready")
        assert response.status_code == 503
        assert response.json() == {"status": "unavailable"}
        assert response.headers["Cache-Control"] == "no-store"
        assert client.get("/api/v1/health").status_code == 200


@pytest.mark.parametrize(
    ("name", "value"),
    [
        ("ATLAS_MAX_IN_FLIGHT", "0"),
        ("ATLAS_MAX_IN_FLIGHT", "257"),
        ("ATLAS_REQUESTS_PER_MINUTE", "-1"),
        ("ATLAS_ENVIRONMENT", "prodction"),
    ],
)
def test_invalid_deployment_limits_fail_closed(
    name: str, value: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv(name, value)
    with pytest.raises(ValueError):
        AdmissionSettings.from_env()
