"""1.0.0 · the platform creates a company and sends a single-use sign-up link; the client completes its data."""
from uuid import uuid4

import pytest

from app import company_signup
from app.config import TENANT_OVERRIDES, settings
from app.db import SessionLocal
from app.models import AppUser, CompanyInvite, PrivacyAcceptance, Role
from app.tenancy import set_tenant
from tests.test_v100_tenancy import _login
from tests.test_v090_mobile_app import client, outbox  # noqa: F401  (fixtures)

PASS = "Registro-Empresa-2026!q"
PNG = b"\x89PNG\r\n\x1a\n" + b"0" * 64


@pytest.fixture()
def mails(monkeypatch):
    monkeypatch.setattr(settings, "panel_public_url", "https://panel.ejemplo.mx")
    sent = []
    monkeypatch.setattr(company_signup, "SEND", lambda to, subject, body: sent.append({"to": to, "body": body}))
    return sent


def _platform(client):
    return _login(client, settings.bootstrap_admin_username, settings.bootstrap_admin_password)


def _invite(client, mails):
    email = f"dueña-{uuid4().hex[:6]}@cliente.mx"
    r = client.post("/api/admin/platform/companies/invite", headers=_platform(client),
                    json={"name": "Cliente Uno", "slug": f"cliente-{uuid4().hex[:6]}", "admin_email": email})
    assert r.status_code == 201, r.text
    return r.json(), email


def _token(link):
    return link.split("#t=")[1]


FORM = {"full_name": "Dueña Cliente", "password": PASS, "terminos": "true", "privacidad": "true",
        "company_legal_name": "Cliente Uno SA de CV", "company_address": "Av. Reforma 100, CDMX, 06600",
        "company_privacy_contact": "privacidad@cliente.mx", "primary_color": "#aa3300",
        "contact_name": "Dueña Cliente", "contact_email": "duena@cliente.mx", "contact_phone": "55 1234 5678",
        "rfc": "cun010101ab1", "tax_name": "Cliente  Uno", "tax_regime": "601", "tax_zip": "06600", "cfdi_use": "G03"}


def test_invited_company_signs_up_once_with_its_data(client, mails):
    created, email = _invite(client, mails)
    assert created["link"].startswith("https://panel.ejemplo.mx/registro#t=")
    assert mails[-1]["to"] == email and created["link"] in mails[-1]["body"] and created["email_status"] == "sent"
    token = _token(created["link"])
    with SessionLocal() as db:  # only the hash is stored
        assert db.query(CompanyInvite).filter(CompanyInvite.token_hash == token).first() is None
    preview = client.post("/api/signup/preview", json={"token": token}).json()
    assert preview["company"] == "Cliente Uno" and preview["email"] == email

    no_boxes = client.post("/api/signup", data={**FORM, "token": token, "privacidad": "false"})
    assert no_boxes.status_code == 422
    r = client.post("/api/signup", data={**FORM, "token": token}, files={"logo": ("logo.png", PNG, "image/png")})
    assert r.status_code == 200, r.text
    again = client.post("/api/signup", data={**FORM, "token": token})
    assert again.status_code == 410  # single use

    tid = created["id"]
    with SessionLocal() as db:
        set_tenant(db, tid)
        admin = db.query(AppUser).filter(AppUser.email == email).one()
        assert admin.role == Role.ADMIN and not admin.must_change_password
        assert {a.document for a in db.query(PrivacyAcceptance).filter(PrivacyAcceptance.app_user_id == admin.id)} == {"terminos", "privacidad"}
        profile = company_signup.get_profile(db, tid)
    assert profile["rfc"] == "CUN010101AB1" and profile["tax_name"] == "CLIENTE UNO" and profile["billing_email"] == email
    assert TENANT_OVERRIDES[tid]["company_privacy_contact"] == "privacidad@cliente.mx"

    h = _login(client, email, PASS)
    brand = client.get("/api/branding", headers=h).json()
    assert brand["primary_color"] == "#aa3300" and brand["has_logo"] and client.get(brand["logo_url"]).content == PNG
    assert client.get("/api/branding").json()["logo_url"] == "/branding/logo"  # before signing in: the platform's
    listed = {c["id"]: c for c in client.get("/api/admin/platform/companies", headers=_platform(client)).json()}
    assert listed[tid]["has_admin"] and listed[tid]["invite"]["status"] == "used"


def test_resending_cancels_the_previous_link(client, mails):
    created, email = _invite(client, mails)
    old = _token(created["link"])
    r = client.post(f"/api/admin/platform/companies/{created['id']}/invite", headers=_platform(client), json={})
    assert r.status_code == 200 and r.json()["email"] == email
    assert client.post("/api/signup/preview", json={"token": old}).status_code == 410
    assert client.post("/api/signup/preview", json={"token": _token(r.json()["link"])}).status_code == 200
    assert client.post("/api/signup/preview", json={"token": "x" * 43}).status_code == 404


def test_expired_link_is_refused(client, mails):
    from datetime import datetime, timedelta, timezone
    created, _ = _invite(client, mails)
    with SessionLocal() as db:
        db.query(CompanyInvite).filter(CompanyInvite.tenant_id == created["id"]).update(
            {"expires_at": datetime.now(timezone.utc) - timedelta(minutes=1)})
        db.commit()
    assert client.post("/api/signup/preview", json={"token": _token(created["link"])}).status_code == 410


