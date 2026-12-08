"""0.7.3: BioStar X with its factory (self-signed) certificate on the same PC, and errors a person can act on."""
import asyncio
import datetime as dt
import ipaddress
import json
import socket
import ssl
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from uuid import uuid4

import pytest
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import NameOID
from fastapi.testclient import TestClient

from app import biostar_tls, licensing, main
from app.biostar import BioStarClient, BioStarError
from app.config import Settings, settings
from app.db import SessionLocal
from app.models import AppUser, Role
from app.security import hash_password


def _cert(tmp_path, name):
    key = ec.generate_private_key(ec.SECP256R1())
    subject = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, name)])  # not 127.0.0.1: like BioStar X's own
    now = dt.datetime.now(dt.timezone.utc)
    cert = (x509.CertificateBuilder().subject_name(subject).issuer_name(subject).public_key(key.public_key())
            .serial_number(x509.random_serial_number()).not_valid_before(now - dt.timedelta(days=1))
            .not_valid_after(now + dt.timedelta(days=365))
            .add_extension(x509.SubjectAlternativeName([x509.DNSName(name)]), critical=False)
            .sign(key, hashes.SHA256()))
    crt, k = tmp_path / f"{name}.crt", tmp_path / f"{name}.key"
    crt.write_bytes(cert.public_bytes(serialization.Encoding.PEM))
    k.write_bytes(key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()))
    return crt, k, cert.public_bytes(serialization.Encoding.PEM).decode()


class FakeBioStar(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers.get("content-length", 0))) or b"{}")
        if self.path == "/api/login":
            ok = body.get("User", {}).get("password") == "Clave-BioStar-1"
            self.send_response(200 if ok else 401)
            if ok:
                self.send_header("bs-session-id", "sesion-123")
            self.send_header("content-type", "application/json")
            self.end_headers()
            self.wfile.write(b"{}")
            return
        self.send_response(404)
        self.end_headers()


@pytest.fixture()
def biostar(tmp_path):
    crt, key, pem = _cert(tmp_path, "biostarx-local")
    server = HTTPServer(("127.0.0.1", 0), FakeBioStar)
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    ctx.load_cert_chain(crt, key)
    server.socket = ctx.wrap_socket(server.socket, server_side=True)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield f"https://127.0.0.1:{server.server_address[1]}", pem
    server.shutdown()


def _login(url, pem=None, password="Clave-BioStar-1"):
    config = {"base_url": url, "username": "svc", "password": password, "verify_tls": True, "timeout_seconds": 5}
    config["tls_cert_pem"] = pem if pem is not None else settings.biostar_tls_cert_pem

    async def go():
        async with BioStarClient(config=config) as c:
            return await c.login(force=True)
    return asyncio.run(go())


def test_factory_certificate_is_refused_with_a_clear_message(biostar):
    url, _ = biostar
    with pytest.raises(BioStarError, match="no es de confianza.*Ver certificado"):
        _login(url)


def test_trusting_the_exact_certificate_connects_even_with_another_name(biostar):
    url, pem = biostar
    assert _login(url, pem) == "sesion-123"


def test_a_different_certificate_is_refused_even_after_trusting_one(biostar, tmp_path):
    url, _ = biostar
    _, _, other = _cert(tmp_path, "intruso")
    with pytest.raises(BioStarError, match="no es el que se aprobó"):
        _login(url, other)


def test_certificate_review_shows_the_fingerprint(biostar):
    url, pem = biostar
    info = biostar_tls.fetch_certificate(url)
    assert info["sha256"] == biostar_tls.pem_fingerprint(pem) and len(info["sha256"]) == 95
    assert info["self_signed"] and not info["system_trusted"] and info["subject"] == "biostarx-local"


def test_wrong_password_and_wrong_port_explain_themselves(biostar):
    url, pem = biostar
    with pytest.raises(BioStarError, match="usuario o la contraseña"):
        _login(url, pem, password="otra")
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        closed = s.getsockname()[1]
    with pytest.raises(BioStarError, match="Nadie responde en 127.0.0.1:%d" % closed):
        _login(f"https://127.0.0.1:{closed}", pem)


def test_plain_http_port_is_recognised():
    server = HTTPServer(("127.0.0.1", 0), FakeBioStar)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        with pytest.raises(BioStarError, match="sin HTTPS"):
            _login(f"https://127.0.0.1:{server.server_address[1]}")
    finally:
        server.shutdown()


def test_production_still_refuses_turning_verification_off():
    with pytest.raises(ValueError, match="producción"):
        Settings(_env_file=None, app_env="production", biostar_verify_tls=False, secret_key="x" * 48)


