import json
from pathlib import Path

import pytest
from pydantic import ValidationError

import app.biostar_config as config_module
from app.biostar_config import (
    BioStarConnectionInput,
    runtime_configuration_payload,
    save_connection_settings,
    write_env_values,
)
from app.config import Settings, settings


def valid_payload(**overrides):
    data = {
        "base_url": "https://192.168.10.20:4433",
        "username": "svc_attendance",
        "password": "Service-Key #1 with \\\"quotes\\\"",
        "verify_tls": True,
        "timeout_seconds": 15,
        "user_group_id": "1",
        "user_sync_enabled": True,
        "user_sync_interval_minutes": 15,
        "sync_enabled": False,
        "virtual_device_id": None,
        "device_group_id": None,
        "tna_keys": {"entry": "1", "exit": "2", "break_start": "3", "break_end": "4"},
    }
    data.update(overrides)
    return data


def test_biostar_connection_requires_https_and_host():
    with pytest.raises(ValidationError):
        BioStarConnectionInput(**valid_payload(base_url="http://192.168.10.20:4433"))
    with pytest.raises(ValidationError):
        BioStarConnectionInput(**valid_payload(base_url="https:///4433"))


def test_biostar_connection_rejects_api_path_and_embedded_credentials():
    with pytest.raises(ValidationError):
        BioStarConnectionInput(**valid_payload(base_url="https://192.168.10.20:4433/api"))
    with pytest.raises(ValidationError):
        BioStarConnectionInput(**valid_payload(base_url="https://user:pass@192.168.10.20:4433"))


def test_event_transfer_requires_virtual_device_and_group():
    with pytest.raises(ValidationError):
        BioStarConnectionInput(**valid_payload(sync_enabled=True))
    with pytest.raises(ValidationError):
        BioStarConnectionInput(**valid_payload(sync_enabled=True, virtual_device_id=100001))


def test_tna_keys_accept_only_supported_punch_types():
    with pytest.raises(ValidationError):
        BioStarConnectionInput(**valid_payload(tna_keys={"door_access": "9"}))
    parsed = BioStarConnectionInput(**valid_payload(tna_keys={"entry": 4, "exit": "5"}))
    assert parsed.tna_keys == {"entry": "4", "exit": "5"}


def test_env_writer_preserves_unrelated_values_and_escapes_password(tmp_path):
    env_file = tmp_path / ".env"
    env_file.write_text(
        "# Existing application settings\nSECRET_KEY=abcdefghijklmnopqrstuvwxyz0123456789\nAPP_ENV=development\nBIOSTAR_USERNAME=old_user\n",
        encoding="utf-8",
    )
    password = 'P@ss # "quoted" \\ slash ${DO_NOT_EXPAND}'
    write_env_values({
        "BIOSTAR_BASE_URL": "https://192.168.10.20:4433",
        "BIOSTAR_USERNAME": "svc_attendance",
        "BIOSTAR_PASSWORD": "",
        "BIOSTAR_PASSWORD_B64": __import__("base64").b64encode(password.encode()).decode(),
        "BIOSTAR_VERIFY_TLS": True,
        "BIOSTAR_TNA_KEYS_JSON": json.dumps({"entry": "1", "exit": "2"}),
    }, env_file)

    loaded = Settings(_env_file=env_file)
    assert loaded.app_env == "development"
    assert loaded.biostar_username == "svc_attendance"
    assert loaded.biostar_password == password
    assert loaded.biostar_password_b64
    assert password not in env_file.read_text(encoding="utf-8")
    assert loaded.biostar_base_url == "https://192.168.10.20:4433"
    assert json.loads(loaded.biostar_tna_keys_json) == {"entry": "1", "exit": "2"}
    assert "# Existing application settings" in env_file.read_text(encoding="utf-8")
    assert not list(tmp_path.glob(".env-*.tmp"))


def test_runtime_candidate_does_not_mutate_current_settings():
    before = settings.biostar_base_url
    model = BioStarConnectionInput(**valid_payload())
    result = runtime_configuration_payload(model)
    candidate = result["candidate"]
    assert candidate.biostar_base_url == "https://192.168.10.20:4433"
    assert candidate.biostar_username == "svc_attendance"
    assert settings.biostar_base_url == before


def test_blank_password_preserves_existing_service_password(monkeypatch, tmp_path):
    original = settings.__dict__.copy()
    try:
        settings.biostar_password = "Existing-Service-Password"
        monkeypatch.setattr(config_module, "ENV_FILE_PATH", tmp_path / ".env")
        model = BioStarConnectionInput(**valid_payload(password=""))
        from app.db import SessionLocal
        from app import settings_store
        db = SessionLocal()
        try:
            save_connection_settings(model, db)
            assert settings_store.stored_values(db)["biostar_password"] == "Existing-Service-Password"
        finally:
            db.close()
        assert settings.biostar_password == "Existing-Service-Password"
    finally:
        settings.__dict__.clear()
        settings.__dict__.update(original)


