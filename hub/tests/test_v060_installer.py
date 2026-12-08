"""0.6.0: configuración en base cifrada, asistente inicial, panel Sistema, HTTPS integrado e instalador."""
import base64
import json
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from app import settings_store, tls
from app.config import data_path, settings
from app.db import Base, SessionLocal, get_db
from app.models import AppSetting

ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture()
def restore_settings():
    original = settings.__dict__.copy()
    yield
    settings.__dict__.clear()
    settings.__dict__.update(original)


@pytest.fixture()
def admin_client():
    from app.main import app
    with TestClient(app) as client:
        r = client.post("/api/auth/login", json={"username": settings.bootstrap_admin_username, "password": settings.bootstrap_admin_password})
        assert r.status_code == 200, r.text
        client.headers["Authorization"] = f"Bearer {r.json()['access_token']}"
        yield client


# ------------------------------------------------------------------ configuración en base
def test_settings_are_validated_encrypted_and_reloaded(restore_settings):
    db = SessionLocal()
    try:
        changed = settings_store.save(db, {"smtp_host": "smtp.example.com", "smtp_password": "S3cret-SMTP!", "backup_hour": 4},
                                      actor_id=None)
        assert set(changed) >= {"smtp_host", "smtp_password", "backup_hour"}
        raw = db.get(AppSetting, "cfg:smtp_password").value
        assert raw.startswith("enc:") and "S3cret" not in raw
        assert settings.smtp_password == "S3cret-SMTP!"
        settings.smtp_password = ""
        settings.backup_hour = 2
        settings_store.load_overrides(db)
        assert settings.smtp_password == "S3cret-SMTP!" and settings.backup_hour == 4
        # blank secret keeps the stored one; invalid values are rejected
        settings_store.save(db, {"smtp_password": ""}, actor_id=None)
        assert settings.smtp_password == "S3cret-SMTP!"
        with pytest.raises(settings_store.SettingsError):
            settings_store.save(db, {"biostar_base_url": "http://plain.example"}, actor_id=None)
        with pytest.raises(settings_store.SettingsError):
            settings_store.save(db, {"secret_key": "x" * 40}, actor_id=None)
        assert settings_store.public_view("alerts")["smtp_password"] == {"configured": True}
    finally:
        for name in ("smtp_host", "smtp_password", "backup_hour"):
            row = db.get(AppSetting, "cfg:" + name)
            if row:
                db.delete(row)
        db.commit()
        db.close()



# ------------------------------------------------------------------ asistente inicial
@pytest.fixture()
def fresh_app(tmp_path):
    from app.main import app
    engine = create_engine(f"sqlite:///{tmp_path / 'fresh.db'}", connect_args={"check_same_thread": False})
    Base.metadata.create_all(engine)
    from app.migrations import run_migrations
    run_migrations(engine)  # as at startup: creates the principal company
    Fresh = sessionmaker(bind=engine)

    def override():
        db = Fresh()
        try:
            yield db
        finally:
            db.close()
    app.dependency_overrides[get_db] = override
    yield app
    app.dependency_overrides.clear()


def test_wizard_creates_admin_only_locally_and_once(fresh_app):
    client = TestClient(fresh_app, base_url="https://testserver")
    assert client.get("/", follow_redirects=False).headers["location"] == "/setup"
    status = client.get("/api/setup/status").json()
    assert status["admin_exists"] is False and status["completed"] is False and status["local_request"] is True
    body = {"username": "director", "full_name": "Directora General", "password": "Bosque-Claro-2026!"}
    remote = client.post("/api/setup/admin", json=body, headers={"CF-Connecting-IP": "200.1.1.1"})
    assert remote.status_code == 403
    weak = client.post("/api/setup/admin", json={**body, "password": "debil"})
    assert weak.status_code == 422
    created = client.post("/api/setup/admin", json=body)
    assert created.status_code == 201, created.text
    token = created.json()["access_token"]
    assert client.post("/api/setup/admin", json=body).status_code == 409
    assert client.get("/", follow_redirects=False).headers["location"] == "/setup"
    from app.config import settings as _settings
    # 0.9.1: the wizard can't finish without the backup password.
    assert client.post("/api/setup/complete", headers={"Authorization": f"Bearer {token}"}).status_code == 409
    _old = _settings.backup_password
    _settings.backup_password = "Respaldo-Seguro-2026"
    try:
        done = client.post("/api/setup/complete", headers={"Authorization": f"Bearer {token}"})
    finally:
        _settings.backup_password = _old
    assert done.status_code == 200
    assert client.get("/", follow_redirects=False).status_code == 200
    assert client.get("/setup", follow_redirects=False).status_code == 303


