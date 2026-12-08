from fastapi.testclient import TestClient

from app.config import settings
from app.main import app


def test_production_rejects_plain_http_except_health_check(monkeypatch):
    monkeypatch.setattr(settings, "app_env", "production")
    with TestClient(app, base_url="http://testserver") as client:
        blocked = client.get("/", follow_redirects=False)
        assert blocked.status_code == 426
        assert "HTTPS es obligatorio" in blocked.json()["detail"]
        health = client.get("/api/health")
        assert health.status_code == 200


def test_production_adds_hsts_only_to_https_requests(monkeypatch):
    monkeypatch.setattr(settings, "app_env", "production")
    with TestClient(app, base_url="https://testserver") as client:
        response = client.get("/api/health")
        assert response.status_code == 200
        assert response.headers["strict-transport-security"] == "max-age=31536000"
    with TestClient(app, base_url="http://testserver") as client:
        response = client.get("/api/health")
        assert response.status_code == 200
        assert "strict-transport-security" not in response.headers