def test_billing_data_follows_the_sat_rules(client, mails):
    created, _ = _invite(client, mails)
    h = _platform(client)
    url = f"/api/admin/platform/companies/{created['id']}/profile"
    assert client.put(url, headers=h, json={"rfc": "ABC991332XY1"}).status_code == 422  # month 13
    assert client.put(url, headers=h, json={"rfc": "GOMA800101AB1", "tax_regime": "601"}).status_code == 422  # moral regime, física RFC
    assert client.put(url, headers=h, json={"tax_zip": "6600"}).status_code == 422
    assert client.put(url, headers=h, json={"cfdi_use": "D01"}).status_code == 422
    ok = client.put(url, headers=h, json={"rfc": "goma800101ab1", "tax_regime": "626", "tax_zip": "31000", "contact_name": "Ana"})
    assert ok.status_code == 200 and ok.json()["profile"]["rfc"] == "GOMA800101AB1"
    assert client.get(url, headers=h).json()["profile"]["contact_name"] == "Ana"
    bad = client.post("/api/signup", data={**FORM, "token": _token(created["link"]), "rfc": "", "tax_regime": ""})
    assert bad.status_code == 422  # signup needs the billing data
    assert client.post("/api/signup/preview", json={"token": _token(created["link"])}).status_code == 200  # link still usable


def test_a_taken_email_cannot_be_invited(client, mails):
    from tests.test_v100_tenancy import _other_company
    _, taken, _ = _other_company()
    r = client.post("/api/admin/platform/companies/invite", headers=_platform(client),
                    json={"name": "Otra", "slug": f"otra-{uuid4().hex[:6]}", "admin_email": taken})
    assert r.status_code == 409


def test_a_client_company_sets_its_app_rules_but_not_the_platform_ones(client):
    from tests.test_v100_tenancy import PASSWORD, _other_company
    tid, admin, _ = _other_company()
    h = _login(client, admin, PASSWORD)
    view = client.get("/api/admin/system/settings", headers=h).json()
    assert set(view["mobile"]) == {"mobile_invite_hours", "mobile_require_device_auth"}
    assert "privacy_acceptance_required" not in view["privacy"]
    r = client.put("/api/admin/system/settings/mobile", headers=h, json={"mobile_invite_hours": 12})
    assert r.status_code == 200, r.text
    assert TENANT_OVERRIDES[tid]["mobile_invite_hours"] == 12
    assert client.put("/api/admin/system/settings/privacy", headers=h, json={"privacy_acceptance_required": False}).status_code in (403, 422)
    assert "folder" not in client.get("/api/admin/evidence/summary", headers=h).json()
    assert "folder" in client.get("/api/admin/evidence/summary", headers=_platform(client)).json()


def test_no_link_without_the_panel_public_address(client, mails, monkeypatch):
    from app.models import Tenant
    monkeypatch.setattr(settings, "panel_public_url", "")
    slug = f"sin-dir-{uuid4().hex[:6]}"
    r = client.post("/api/admin/platform/companies/invite", headers=_platform(client),
                    json={"name": "Sin dirección", "slug": slug, "admin_email": f"a-{uuid4().hex[:6]}@x.mx"})
    assert r.status_code == 409 and "dirección pública del panel" in r.json()["detail"]
    with SessionLocal() as db:
        assert db.query(Tenant).filter(Tenant.slug == slug).first() is None
    assert mails == []


def test_the_activation_page_shows_the_employees_company(client, outbox):
    from tests.test_v090_mobile_app import _code_from
    from tests.test_v100_tenancy import PASSWORD, _other_company
    tid, admin, fence = _other_company()
    h = _login(client, admin, PASSWORD)
    assert client.put("/api/admin/branding", headers=h, json={"company_name": "Espiga", "tagline": "", "primary_color": "#aa3300"}).status_code == 200
    employee = client.post("/api/admin/directory/employees", headers=h, json={"name": "Eva Sol"}).json()
    created = client.post(f"/api/admin/biostar/employees/{employee['id']}/mobile-account", headers=h, json={
        "username": f"eva.{uuid4().hex[:6]}", "enabled": True, "allowed_punch_types": ["entry", "exit"],
        "allowed_geofence_ids": [fence], "send_invitation": True}).json()
    preview = client.post("/api/mobile/v1/enroll/preview", json={"code": _code_from(created)}).json()
    assert preview["company"] == "Espiga" and preview["primary_color"] == "#aa3300"
    assert preview["logo_url"] == f"/branding/logo?company={tid}"


def test_a_client_corrects_its_own_billing_data(client):
    from tests.test_v100_tenancy import PASSWORD, _other_company
    tid, admin, _ = _other_company()
    h = _login(client, admin, PASSWORD)
    full = {"contact_name": "Ana", "contact_email": "ana@x.mx", "rfc": "XYZ010101AB1", "tax_name": "X Y Z",
            "tax_regime": "601", "tax_zip": "31000", "cfdi_use": "G03"}
    assert client.put("/api/admin/company/profile", headers=h, json={**full, "rfc": ""}).status_code == 422
    assert client.put("/api/admin/company/profile", headers=h, json={**full, "tax_regime": "612"}).status_code == 422  # física regime
    r = client.put("/api/admin/company/profile", headers=h, json=full)
    assert r.status_code == 200 and client.get("/api/admin/company/profile", headers=h).json()["profile"]["tax_name"] == "X Y Z"
    platform = client.get(f"/api/admin/platform/companies/{tid}/profile", headers=_platform(client)).json()["profile"]
    assert platform["rfc"] == "XYZ010101AB1"
    assert client.get(f"/api/admin/platform/companies/{tid}/profile", headers=h).status_code == 403  # not another company's