def test_existing_installations_skip_the_wizard(admin_client):
    assert admin_client.get("/", follow_redirects=False).status_code == 200


def test_branding_and_logo_validation(admin_client):
    r = admin_client.put("/api/admin/branding", json={"company_name": "Industrias del Norte", "tagline": "Asistencia", "primary_color": "#123ABC"})
    assert r.status_code == 200 and r.json()["primary_color"] == "#123abc"
    assert admin_client.put("/api/admin/branding", json={"primary_color": "red"}).status_code == 422
    bad = admin_client.post("/api/admin/branding/logo", files={"file": ("x.png", b"<svg onload=alert(1)>", "image/png")})
    assert bad.status_code == 415
    png = b"\x89PNG\r\n\x1a\n" + b"0" * 64
    ok = admin_client.post("/api/admin/branding/logo", files={"file": ("logo.png", png, "image/png")})
    assert ok.status_code == 200 and ok.json()["has_logo"] is True
    assert admin_client.get("/branding/logo").content == png
    assert TestClient(admin_client.app).get("/api/branding").json()["company_name"] == "Industrias del Norte"
    admin_client.delete("/api/admin/branding/logo")


# ------------------------------------------------------------------ panel Sistema
def test_system_settings_endpoints_mask_secrets_and_flag_restarts(admin_client, restore_settings):
    data = admin_client.get("/api/admin/system/settings").json()
    assert set(data) >= {"general", "alerts", "backups", "rules", "privacy", "network"}
    assert "biostar" not in data
    r = admin_client.put("/api/admin/system/settings/alerts", json={"smtp_password": "Otra-Clave-1!", "smtp_port": 465})
    assert r.status_code == 200 and r.json()["values"]["smtp_password"] == {"configured": True}
    assert "Otra-Clave" not in r.text
    assert admin_client.put("/api/admin/system/settings/alerts", json={"secret_key": "x"}).status_code == 422
    r = admin_client.put("/api/admin/system/settings/network", json={"https_port": 9443})
    assert r.status_code == 200 and r.json()["restart_required"] is True
    assert admin_client.put("/api/admin/system/settings/network", json={"https_port": settings.local_http_port}).status_code == 422
    admin_client.put("/api/admin/system/settings/network", json={"https_port": 8443})


def test_system_overview_logs_and_restart_guard(admin_client):
    overview = admin_client.get("/api/admin/system/overview").json()
    assert overview["version"] == __import__("app.licensing").licensing.APP_VERSION
    assert [s["key"] for s in overview["services"]] == ["api", "tunnel"]
    log = data_path("logs/caneit-app.jsonl")
    log.parent.mkdir(parents=True, exist_ok=True)
    with log.open("a", encoding="utf-8") as stream:
        stream.write(json.dumps({"ts": "2026-11-29T10:00:00Z", "level": "ERROR", "request_id": "abc12345", "message": "falla de prueba"}) + "\n")
    logs = admin_client.get("/api/admin/system/logs", params={"source": "app", "level": "ERROR"}).json()
    assert any(e["message"] == "falla de prueba" for e in logs["entries"])
    assert admin_client.get("/api/admin/system/logs", params={"source": "../../etc/passwd"}).status_code == 404
    # outside the Windows service there is nothing to restart or update
    assert admin_client.post("/api/admin/system/services/api/stop").status_code == 422
    assert admin_client.post("/api/admin/system/update", files={"file": ("CANE-IT-AttendanceHub-Setup-9.9.9.exe", b"MZ", "application/octet-stream")}).status_code == 409


def test_supervisors_cannot_reach_system_panel():
    from app.main import app
    client = TestClient(app)
    assert client.get("/api/admin/system/overview").status_code == 401
    assert client.put("/api/admin/system/tunnel", json={"token": "x" * 50}).status_code == 401


