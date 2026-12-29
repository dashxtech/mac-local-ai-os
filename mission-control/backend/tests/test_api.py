from fastapi.testclient import TestClient
from app.main import app


def test_health():
    with TestClient(app) as client:
        response = client.get("/api/v1/health")
        assert response.status_code == 200
        assert response.json()["status"] == "online"


def test_system():
    with TestClient(app) as client:
        response = client.get("/api/v1/system")
        assert response.status_code == 200
        data = response.json()
        assert data["architecture"] == "arm64"
        assert data["memory_total_bytes"] > 0
        assert data["logical_cpus"] > 0


def test_collectors():
    with TestClient(app) as client:
        response = client.get("/api/v1/collectors")
        assert response.status_code == 200
        collectors = response.json()["collectors"]
        assert len(collectors) == 4
        assert all(c["installed"] for c in collectors)
        assert all(c["manifest_present"] for c in collectors)


def test_telemetry():
    with TestClient(app) as client:
        response = client.get("/api/v1/telemetry/latest")
        assert response.status_code == 200
        data = response.json()["system"]
        assert 0 <= data["cpu"]["utilization_percent"] <= 100
        assert data["memory"]["total_bytes"] > 0
        assert data["storage"]["total_bytes"] > 0


def test_websocket():
    with TestClient(app) as client:
        with client.websocket_connect("/ws/telemetry") as ws:
            first = ws.receive_json()
            second = ws.receive_json()
            assert first["type"] == "telemetry"
            assert second["sequence"] >= first["sequence"]
            assert "system" in second
