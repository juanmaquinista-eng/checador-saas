"""1.0.0 · security review (2026-12-09): each protection of the checklist, tried against the running app."""
import re
from datetime import timedelta
from uuid import uuid4

import jwt
import pytest
from fastapi.routing import APIRoute
from fastapi.testclient import TestClient

from app import observability, security
from app.config import settings
from app.db import SessionLocal
from app.main import app
from app.models import AppUser, AuditLog, PasswordResetToken, Role
from app.netpolicy import DEFAULT_BODY_LIMIT
from app.account import utcnow
from tests.test_v100_tenancy import _login

# Answer without a session on purpose: sign-in, recovery, first setup (only from the server itself), company sign-up
# (single-use link), phone activation (single-use code), public pages and the status the app reads before activating.
PUBLIC = {
    "/", "/setup", "/registro", "/activar", "/caneit-ca.crt", "/branding/logo", "/legal/{doc}", "/app/android",
    "/api/health", "/api/branding", "/api/legal/{doc}", "/api/auth/login", "/api/auth/login/mfa",
    "/api/auth/reset/totp", "/api/auth/reset/email", "/api/auth/reset/email/confirm", "/api/auth/reset/request",
    "/api/auth/reset/options", "/api/setup/status", "/api/setup/admin", "/api/setup/check-credentials",
    "/api/setup/restore", "/api/setup/restore/status", "/api/signup/preview", "/api/signup",
    "/api/mobile/v1/auth/login", "/api/mobile/v1/auth/refresh", "/api/mobile/v1/hello", "/api/mobile/v1/enroll/preview",
    "/api/mobile/v1/enroll/activate", "/api/mobile/v1/download-links",
}


def _routes(routes=None):
    for route in app.routes if routes is None else routes:
        if isinstance(route, APIRoute):
            yield route
        elif hasattr(route, "original_router"):  # routers included with app.include_router
            yield from _routes(route.original_router.routes)


def _calls():
    for route in _routes():
        for method in sorted(route.methods - {"HEAD"}):
            yield method, route.path, re.sub(r"\{[^}]+\}", "1", route.path)


@pytest.fixture()
def client():
    with TestClient(app) as c:
        yield c


def test_every_private_route_rejects_a_visitor_without_session(client):
    calls = list(_calls())
    assert len(calls) > 150  # the walk reached the included routers too
    open_ = [(m, p, r.status_code) for m, p, url in calls if p not in PUBLIC
             for r in [client.request(m, url, json=None if m == "GET" else {})] if r.status_code not in (401, 403)]
    assert open_ == []


def test_admin_routes_reject_an_employee_and_a_forged_token(client):
    with SessionLocal() as db:
        employee = AppUser(username=f"emp_{uuid4().hex[:6]}", full_name="Empleado", role=Role.EMPLOYEE, active=True,
                           password_hash=security.hash_password("Empleado-Seguro-2026!"))
        db.add(employee)
        db.commit()
        token = security.create_access_token(employee)
        admin = db.query(AppUser).filter(AppUser.username == settings.bootstrap_admin_username).first()
        claims = {"sub": str(admin.id), "role": "admin", "tv": admin.token_version or 0, "scope": "full", "typ": "panel",
                  "tid": 1, "exp": utcnow() + timedelta(minutes=5)}
    as_employee = {"Authorization": f"Bearer {token}"}
    own_data = {"/api/admin/geofences", "/api/admin/punches"}  # an employee gets only their own sites and punches
    admin_calls = [(m, url) for m, p, url in _calls() if p.startswith("/api/admin/") and p not in own_data]
    leaked = [(m, url, r.status_code) for m, url in admin_calls
              for r in [client.request(m, url, headers=as_employee, json=None if m == "GET" else {})]
              if r.status_code not in (401, 403)]
    assert leaked == []
    assert client.get("/api/admin/punches", headers=as_employee).json() == []
    forged = {"other key": jwt.encode(claims, "x" * 48, algorithm="HS256"),
              "alg none": jwt.encode(claims, None, algorithm="none")}
    for name, value in forged.items():
        assert client.get("/api/admin/users", headers={"Authorization": f"Bearer {value}"}).status_code == 401, name