def test_panel_trust_flow(biostar, monkeypatch):
    url, pem = biostar
    monkeypatch.setattr(licensing, "DEMO_SEATS", 10_000)
    monkeypatch.setattr(settings, "biostar_tls_cert_pem", "")
    name = f"jefa{uuid4().hex[:6]}"
    with SessionLocal() as db:
        db.add(AppUser(username=name, full_name="Administradora", password_hash=hash_password("Admin-Seguro-2026!"), role=Role.ADMIN, active=True))
        db.commit()
    with TestClient(main.app) as client:
        h = {"Authorization": "Bearer " + client.post("/api/auth/login", json={"username": name, "password": "Admin-Seguro-2026!"}).json()["access_token"]}
        info = client.post("/api/admin/integrations/biostar/certificate", headers=h, json={"base_url": url}).json()
        assert "trusted" in info, info
        assert info["trusted"] is False and "pem" not in info
        # Approving a fingerprint nobody saw is refused.
        bad = client.post("/api/admin/integrations/biostar/certificate/trust", headers=h, json={"base_url": url, "sha256": "AA:" * 31 + "AA"})
        assert bad.status_code == 409
        ok = client.post("/api/admin/integrations/biostar/certificate/trust", headers=h, json={"base_url": url, "sha256": info["sha256"]})
        assert ok.status_code == 200, ok.text
        assert settings.biostar_tls_cert_pem.strip() == pem.strip()
        assert client.get("/api/admin/integrations/biostar/status", headers=h).json()["tls_pinned"]["sha256"] == info["sha256"]
        assert client.post("/api/admin/integrations/biostar/certificate", headers=h, json={"base_url": url}).json()["trusted"] is True
        assert _login(url) == "sesion-123"  # the running client now uses the approved certificate
        assert client.delete("/api/admin/integrations/biostar/certificate", headers=h).json() == {"trusted": False}
        assert settings.biostar_tls_cert_pem == ""


# ------------------------------------------------------------------ 0.7.4: certificates that break OpenSSL's chain rules
def _odd_cert(tmp_path, *, expired=False, bad_ca=False):
    """Like many factory certificates: signed by a private CA that is not sent, CA flag set without
    certificate-signing key usage, no key identifiers, optionally expired."""
    ca_key = ec.generate_private_key(ec.SECP256R1())
    key = ec.generate_private_key(ec.SECP256R1())
    now = dt.datetime.now(dt.timezone.utc)
    start, end = (now - dt.timedelta(days=900), now - dt.timedelta(days=10)) if expired else (now - dt.timedelta(days=1), now + dt.timedelta(days=90))
    b = (x509.CertificateBuilder().subject_name(x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "BioStar X")]))
         .issuer_name(x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "Suprema Device CA")])).public_key(key.public_key())
         .serial_number(x509.random_serial_number()).not_valid_before(start).not_valid_after(end))
    if bad_ca:
        b = b.add_extension(x509.BasicConstraints(ca=True, path_length=None), critical=False).add_extension(
            x509.KeyUsage(digital_signature=True, content_commitment=False, key_encipherment=False, data_encipherment=False,
                          key_agreement=False, key_cert_sign=False, crl_sign=False, encipher_only=False, decipher_only=False), critical=True)
    cert = b.sign(ca_key, hashes.SHA256())
    crt, k = tmp_path / "odd.crt", tmp_path / "odd.key"
    crt.write_bytes(cert.public_bytes(serialization.Encoding.PEM))
    k.write_bytes(key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()))
    return crt, k, cert.public_bytes(serialization.Encoding.PEM).decode()


def _serve(crt, key):
    server = HTTPServer(("127.0.0.1", 0), FakeBioStar)
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    ctx.load_cert_chain(crt, key)
    server.socket = ctx.wrap_socket(server.socket, server_side=True)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server, f"https://127.0.0.1:{server.server_address[1]}"


@pytest.mark.parametrize("kind", ["private_ca", "bad_ca_flags", "expired"])
def test_approved_certificate_works_even_if_it_breaks_chain_rules(tmp_path, kind):
    crt, key, pem = _odd_cert(tmp_path, expired=kind == "expired", bad_ca=kind == "bad_ca_flags")
    server, url = _serve(crt, key)
    try:
        assert _login(url, pem) == "sesion-123"
        with pytest.raises(BioStarError, match="no es de confianza|vencido"):
            _login(url, "")
    finally:
        server.shutdown()


def test_replaced_certificate_is_refused_before_sending_the_password(tmp_path, biostar):
    url, _ = biostar
    _, _, approved = _odd_cert(tmp_path)
    FakeBioStar.seen = 0
    with pytest.raises(BioStarError, match="no es el que se aprobó"):
        _login(url, approved)


def test_sync_client_path_is_pinned_too(biostar):
    url, pem = biostar
    host, port = url.rsplit(":", 1)[0].split("//")[1], int(url.rsplit(":", 1)[1])
    ctx = biostar_tls.pinned_context(pem)
    with socket.create_connection((host, port)) as raw, ctx.wrap_socket(raw, server_hostname=host) as tls:
        assert tls.version()
    _, _, other = _cert_other()
    with pytest.raises(ssl.SSLError):
        with socket.create_connection((host, port)) as raw, biostar_tls.pinned_context(other).wrap_socket(raw, server_hostname=host):
            pass


def _cert_other():
    import tempfile, pathlib
    return _cert(pathlib.Path(tempfile.mkdtemp()), "otro")
