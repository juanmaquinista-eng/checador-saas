"""1.0.0: terms, privacy notices and the evidence of who accepted which exact text."""
import csv
import io

from fastapi.testclient import TestClient

from app import privacy
from app.legal import sha256
from app.config import settings
from app.db import SessionLocal
from app.models import LegalText, PrivacyAcceptance
from app.tenancy import DEFAULT_TENANT_ID, set_tenant
from tests.test_v100_tenancy import PASSWORD, _login, _other_company


def test_public_pages_are_drafts_and_name_the_platform(legal_ready):
    from app.main import app
    with TestClient(app) as client:
        for doc in ("terminos", "privacidad", "cookies", "reembolso"):
            page = client.get(f"/legal/{doc}")
            assert page.status_code == 200 and "BORRADOR" in page.text and "Plataforma de Prueba" in page.text
        assert client.get("/legal/otro").status_code == 404


def test_company_notice_cannot_be_accepted_or_published_with_blanks(monkeypatch, legal_ready):
    with SessionLocal() as db:
        set_tenant(db, DEFAULT_TENANT_ID)
        complete = privacy.current_notice(db)
        assert complete["complete"] and "Empresa de Prueba" in complete["text"] and "Plataforma de Prueba" in complete["text"]
        assert complete["text"].count("Cloudflare") == 1  # the platform sits behind Cloudflare: named once, as a provider
        monkeypatch.setattr(settings, "company_address", "")
        blank = privacy.current_notice(db)
        assert not blank["complete"] and blank["missing"] == ["domicilio de la empresa"]
        assert blank["version"] != complete["version"]  # another text, another version
        try:
            privacy.update_notice(db, "Responsable: [Razón social]. " * 20, actor_id=None)
            raise AssertionError("se publicó un aviso con espacios sin llenar")
        except ValueError as exc:
            assert "[Razón social]" in str(exc)


def test_company_legal_identity_is_never_inherited_from_the_platform(legal_ready):
    tenant_id, _, _ = _other_company()
    from app.config import current_tenant
    token = current_tenant.set(tenant_id)
    try:
        assert settings.company_legal_name == "" and settings.platform_legal_name == "Plataforma de Prueba S.A. de C.V."
    finally:
        current_tenant.reset(token)


def test_client_panel_waits_for_both_boxes_and_the_acceptance_is_traceable(monkeypatch, legal_ready):
    monkeypatch.setattr(settings, "legal_acceptance_required", True)
    tenant_id, other_admin, _ = _other_company()
    from app.main import app
    with TestClient(app) as client:
        mine = _login(client, settings.bootstrap_admin_username, settings.bootstrap_admin_password)
        theirs = _login(client, other_admin, PASSWORD)
        assert client.get("/api/admin/geofences", headers=mine).status_code == 200  # the platform's staff accept nothing
        assert client.get("/api/admin/geofences", headers=theirs).status_code == 403
        assert [d["doc"] for d in client.get("/api/auth/legal", headers=theirs).json()["pending"]] == ["terminos", "privacidad"]
        assert client.post("/api/auth/legal/accept", headers=theirs, json={"terminos": True}).status_code == 422
        r = client.post("/api/auth/legal/accept", headers={**theirs, "User-Agent": "Navegador de prueba"},
                        json={"terminos": True, "privacidad": True})
        assert r.status_code == 200, r.text
        assert client.get("/api/admin/geofences", headers=theirs).status_code == 200

        with SessionLocal() as db:
            set_tenant(db, tenant_id)
            rows = db.query(PrivacyAcceptance).filter(PrivacyAcceptance.document.in_(["terminos", "privacidad"])).all()
            assert len(rows) == 2 and all(r.ip and r.who.startswith("Admin otra <") and r.user_agent == "Navegador de prueba" for r in rows)
            assert {t.sha256 for t in db.query(LegalText).all()} >= {r.text_sha256 for r in rows}

        export = client.get("/api/admin/legal/acceptances.csv", headers=mine)  # the platform sees every company
        lines = list(csv.DictReader(io.StringIO(export.text.lstrip("﻿"))))
        mine_rows = [l for l in lines if l["empresa_id"] == str(tenant_id)]
        assert {l["documento"] for l in mine_rows} == {"terminos", "privacidad"}
        text = client.get(f"/api/admin/legal/texts/{mine_rows[0]['sha256_del_texto']}", headers=mine)
        assert text.status_code == 200 and "BORRADOR" in text.text
        own = client.get("/api/admin/legal/acceptances.csv", headers=theirs).text  # a company sees only its own
        assert all(l["empresa_id"] == str(tenant_id) for l in csv.DictReader(io.StringIO(own.lstrip("﻿"))))


def test_panel_acceptance_waits_for_the_platform_legal_data(monkeypatch):
    monkeypatch.setattr(settings, "legal_acceptance_required", True)
    monkeypatch.setattr(settings, "platform_legal_name", "")
    _, other_admin, _ = _other_company()
    from app.main import app
    with TestClient(app) as client:
        theirs = _login(client, other_admin, PASSWORD)
        r = client.post("/api/auth/legal/accept", headers=theirs, json={"terminos": True, "privacidad": True})
        assert r.status_code == 409 and "proveedor" in r.json()["detail"]


def test_platform_edits_a_text_and_everyone_accepts_the_new_version(monkeypatch, legal_ready):
    monkeypatch.setattr(settings, "legal_acceptance_required", True)
    _, other_admin, _ = _other_company()
    from app.main import app
    with TestClient(app) as client:
        mine = _login(client, settings.bootstrap_admin_username, settings.bootstrap_admin_password)
        theirs = _login(client, other_admin, PASSWORD)
        assert client.post("/api/auth/legal/accept", headers=theirs, json={"terminos": True, "privacidad": True}).status_code == 200
        before = client.get("/api/legal/terminos").json()
        new = "Términos nuevos de {platform_legal_name}, con {llaves} que no son datos. " * 5
        assert client.put("/api/admin/platform/legal/terminos", headers=theirs, json={"text": new}).status_code == 403  # clients never
        r = client.put("/api/admin/platform/legal/terminos", headers=mine, json={"text": new})
        assert r.status_code == 200 and r.json()["edited"] and r.json()["template"] == new.strip()
        after = client.get("/legal/terminos").text
        assert "Términos nuevos de Plataforma de Prueba" in after and "{llaves}" in after
        assert client.get("/api/legal/terminos").json()["version"] != before["version"]
        assert [d["doc"] for d in client.get("/api/auth/legal", headers=theirs).json()["pending"]] == ["terminos"]
        published = sha256(client.get("/api/legal/terminos").json()["text"])  # kept from the moment it was published
        assert client.get(f"/api/admin/legal/texts/{published}", headers=mine).status_code == 200
        restored = client.put("/api/admin/platform/legal/terminos", headers=mine, json={"text": ""}).json()
        assert not restored["edited"] and restored["version"] == before["version"]
