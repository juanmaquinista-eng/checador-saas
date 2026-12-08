"""0.9.3 · End-to-end run of the evidence selfie against a real Hub process (both listeners).

The photo is the real output of the app's prepareEvidencePhoto (written by test_e2e/evidence_photo_out_test.dart).
Arguments: <data dir of the running Hub> <selfie.jpg>.

HTTPS 18443 = panel/LAN listener (proxy headers ignored). HTTP 127.0.0.1:18780 = cloudflared listener.
Cloudflare is simulated by sending its headers (cf-ray, cf-connecting-ip, x-forwarded-for, cf-visitor) to 18780,
exactly as cloudflared forwards them.
"""
import os
import socket
import ssl
import sys
import time
import uuid
from datetime import datetime, timedelta, timezone

import base64

import httpx
import pyotp
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec

PHONE_KEY = ec.generate_private_key(ec.SECP256R1())  # stands in for the Keystore / Secure Enclave key
PHONE_PUB = base64.b64encode(PHONE_KEY.public_key().public_bytes(serialization.Encoding.DER,
                                                                 serialization.PublicFormat.SubjectPublicKeyInfo)).decode()


def sign_punch(key, sid, idem, ptype, lat, lon):
    msg = "\n".join(["caneit-punch-v1", str(sid), idem, ptype, f"{lat:.6f}", f"{lon:.6f}"]).encode()
    return base64.b64encode(key.sign(msg, ec.ECDSA(hashes.SHA256()))).decode()

DATA = sys.argv[1]
SELFIE = open(sys.argv[2], "rb").read()
CA = os.path.join(DATA, "security/tls/caneit-ca.crt")
PANEL = "https://localhost:18443"
TUNNEL = "http://127.0.0.1:18780"
CF = {"cf-ray": "8e2e-QRO", "cf-connecting-ip": "189.203.10.20", "x-forwarded-for": "189.203.10.20", "cf-visitor": '{"scheme":"https"}'}
RESULTS = []


def check(name, ok, detail=""):
    RESULTS.append((name, bool(ok), detail))
    print(("PASS " if ok else "FAIL ") + name + (f"  [{detail}]" if detail and not ok else ""))


def nextcode(secret, offset=30):
    return pyotp.TOTP(secret).at(datetime.now(timezone.utc) + timedelta(seconds=offset))


# ------------------------------------------------------------------ TLS
ctx = ssl.create_default_context(cafile=CA)
with socket.create_connection(("127.0.0.1", 18443)) as raw, ctx.wrap_socket(raw, server_hostname="localhost") as tls:
    check("TLS: la cadena valida contra la CA local (nombre localhost)", True)
    check("TLS: versión negociada TLS 1.2+", tls.version() in ("TLSv1.2", "TLSv1.3"), tls.version())
try:
    weak = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    weak.check_hostname = False
    weak.verify_mode = ssl.CERT_NONE
    weak.maximum_version = ssl.TLSVersion.TLSv1_1
    weak.minimum_version = ssl.TLSVersion.TLSv1
    with socket.create_connection(("127.0.0.1", 18443)) as raw, weak.wrap_socket(raw) as t:
        check("TLS: rechaza TLS 1.0/1.1", False, t.version())
except (ssl.SSLError, OSError):
    check("TLS: rechaza TLS 1.0/1.1", True)

panel = httpx.Client(base_url=PANEL, verify=ssl.create_default_context(cafile=CA), timeout=30)
tunnel = httpx.Client(base_url=TUNNEL, timeout=30)

# ------------------------------------------------------------------ security headers
r = panel.get("/setup")
h = r.headers
check("Cabeceras: HSTS en HTTPS", "strict-transport-security" in h)
check("Cabeceras: CSP sin unsafe-inline en scripts", "content-security-policy" in h and "script-src 'self'" in h["content-security-policy"], h.get("content-security-policy", "")[:80])
check("Cabeceras: X-Frame-Options / frame-ancestors", h.get("x-frame-options", "").upper() == "DENY" or "frame-ancestors 'none'" in h.get("content-security-policy", ""))
check("Cabeceras: nosniff", h.get("x-content-type-options") == "nosniff")
check("Cabeceras: sin 'server: uvicorn'", "uvicorn" not in h.get("server", ""))