def test_security_headers_and_no_cross_origin_access(client):
    page = client.get("/")
    headers = page.headers
    assert headers["x-frame-options"] == "DENY" and headers["x-content-type-options"] == "nosniff"
    assert headers["referrer-policy"] == "strict-origin-when-cross-origin" and headers["cache-control"] == "no-store"
    csp = headers["content-security-policy"]
    assert "script-src 'self';" in csp and "unsafe-inline" not in csp.split("script-src")[1].split(";")[0]
    assert "frame-ancestors 'none'" in csp and "object-src 'none'" in csp
    # CORS: no origin but the panel's own may read the API (no Access-Control-Allow-Origin, preflight refused)
    evil = {"Origin": "https://atacante.example"}
    assert "access-control-allow-origin" not in client.get("/api/health", headers=evil).headers
    preflight = client.options("/api/auth/login", headers={**evil, "Access-Control-Request-Method": "POST"})
    assert preflight.status_code >= 400 and "access-control-allow-origin" not in preflight.headers


def test_bodies_bigger_than_the_limit_are_refused_before_reading_them(client):
    big = b"x" * (DEFAULT_BODY_LIMIT + 1)
    declared = client.post("/api/auth/login", content=big, headers={"Content-Type": "application/json"})
    assert declared.status_code == 413
    chunked = client.post("/api/signup", content=iter([b"y" * 1024 ** 2] * 11),
                          headers={"Content-Type": "multipart/form-data; boundary=zz"})
    assert chunked.status_code == 413
    assert client.post("/api/auth/login", json={"username": "nadie", "password": "x"}).status_code == 401


def test_sql_injection_attempts_are_plain_text(client):
    for attempt in ("admin' OR '1'='1", "admin'--", "x\"; DROP TABLE app_users; --"):
        r = client.post("/api/auth/login", json={"username": attempt, "password": "' OR '1'='1"})
        assert r.status_code == 401
    admin = _login(client, settings.bootstrap_admin_username, settings.bootstrap_admin_password)
    r = client.get("/api/admin/biostar/employees", params={"q": "' OR 1=1 --"}, headers=admin)
    assert r.status_code == 200
    with SessionLocal() as db:
        assert db.query(AppUser).count() > 0  # the table is still there
    # no SQL is built by pasting text (migrations paste only table and column names written in the code)
    from pathlib import Path
    code = "\n".join(p.read_text(encoding="utf-8") for p in Path("app").glob("*.py") if p.name != "migrations.py")
    assert not re.search(r"text\(\s*f[\"']|execute\(\s*f[\"']|execute\([^)]*%\s*\(", code)


def test_passwords_are_stored_as_argon2_and_unknown_users_cost_the_same(monkeypatch, client):
    with SessionLocal() as db:
        admin = db.query(AppUser).filter(AppUser.username == settings.bootstrap_admin_username).first()
        assert admin.password_hash.startswith("$argon2id$")
        assert settings.bootstrap_admin_password not in admin.password_hash
    checked = []
    real = security.verify_password
    monkeypatch.setattr("app.account.verify_password", lambda p, h: checked.append(h) or real(p, h))
    assert client.post("/api/auth/login", json={"username": f"no-{uuid4().hex[:6]}", "password": "x"}).status_code == 401
    assert checked == [None]  # an unknown user still goes through a full Argon2 check (no timing difference)


def test_expired_reset_link_is_refused(client):
    from app.account import _token_hash
    token = uuid4().hex + uuid4().hex
    with SessionLocal() as db:
        admin = db.query(AppUser).filter(AppUser.username == settings.bootstrap_admin_username).first()
        db.add(PasswordResetToken(app_user_id=admin.id, token_hash=_token_hash(token), expires_at=utcnow() - timedelta(minutes=1)))
        db.commit()
    r = client.post("/api/auth/reset/email/confirm", json={"token": token, "new_password": "Otra-Clave-Segura-2026!"})
    assert r.status_code == 410


def test_legal_pages_escape_html(monkeypatch, client):
    from app import legal
    monkeypatch.setattr(legal, "document", lambda doc, db=None: {"title": "<b>t</b>", "version": "1",
                                                                  "text": "<script>alert(1)</script>"})
    page = client.get("/legal/terminos").text
    assert "<script>alert(1)</script>" not in page and "&lt;script&gt;" in page


def test_a_burst_of_failed_sign_ins_raises_an_alert():
    with SessionLocal() as db:
        assert observability.suspicious_access_check(db)["status"] == "ok"
        db.add_all([AuditLog(action="auth.login_failed", entity="user", tenant_id=1)
                    for _ in range(observability.SUSPICIOUS_FAILURES_HOUR)])
        db.commit()
        check = observability.suspicious_access_check(db)
        assert check["status"] == "fail" and "Bitácora de seguridad" in check["detail"]
        db.query(AuditLog).filter(AuditLog.action == "auth.login_failed").update({"created_at": utcnow() - timedelta(hours=2)})
        db.commit()
        assert observability.suspicious_access_check(db)["status"] == "ok"
