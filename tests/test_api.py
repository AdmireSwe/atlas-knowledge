from fastapi.testclient import TestClient

from atlas_knowledge.api import app


def test_health_reports_process_liveness() -> None:
    with TestClient(app) as client:
        response = client.get("/api/v1/health")

    assert response.status_code == 200
    assert response.headers["content-type"] == "application/json"
    assert response.json() == {"status": "ok"}


def test_health_contract_is_published_in_openapi() -> None:
    with TestClient(app) as client:
        response = client.get("/openapi.json")

    assert response.status_code == 200
    document = response.json()
    operation = document["paths"]["/api/v1/health"]["get"]
    content = operation["responses"]["200"]["content"]["application/json"]
    ref = content["schema"]["$ref"]
    assert ref.startswith("#/components/schemas/")
    schema = document["components"]["schemas"][ref.rsplit("/", 1)[1]]
    assert schema["required"] == ["status"]
    assert schema["properties"]["status"]["const"] == "ok"


def test_health_is_read_only() -> None:
    with TestClient(app) as client:
        response = client.post("/api/v1/health")

    assert response.status_code == 405
    assert "GET" in response.headers["allow"]


def test_unknown_route_returns_not_found() -> None:
    with TestClient(app) as client:
        assert client.get("/api/v1/missing").status_code == 404