# ------------------------------------------------------------------ tunnel before setup
r = tunnel.get("/api/setup/status", headers=CF)
check("Túnel: /api/setup/status no responde por internet", r.status_code == 404, str(r.status_code))
r = tunnel.post("/api/setup/admin", headers=CF, json={"username": "intruso", "full_name": "Intruso X", "password": "Xx-123456789-Yy"})
check("Túnel: no se puede crear el administrador por internet", r.status_code == 404, str(r.status_code))
r = panel.post("/api/setup/admin", headers={"x-forwarded-for": "127.0.0.1", "cf-connecting-ip": "200.1.1.1"},
               json={"username": "intruso", "full_name": "Intruso X", "password": "Xx-123456789-Yy"})
check("Puerto 8443: cabeceras de proxy falsas no cuentan como servidor local", r.status_code in (403, 404), str(r.status_code))

# ------------------------------------------------------------------ wizard (from the server itself)
ADMIN, PASS = "jperez", "Tigre-Azul-Montana-77"
st = panel.get("/api/setup/status").json()
check("Asistente: pendiente al inicio", st.get("admin_exists") is False and st.get("local_request") is True)
r = panel.post("/api/setup/admin", json={"username": ADMIN, "full_name": "Juan Pérez", "password": PASS})
check("Asistente: crear administrador", r.status_code == 201, r.text[:200])
enroll = {"Authorization": "Bearer " + r.json()["access_token"]}
r = panel.post("/api/setup/complete", headers=enroll)
check("Asistente: sin dos pasos no termina", r.status_code == 403, str(r.status_code))
setup = panel.post("/api/account/2fa/setup", headers=enroll, json={"current_password": PASS}).json()
SECRET = setup["secret"]
r = panel.post("/api/account/2fa/enable", headers=enroll, json={"code": pyotp.TOTP(SECRET).now()})
check("Asistente: activar dos pasos", r.status_code == 200, r.text[:200])
full = {"Authorization": "Bearer " + r.json()["access_token"]}
used = {pyotp.TOTP(SECRET).now()}

r = panel.post("/api/setup/complete", headers=full)
check("Asistente: sin contraseña de respaldos no termina (409)", r.status_code == 409, str(r.status_code))

# Confirmation flow for a sensitive change
r = panel.put("/api/admin/system/settings/backups", headers=full, json={"backup_password": "Respaldo-Planta-2026!", "backup_copy_dir": ""})
check("Confirmación: cambiar respaldos sin confirmar -> 428", r.status_code == 428, str(r.status_code))
time.sleep(0)
code = nextcode(SECRET)
r = panel.post("/api/account/confirm", headers=full, json={"current_password": PASS, "code": code})
check("Confirmación: contraseña + código", r.status_code == 200, r.text[:200])
confirm = r.json().get("confirm_token", "")
conf = {**full, "X-CANEIT-Confirm": confirm}
r = panel.put("/api/admin/system/settings/backups", headers=conf, json={"backup_password": "Respaldo-Planta-2026!", "backup_copy_dir": ""})
check("Respaldos: contraseña guardada con confirmación", r.status_code == 200, r.text[:200])
r = panel.put("/api/admin/system/settings/mobile", headers=conf,
              json={"mobile_public_url": "https://asistencia.ejemplo.mx", "mobile_connection_mode": "tunnel"})
check("App: dirección pública (túnel) guardada", r.status_code == 200, r.text[:200])
cfg = panel.get("/api/admin/system/settings", headers=full).json()
mob = next((g for g in (cfg.get("groups") or []) if g.get("id") == "mobile"), None) if isinstance(cfg, dict) else None
r = panel.post("/api/setup/complete", headers=full)
check("Asistente: termina con respaldos configurados", r.status_code == 200, r.text[:200])
secrets_dump = str(cfg)
check("Configuración: la contraseña de respaldos no se devuelve", "Respaldo-Planta-2026!" not in secrets_dump)

# ------------------------------------------------------------------ panel from the tunnel (Cloudflare)
for path in ("/", "/setup", "/api/admin/users", "/api/admin/system/settings", "/api/auth/login", "/caneit-ca.crt", "/api/admin/system/tls/ca.crt"):
    r = tunnel.get(path, headers=CF) if path != "/api/auth/login" else tunnel.post(path, headers=CF, json={"username": ADMIN, "password": PASS})
    check(f"Túnel (solo la app): {path} -> 404", r.status_code == 404, str(r.status_code))
