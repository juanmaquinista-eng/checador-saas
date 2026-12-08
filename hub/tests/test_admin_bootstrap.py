import base64
from pathlib import Path

import pytest
from pydantic import ValidationError

from app.config import Settings
from app.security import validate_admin_password


def test_admin_password_accepts_uppercase_letter_digit_and_special_character():
    assert validate_admin_password("CANEIT2026!") == []


def test_admin_password_requires_eight_characters():
    assert any("8 caracteres" in item for item in validate_admin_password("A1!bc"))


def test_admin_password_requires_uppercase():
    assert any("mayúscula" in item for item in validate_admin_password("caneit2026!"))


def test_admin_password_requires_digit():
    assert any("número" in item for item in validate_admin_password("CANEITpass!"))


def test_admin_password_requires_special_character():
    assert any("especial" in item for item in validate_admin_password("CANEIT2026"))


def test_admin_password_rejects_whitespace_as_special_character():
    assert any("especial" in item for item in validate_admin_password("CANEIT 2026"))


def test_admin_password_has_maximum_length():
    assert any("128" in item for item in validate_admin_password("A" + "b" * 127 + "1!"))


def test_settings_decodes_bootstrap_password_and_name_from_base64(monkeypatch):
    monkeypatch.delenv("BOOTSTRAP_ADMIN_PASSWORD", raising=False)
    encoded = base64.b64encode("CANEIT2026!".encode("utf-8")).decode("ascii")
    full_name = base64.b64encode("Toño Cano García".encode("utf-8")).decode("ascii")
    settings = Settings(
        _env_file=None,
        secret_key="test-secret-key-at-least-thirty-two-characters",
        bootstrap_admin_password_b64=encoded,
        bootstrap_admin_full_name="",
        bootstrap_admin_full_name_b64=full_name,
    )
    assert settings.bootstrap_admin_password == "CANEIT2026!"
    assert settings.bootstrap_admin_full_name == "Toño Cano García"


def test_settings_rejects_invalid_bootstrap_password_base64(monkeypatch):
    monkeypatch.delenv("BOOTSTRAP_ADMIN_PASSWORD", raising=False)
    monkeypatch.delenv("BOOTSTRAP_ADMIN_PASSWORD_B64", raising=False)
    with pytest.raises(ValidationError):
        Settings(
            _env_file=None,
            secret_key="test-secret-key-at-least-thirty-two-characters",
            bootstrap_admin_password_b64="not-valid-base64%%%",
        )




def test_app_bootstrap_uses_configured_admin_full_name_and_password_policy():
    root = Path(__file__).resolve().parents[1]
    main = (root / "app/main.py").read_text(encoding="utf-8")
    assert "validate_admin_password(settings.bootstrap_admin_password)" in main
    assert "settings.bootstrap_admin_full_name" in main



def test_app_bootstrap_checks_username_collision_before_insert():
    root = Path(__file__).resolve().parents[1]
    main = (root / "app/main.py").read_text(encoding="utf-8")
    assert "username_collision" in main
    assert "ya pertenece a otra cuenta" in main
