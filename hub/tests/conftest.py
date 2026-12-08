"""Isolate the test database so repeated runs never depend on old data."""
import os
import tempfile
from pathlib import Path

_tmp = Path(tempfile.mkdtemp(prefix="caneit-tests-"))
os.environ.setdefault("DATABASE_URL", f"sqlite:///{(_tmp / 'attendance.db').as_posix()}")
os.environ.setdefault("CANEIT_DATA_DIR", str(_tmp / "data"))
os.environ.setdefault("BOOTSTRAP_ADMIN_PASSWORD", "Prueba-Segura-2026!x")  # tests log in as the bootstrap admin
os.environ.setdefault("REQUIRE_ADMIN_2FA", "false")
os.environ.setdefault("CONFIRM_SENSITIVE_ACTIONS", "false")  # 0.9.1: tests of that check turn it on  # 0.7.0 tests that need it turn it on
os.environ.setdefault("MOBILE_REQUIRE_DEVICE_AUTH", "false")  # 0.9.2: the signed-punch tests turn it on

import pytest  # noqa: E402


@pytest.fixture(scope="session", autouse=True)
def _schema():
    from app import models  # noqa: F401  (register tables)
    from app.db import Base, engine
    from app.migrations import run_migrations
    Base.metadata.create_all(bind=engine)
    run_migrations(engine)  # as at startup: creates the default company, among others
    yield