r = tunnel.get("/api/admin/users", headers={**CF, "Authorization": full["Authorization"]})
check("Túnel: ni con token válido se llega al panel", r.status_code == 404, str(r.status_code))
r = tunnel.get("/api/health", headers=CF)
check("Túnel: salud mínima sin detalles", r.status_code == 200 and r.json() == {"status": "ok"}, r.text[:120])
r = tunnel.get("/api/mobile/v1/hello", headers=CF)
check("Túnel: la app sí responde (hello)", r.status_code == 200 and "version" not in r.json(), r.text[:160])
check("Túnel: /activar responde", tunnel.get("/activar", headers=CF).status_code == 200)
# Tray / local tools on the same listener without proxy headers still work
r = tunnel.get("/api/admin/users")
check("Puerto local sin Cloudflare (bandeja): el panel no se abre por HTTP", r.status_code in (401, 426), str(r.status_code))

# ------------------------------------------------------------------ data set-up (geofence, employee, invite)
r = panel.post("/api/admin/geofences", headers=full, json={"name": "Planta Norte", "latitude": 28.70, "longitude": -106.10, "radius_m": 80})
check("Geocerca creada", r.status_code == 201, r.text[:200])
fence = r.json()
sys.path.insert(0, os.getcwd())
from app.db import SessionLocal  # noqa: E402
from app.models import BioStarEmployee  # noqa: E402
bid = "E2E" + uuid.uuid4().hex[:6]
with SessionLocal() as db:
    db.add(BioStarEmployee(biostar_user_id=bid, name="María Pérez Soto", email="maria@ejemplo.mx", department="Planta"))
    db.commit()
r = panel.post(f"/api/admin/biostar/employees/{bid}/mobile-account", headers=full, json={
    "username": "maria.perez", "enabled": True, "allowed_punch_types": ["entry", "exit"], "allowed_geofence_ids": [fence["id"]],
    "send_invitation": True})
check("Cuenta móvil + invitación QR", r.status_code == 201 and r.json().get("invitation"), r.text[:300])
created = r.json()
code = created["invitation"]["code"]
exp = created["invitation"].get("expires_at")
if exp:
    hours = (datetime.fromisoformat(exp) - datetime.now(timezone.utc)).total_seconds() / 3600
    check("Invitación vence en 24 h", 23 <= hours <= 24.1, f"{hours:.1f}")

# ------------------------------------------------------------------ phone through the tunnel
r = tunnel.post("/api/mobile/v1/auth/login", headers=CF, json={"username": "maria.perez", "password": "cualquier-cosa-1", "device_id": "telefono-12345678"})
check("App: inicio con contraseña apagado (solo QR)", r.status_code == 403, str(r.status_code))
r = tunnel.post("/api/mobile/v1/enroll/preview", headers=CF, json={"code": code})
check("App: vista previa del código", r.status_code == 200, r.text[:200])
device = "e2e-phone-" + uuid.uuid4().hex[:10]
r = tunnel.post("/api/mobile/v1/enroll/activate", headers=CF, json={"code": code, "device_id": device, "device_name": "Moto G",
                                                                     "platform": "android", "app_version": "1.2.0",
                                                                     "device_key": PHONE_PUB, "device_key_kind": "android-keystore"})
check("App: activación con llave del teléfono", r.status_code == 200 and r.json().get("profile", r.json()).get("device_key_registered") is not False, r.text[:200])
tokens = r.json()
phone = {**CF, "Authorization": "Bearer " + tokens["access_token"]}
r = tunnel.post("/api/mobile/v1/enroll/activate", headers=CF, json={"code": code, "device_id": "otro-telefono-123456",
                                                                     "platform": "android"})
check("App: el código no sirve en otro teléfono", r.status_code in (404, 410), str(r.status_code))
me = tunnel.get("/api/mobile/v1/me", headers=phone)
check("App: perfil", me.status_code == 200, me.text[:200])
tunnel.post("/api/mobile/v1/privacy/accept", headers=phone, json={"accepted": True, "version": "1"})
sid = me.json().get("session_id")
check("App: el perfil trae la sesión y la llave registrada", bool(sid) and me.json().get("device_key_registered") is True, me.text[:200])



import hashlib  # noqa: E402

SHA = hashlib.sha256(SELFIE).hexdigest()


def sign_v2(key, sid, idem, ptype, lat, lon, photo_sha):
    msg = "\n".join(["caneit-punch-v2", str(sid), idem, ptype, f"{lat:.6f}", f"{lon:.6f}", photo_sha]).encode()
    return base64.b64encode(key.sign(msg, ec.ECDSA(hashes.SHA256()))).decode()


