"""0.9.2 · only encrypted backups (external audit 2.3) and the daily backup really runs with a password.

0.9.1 regression found while reviewing the audit: once the backup password was set, the daily step skipped the
encrypted full backup. These tests run the daily step itself.
"""
from __future__ import annotations

import asyncio

from app import main
from app.backups import backup_dir
from app.config import settings

GOOD = "Respaldo-Seguro-2026!"


def _files():
    return {p.name for p in backup_dir().glob("caneit-*")}


def test_daily_step_creates_the_encrypted_backup_when_a_password_is_set(monkeypatch):
    monkeypatch.setattr(settings, "backup_enabled", True)
    monkeypatch.setattr(settings, "backup_password", GOOD)
    monkeypatch.setattr(settings, "backup_copy_dir", "")
    before = _files()
    asyncio.run(main.daily_backup_step())
    new = _files() - before
    assert any(n.endswith(".caneitbk") for n in new), new
    assert not any(n.endswith((".db", ".dump")) for n in new)  # no plain copy next to it


def test_daily_step_without_password_makes_no_plain_copy_and_reports(monkeypatch):
    monkeypatch.setattr(settings, "backup_enabled", True)
    monkeypatch.setattr(settings, "backup_password", "")
    before = _files()
    asyncio.run(main.daily_backup_step())
    assert _files() - before == set()
    assert "contraseña" in str(main.FULL_BACKUP_STATUS.get("last_error"))