def test_password_with_dotenv_interpolation_syntax_roundtrips_without_expansion(tmp_path):
    env_file = tmp_path / ".env"
    secret = "svc-${SYSTEM_VAR}-with-$-sign"
    write_env_values({
        "SECRET_KEY": "abcdefghijklmnopqrstuvwxyz0123456789",
        "BIOSTAR_PASSWORD": "",
        "BIOSTAR_PASSWORD_B64": __import__("base64").b64encode(secret.encode()).decode(),
    }, env_file)
    loaded = Settings(_env_file=env_file)
    assert loaded.biostar_password == secret


def test_admin_gui_configuration_endpoint_saves_without_exposing_password(monkeypatch, tmp_path):
    from fastapi.testclient import TestClient
    from app.main import app

    original = settings.__dict__.copy()
    monkeypatch.setattr(config_module, "ENV_FILE_PATH", tmp_path / ".env")
    try:
        with TestClient(app) as client:
            login = client.post("/api/auth/login", json={
                "username": settings.bootstrap_admin_username,
                "password": settings.bootstrap_admin_password,
            })
            assert login.status_code == 200, login.text
            headers = {"Authorization": f"Bearer {login.json()['access_token']}"}
            secret = "GUI-Service-${NEVER-EXPAND}-Password"
            payload = valid_payload(password=secret)
            response = client.put("/api/admin/integrations/biostar/config", headers=headers, json=payload)
            assert response.status_code == 200, response.text
            status = client.get("/api/admin/integrations/biostar/status", headers=headers)
            assert status.status_code == 200
            data = status.json()
            assert data["base_url"] == payload["base_url"]
            assert data["username"] == payload["username"]
            assert data["password_configured"] is True
            assert "password" not in data
            assert secret not in status.text
            assert not (tmp_path / ".env").exists()
            from app.db import SessionLocal
            from app.models import AppSetting
            db = SessionLocal()
            try:
                stored = db.get(AppSetting, "cfg:biostar_password").value
                assert stored.startswith("enc:") and secret not in stored
            finally:
                db.close()
    finally:
        settings.__dict__.clear()
        settings.__dict__.update(original)


def test_env_writer_removes_duplicate_updated_keys(tmp_path):
    env_file = tmp_path / ".env"
    env_file.write_text(
        "BIOSTAR_USERNAME=first\nKEEP_THIS=yes\nBIOSTAR_USERNAME=stale\n",
        encoding="utf-8",
    )
    write_env_values({"BIOSTAR_USERNAME": "svc_current"}, env_file)
    loaded = Settings(_env_file=env_file)
    assert loaded.biostar_username == "svc_current"
    assert env_file.read_text(encoding="utf-8").count("BIOSTAR_USERNAME=") == 1


def test_admin_can_test_unsaved_biostar_connection_without_persisting(monkeypatch, tmp_path):
    from fastapi.testclient import TestClient
    import app.main as main_module

    original = settings.__dict__.copy()
    monkeypatch.setattr(config_module, "ENV_FILE_PATH", tmp_path / ".env")
    captured = {}

    class FakeBioStarClient:
        def __init__(self, config=None):
            captured["config"] = config

        async def __aenter__(self):
            return self

        async def __aexit__(self, exc_type, exc, tb):
            return None

        async def test_connection(self, user_group_id=None):
            captured["group_id"] = user_group_id
            return {"connected": True, "directory_readable": True, "sample_count": 1, "message": "Prueba simulada correcta."}

    monkeypatch.setattr(main_module, "BioStarClient", FakeBioStarClient)
    try:
        with TestClient(main_module.app) as client:
            login = client.post("/api/auth/login", json={
                "username": settings.bootstrap_admin_username,
                "password": settings.bootstrap_admin_password,
            })
            assert login.status_code == 200
            headers = {"Authorization": f"Bearer {login.json()['access_token']}"}
            payload = valid_payload(password="Not-Persisted-Test-Password")
            response = client.post("/api/admin/integrations/biostar/test", headers=headers, json=payload)
            assert response.status_code == 200, response.text
            assert response.json()["connected"] is True
            assert captured["config"]["base_url"] == payload["base_url"]
            assert captured["config"]["password"] == payload["password"]
            assert captured["group_id"] == "1"
            assert not (tmp_path / ".env").exists()
    finally:
        settings.__dict__.clear()
        settings.__dict__.update(original)