def punch(ptype, lat, lon, *, photo=SELFIE, signed_sha=None, version=2, idem=None):
    idem = idem or uuid.uuid4().hex
    body = {"punch_type": ptype, "latitude": lat, "longitude": lon, "accuracy_m": 12, "idempotency_key": idem,
            "device_auth": "biometric", "signature_version": version}
    sha = hashlib.sha256(photo).hexdigest() if photo else ""
    if version == 2:
        body["device_signature"] = sign_v2(PHONE_KEY, sid, idem, ptype, lat, lon, signed_sha if signed_sha is not None else sha)
    else:
        body["device_signature"] = sign_punch(PHONE_KEY, sid, idem, ptype, lat, lon)
    if photo:
        body["photo_jpeg"] = base64.b64encode(photo).decode()
    return tunnel.post("/api/mobile/v1/punches", headers=phone, json=body), idem


# ------------------------------------------------------------------ rule: off (default after install)
r = panel.get("/api/admin/system/settings", headers=full)
rules = r.json().get("rules", {}) if r.status_code == 200 else {}
check("Reglas: foto de evidencia desactivada al instalar", rules.get("photo_evidence_mode") == "off", str(rules)[:200])
check("Reglas: retención de 90 días al instalar", rules.get("photo_evidence_retention_days") == 90, str(rules)[:200])
check("App: perfil anuncia la regla (off)", me.json().get("photo_evidence", {}).get("mode") == "off", me.text[:200])


def save_rules(values):
    global conf
    r = panel.put("/api/admin/system/settings/rules", headers=conf, json=values)
    if r.status_code == 428:
        code = nextcode(SECRET, 60)
        conf = {**full, "X-CANEIT-Confirm": panel.post("/api/account/confirm", headers=full, json={"current_password": PASS, "code": code}).json().get("confirm_token", "")}
        r = panel.put("/api/admin/system/settings/rules", headers=conf, json=values)
    return r


r = save_rules({"photo_evidence_mode": "siempre"})
check("Reglas: un modo desconocido se rechaza", r.status_code == 422, f"{r.status_code} {r.text[:160]}")
r = save_rules({"photo_evidence_mode": "required", "photo_evidence_retention_days": 30})
check("Reglas: foto obligatoria y 30 días guardados", r.status_code == 200, f"{r.status_code} {r.text[:200]}")
me = tunnel.get("/api/mobile/v1/me", headers=phone)
check("App: perfil pide la app 1.2.0 y foto obligatoria",
      me.json().get("min_app_version") == "1.2.0" and me.json().get("photo_evidence", {}).get("mode") == "required", me.text[:300])
priv = me.json().get("privacy", {})
check("Aviso: al activar la foto el aviso cambia y se vuelve a aceptar",
      "fotografía de tu rostro" in priv.get("text", "") and "30 días" in priv.get("text", "") and priv.get("accepted") is False,
      str(priv)[:200])
r, _ = punch("entry", 28.70, -106.10)
check("Aviso: sin aceptar el aviso nuevo no se checa", r.status_code == 403, f"{r.status_code} {r.text[:120]}")
tunnel.post("/api/mobile/v1/privacy/accept", headers=phone, json={})

# ------------------------------------------------------------------ required
r, _ = punch("entry", 28.70, -106.10, photo=None, version=1)
check("Obligatoria: app 1.1.0 sin foto -> 426 con aviso de actualizar", r.status_code == 426 and "1.2.0" in r.text, f"{r.status_code} {r.text[:160]}")
r, _ = punch("entry", 28.70, -106.10, photo=None)
check("Obligatoria: app 1.2.0 sin foto -> 422", r.status_code == 422, f"{r.status_code} {r.text[:160]}")
r, _ = punch("entry", 28.70, -106.10, signed_sha="0" * 64)
check("Firma: foto distinta a la firmada se rechaza", r.status_code == 403, f"{r.status_code} {r.text[:160]}")
r, _ = punch("entry", 28.80, -106.10)
check("Geocerca: fuera de la zona se rechaza y la foto no se guarda", r.status_code == 403, f"{r.status_code} {r.text[:160]}")
files_before = list((__import__("pathlib").Path(DATA) / "evidence").rglob("*.cie"))
check("Cifrado: ninguna foto guardada todavía", len(files_before) == 0, str(files_before))
r, idem = punch("entry", 28.70, -106.10)
check("Obligatoria: checada con selfie firmada aceptada", r.status_code == 200 and (r.json().get("photo") or {}).get("signed") is True, f"{r.status_code} {r.text[:300]}")
pid = r.json().get("id")
r2, _ = punch("entry", 28.70, -106.10, idem=idem)
check("Reintento: misma checada, sin foto duplicada", r2.status_code == 200 and r2.json().get("id") == pid, r2.text[:160])
files = list((__import__("pathlib").Path(DATA) / "evidence").rglob("*.cie"))
check("Cifrado: un solo archivo .cie en evidence/", len(files) == 1, str(files))
raw = files[0].read_bytes() if files else b""
check("Cifrado: el archivo no contiene la foto en claro", raw[:4] == b"CIE1" and SELFIE[:200] not in raw and SELFIE[-200:] not in raw)
check("Llave: security/evidence.key existe (viaja en el respaldo completo)", (__import__("pathlib").Path(DATA) / "security/evidence.key").exists())