def test_tunnel_token_validation():
    from app.system_admin import validate_tunnel_token
    token = base64.b64encode(json.dumps({"a": "acct", "t": "1234-tunnel", "s": "c2VjcmV0"}).encode()).decode().rstrip("=")
    assert validate_tunnel_token(token)["tunnel_id"] == "1234-tunnel"
    with pytest.raises(ValueError):
        validate_tunnel_token("no-es-un-token-de-cloudflare-" * 3)


def test_tunnel_token_is_stored_encrypted(admin_client):
    token = base64.b64encode(json.dumps({"a": "acct", "t": "tid-1", "s": "c2VjcmV0c2VjcmV0"}).encode()).decode()
    r = admin_client.put("/api/admin/system/tunnel", json={"token": token})
    assert r.status_code == 200 and r.json()["saved"] is True
    db = SessionLocal()
    try:
        raw = db.get(AppSetting, "secret:cloudflare_tunnel_token").value
        assert raw.startswith("enc:") and token not in raw
    finally:
        db.close()
    status = admin_client.get("/api/admin/system/tunnel").json()
    assert status["token_configured"] is True and status["tunnel_id"] == "tid-1"
    assert admin_client.delete("/api/admin/system/tunnel").json()["removed"] is True


# ------------------------------------------------------------------ HTTPS integrado
def test_self_signed_certificate_and_custom_certificate_checks(tmp_path):
    cert, key = tls.ensure_self_signed(force=True)
    info = tls.describe(cert)
    # 0.9.1: issued by the server's local CA (phones still get the pin, browsers can trust the CA).
    assert info["local_ca"] and tls.active_is_self_signed() and "localhost" in info["names"] and "127.0.0.1" in info["names"]
    other_cert, other_key = cert.read_bytes(), key.read_bytes()
    tls.ensure_self_signed(force=True)
    with pytest.raises(tls.CertificateError):
        tls.install_custom(cert.read_bytes(), other_key)
    with pytest.raises(tls.CertificateError):
        tls.install_custom(b"no pem", other_key)
    assert tls.install_custom(other_cert, other_key)[0].endswith("custom.crt")


def test_cloudflared_requests_count_as_https_and_are_never_local():
    from app.main import _is_https
    from app.setup_wizard import is_local_request
    req = SimpleNamespace(url=SimpleNamespace(scheme="http"), client=SimpleNamespace(host="127.0.0.1"),
                          headers={"cf-visitor": '{"scheme":"https"}', "cf-connecting-ip": "1.2.3.4"})
    assert _is_https(req) is True
    assert is_local_request(req) is False
    spoof = SimpleNamespace(url=SimpleNamespace(scheme="http"), client=SimpleNamespace(host="10.0.0.5"),
                            headers={"cf-visitor": '{"scheme":"https"}'})
    assert _is_https(spoof) is False


# ------------------------------------------------------------------ instalador
def test_installer_has_no_scripts_or_consoles_for_the_user():
    leftovers = [p.name for p in ROOT.glob("*.bat")] + [p.name for p in (ROOT / "scripts").glob("*.ps1")]
    assert leftovers == []
    nsi = (ROOT / "windows" / "installer.nsi").read_text(encoding="utf-8")
    assert "powershell" not in nsi.lower() and ".bat" not in nsi.lower()
    for required in ("sc.exe create", "sc.exe failure", "start= auto", "advfirewall", "WriteUninstaller",
                     "QuietUninstallString", "update_guard.py", "rolled_back", "/inheritance:r"):
        assert required in nsi
    svc = (ROOT / "windows" / "svchost" / "caneit-svc.c").read_text(encoding="utf-8")
    assert "CREATE_NO_WINDOW" in svc and "JOB_OBJECT_LIMIT_BREAKAWAY_OK" in svc


def test_update_guard_report_and_backup(tmp_path):
    import subprocess
    import sys
    script = ROOT / "scripts" / "update_guard.py"
    run = subprocess.run([sys.executable, str(script), "report", "success", "ok"], capture_output=True, text=True)
    assert run.returncode == 0, run.stderr
    assert json.loads(data_path("updates/last.json").read_text(encoding="utf-8"))["status"] == "success"
