"""0.6.1: administrador de servicios en el panel web y app de escritorio."""
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app import service_control, winsvc
from app.config import settings

ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture()
def fake_windows(monkeypatch):
    fake = {"CANEITAttendanceHub": ["running", "auto"], "Cloudflared": ["missing", None], "BioStar X": ["running", "auto"]}
    calls = []
    labels = {"running": "En ejecución", "stopped": "Detenido", "missing": "No instalado"}

    def query(name):
        state, start = fake[name]
        return {"name": name, "state": state, "label": labels[state], "pid": None, "start_type": start}

    def control(name, action, timeout=45):
        calls.append((name, action))
        fake[name][0] = "stopped" if action == "stop" else "running"
        return query(name)

    def start_type(name, mode):
        calls.append((name, "start-type", mode))
        fake[name][1] = mode

    monkeypatch.setattr(winsvc, "IS_WINDOWS", True)
    monkeypatch.setattr(winsvc, "query", query)
    monkeypatch.setattr(winsvc, "control", control)
    monkeypatch.setattr(winsvc, "set_start_type", start_type)
    monkeypatch.setattr(service_control, "related_services", lambda: [
        {"key": "ext:BioStar X", "name": "BioStar X", "title": "BioStar X", "description": "", "related": True}])
    return fake, calls


@pytest.fixture()
def admin_client():
    from app.main import app
    with TestClient(app) as client:
        r = client.post("/api/auth/login", json={"username": settings.bootstrap_admin_username, "password": settings.bootstrap_admin_password})
        client.headers["Authorization"] = f"Bearer {r.json()['access_token']}"
        yield client


def test_catalog_lists_own_and_related_services(fake_windows):
    rows = service_control.list_services()
    assert [r["key"] for r in rows] == ["api", "tunnel", "ext:BioStar X"]
    assert rows[0]["start_label"] == "Automático" and rows[2]["related"] is True


def test_unknown_services_cannot_be_controlled(fake_windows):
    with pytest.raises(service_control.ServiceError):
        service_control.control("ext:Spooler", "stop")
    with pytest.raises(service_control.ServiceError):
        service_control.uninstall("ext:BioStar X")
    with pytest.raises(service_control.ServiceError):
        service_control.set_start_type("api", "boot")


def test_web_panel_controls_tunnel_and_related_but_never_stops_itself(admin_client, fake_windows):
    fake, calls = fake_windows
    assert admin_client.post("/api/admin/system/services/api/stop").status_code == 422
    assert admin_client.post("/api/admin/system/services/api/uninstall").status_code == 422
    assert admin_client.put("/api/admin/system/services/api/start-type", json={"mode": "disabled"}).status_code == 422
    r = admin_client.post("/api/admin/system/services/ext%3ABioStar%20X/restart")
    assert r.status_code == 200 and ("BioStar X", "restart") in calls
    r = admin_client.put("/api/admin/system/services/ext%3ABioStar%20X/start-type", json={"mode": "manual"})
    assert r.status_code == 200 and fake["BioStar X"][1] == "manual"
    assert admin_client.post("/api/admin/system/services/ext%3ASpooler/stop").status_code == 409
    # tunnel install needs a saved token first
    assert admin_client.post("/api/admin/system/services/tunnel/install").status_code == 409
    overview = admin_client.get("/api/admin/system/overview").json()
    assert {s["key"] for s in overview["services"]} == {"api", "tunnel", "ext:BioStar X"}


def test_desktop_manager_requires_its_one_time_key_and_can_stop_the_main_service(fake_windows):
    from app import manager
    client = TestClient(manager.app)
    assert client.get("/api/overview").status_code == 401
    assert client.get("/", follow_redirects=False).status_code == 401
    first = client.get(f"/?k={manager.KEY}", follow_redirects=False)
    assert first.status_code == 303
    overview = client.get("/api/overview").json()
    assert [s["key"] for s in overview["services"]][:2] == ["api", "tunnel"]
    r = client.post("/api/services/api/stop")
    assert r.status_code == 200 and r.json()["state"] == "stopped"
    assert client.post("/api/services/api/start").json()["state"] == "running"
    assert client.post("/api/services/api/start-type", json={"mode": "manual"}).status_code == 200
    bad = client.post("/api/services/tunnel/install", json={"token": "abc"})
    assert bad.status_code == 422
    assert client.get("/api/logs/service").status_code == 200
    assert client.get("/api/logs/../../secret").status_code == 404
    assert client.get("/static/../manager.py").status_code == 404


def test_installer_ships_the_service_manager():
    nsi = (ROOT / "windows" / "installer.nsi").read_text(encoding="utf-8")
    assert "Administrador de servicios CANE-IT.lnk" in nsi and "caneit_manager.pyw" in nsi
    launcher = (ROOT / "caneit_manager.pyw").read_text(encoding="utf-8")
    # 0.6.6: elevation happens before importing the app (config files are admin-only)
    assert launcher.index('"runas"') < launcher.index("from app.manager import main")
    assert "LOCALAPPDATA" in (ROOT / "app" / "manager.py").read_text(encoding="utf-8")