r = panel.get(f"/api/admin/punches/{pid}/photo", headers=full)
check("Panel: el administrador ve la foto idéntica a la que firmó el teléfono", r.status_code == 200 and r.content == SELFIE and r.headers.get("x-evidence-signed") == "1", f"{r.status_code}")
check("Panel: la foto no se guarda en caché", "no-store" in r.headers.get("cache-control", ""))
r = tunnel.get(f"/api/admin/punches/{pid}/photo", headers={**CF, **full})
check("Túnel: la foto no se puede abrir por internet", r.status_code == 404, str(r.status_code))
r = panel.get(f"/api/admin/punches/{pid}/photo", headers={"Authorization": "Bearer " + tokens["access_token"]})
check("Token de la app no abre fotos", r.status_code == 401, str(r.status_code))
audit = panel.get("/api/admin/audit?limit=50", headers=full)
check("Bitácora: la consulta de la foto quedó registrada", "punch.photo_viewed" in audit.text, f"{audit.status_code} {audit.text[:160]}")
listed = [p for p in panel.get("/api/admin/punches", headers=full).json() if p["id"] == pid]
check("Panel: la checada muestra foto firmada", listed and listed[0].get("photo", {}).get("status") == "ok")
csv = panel.get("/api/admin/export.csv", headers=full).text
check("CSV: columna Foto de evidencia", "Foto de evidencia" in csv.splitlines()[0] and "firmada" in csv)
hist = tunnel.get("/api/mobile/v1/punches", headers=phone)
check("App: el historial dice que la checada tiene foto", hist.status_code == 200 and any((p.get("photo") or {}).get("status") == "ok" for p in hist.json()), hist.text[:200])
r = tunnel.post("/api/mobile/punch", headers={**CF, **full}, json={"punch_type": "exit", "latitude": 28.70, "longitude": -106.10, "accuracy_m": 9, "idempotency_key": uuid.uuid4().hex})
check("Navegador: no hay checada web por el túnel", r.status_code in (401, 403, 404), str(r.status_code))
summary = panel.get("/api/admin/evidence/summary", headers=full).json()
check("Resumen: 1 foto guardada", summary.get("stored") == 1 and summary.get("mode") == "required", str(summary)[:200])

# ------------------------------------------------------------------ optional
r = save_rules({"photo_evidence_mode": "optional"})
check("Reglas: foto opcional", r.status_code == 200, r.text[:160])
r, _ = punch("exit", 28.70, -106.10, photo=None)
check("Opcional: sin foto se acepta", r.status_code == 200 and r.json().get("photo") is None, f"{r.status_code} {r.text[:200]}")

if os.environ.get("E2E_KEEP_TOKEN"):  # only for screenshots: keep the photo and hand the panel token over
    with open(os.environ["E2E_KEEP_TOKEN"], "w") as fh:
        fh.write(full["Authorization"].split(" ", 1)[1])
    r, _ = punch("entry", 28.70, -106.10)
    sys.exit(0)

# ------------------------------------------------------------------ retention
sys.path.insert(0, os.getcwd())
from app.models import PunchPhoto  # noqa: E402
with SessionLocal() as db:
    row = db.query(PunchPhoto).filter(PunchPhoto.punch_id == pid).one()
    row.created_at = datetime.now(timezone.utc) - timedelta(days=31)
    db.commit()
from app import privacy as _privacy  # noqa: E402
from app.config import settings as _settings  # noqa: E402
_settings.photo_evidence_retention_days = 30
with SessionLocal() as db:
    result = _privacy.apply_retention(db)
check("Retención: la foto de más de 30 días se borra", result.get("photos_deleted") == 1 and not files[0].exists(), str(result))
r = panel.get(f"/api/admin/punches/{pid}/photo", headers=full)
check("Retención: el panel dice que se eliminó (410)", r.status_code == 410, f"{r.status_code} {r.text[:120]}")

failed = [n for n, ok, _ in RESULTS if not ok]
print(f"\n{len(RESULTS) - len(failed)} de {len(RESULTS)} verificaciones pasaron.")
sys.exit(1 if failed else 0)
