"""0.8.0: perpetual, offline licenses tied to the hardware ID. No online validation at all."""
import struct
import sys
import uuid
from pathlib import Path
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient

from app import hardware_id, license_key, licensing, main
from app.db import SessionLocal
from app.license_codec import LICENSE_PREFIX, LicenseFormatError, generate_keypair, load_private_key, sign_token
from app.models import AppUser, LicenseState, Role
from app.security import hash_password

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from license_tool import build_license  # noqa: E402

PRIVATE, PUBLIC = generate_keypair()
SERVER_A = {"system_uuid": "4C4C4544-0042-3610-8052-B4C04F4E3732", "board_serial": "/7B6RN32/CNWS20016J00CF/",
            "system_serial": "7B6RN32", "cpu_id": "BFEBFBFF000906EA", "machine_guid": "3f1c2a9e-1d2b-4c5e-9f00-112233445566",
            "macs": ["D4:81:D7:12:34:56"]}
SERVER_B = {"system_uuid": "1D2E3F40-5566-7788-99AA-BBCCDDEEFF00", "board_serial": "PF2MXC9A", "system_serial": "MXL1234ABC",
            "cpu_id": "BFEBFBFF000A0671", "machine_guid": "aa11bb22-cc33-dd44-ee55-ff6677889900", "macs": ["3C:52:82:AB:CD:EF"]}


def use_machine(monkeypatch, raw):
    monkeypatch.setattr(hardware_id, "_CACHE", hardware_id.from_raw(raw))


@pytest.fixture()
def vendor(monkeypatch):
    monkeypatch.setattr(license_key, "VENDOR_PUBLIC_KEY_B64", PUBLIC)
    use_machine(monkeypatch, SERVER_A)
    with SessionLocal() as db:
        row = licensing.get_state(db)
        row.license_text = None
        db.commit()
    yield
    with SessionLocal() as db:
        row = db.query(LicenseState).first()
        row.license_text = None
        db.commit()


def issue(request_code: str, blocks=3, **kw) -> str:
    request = licensing.decode_code(licensing.REQUEST_PREFIX, request_code)
    payload = build_license(request, blocks=blocks, customer=kw.get("customer", "Industrias del Norte"),
                            license_id=kw.get("license_id"), sequence=kw.get("sequence"))
    return sign_token(LICENSE_PREFIX, payload, load_private_key(PRIVATE))


# ------------------------------------------------------------------ hardware ID
def test_id_is_computed_from_hardware_and_readable():
    a = hardware_id.from_raw(SERVER_A)
    assert a.installation_id == hardware_id.from_raw(dict(SERVER_A)).installation_id  # stable: reinstalling gives the same ID
    assert a.installation_id != hardware_id.from_raw(SERVER_B).installation_id
    parts = a.installation_id.split("-")
    assert parts[0] == "CANE" and len(parts) == 5 and all(len(p) == 4 for p in parts[1:])
    assert not set("01") & set(a.installation_id.replace("CANE-", ""))


def test_placeholder_values_are_ignored():
    junk = {"system_uuid": "03000200-0400-0500-0006-000700080009", "board_serial": "To be filled by O.E.M.",
            "system_serial": "Default string", "cpu_id": "0000000000000000", "machine_guid": "", "macs": []}
    fp = hardware_id.from_raw(junk)
    assert fp.anchor == "" and fp.known_support() == 0
    assert hardware_id.clean("System Serial Number") == "" and hardware_id.clean("PF2MXC9A") == "PF2MXC9A"


def test_minor_changes_keep_the_machine_but_a_new_motherboard_does_not():
    licensed = hardware_id.from_raw(SERVER_A)
    new_nic = hardware_id.from_raw({**SERVER_A, "macs": ["00:1B:21:99:88:77"], "machine_guid": "new-windows-install-0001"})
    assert hardware_id.matches(licensed, new_nic)
    new_board = hardware_id.from_raw({**SERVER_A, "system_uuid": "11111111-2222-3333-4444-555555555555", "board_serial": "NEWBOARD01"})
    assert not hardware_id.matches(licensed, new_board)
    # A generic board without readable anchor: 3 of 4 support components must match.
    generic = {**SERVER_A, "system_uuid": "", "board_serial": ""}
    lic = hardware_id.from_raw(generic)
    assert hardware_id.matches(lic, hardware_id.from_raw({**generic, "macs": ["00:1B:21:99:88:77"]}))
    assert not hardware_id.matches(lic, hardware_id.from_raw({**generic, "macs": ["00:1B:21:99:88:77"], "cpu_id": "BFEBFBFF000A0671"}))


def test_smbios_parser_reads_uuid_board_serial_and_cpu():
    def structure(stype, formatted: bytes, strings: list[str]) -> bytes:
        body = bytes([stype, 4 + len(formatted)]) + b"\x01\x00" + formatted
        return body + b"".join(s.encode() + b"\x00" for s in strings) + (b"\x00" if strings else b"\x00\x00")
    u = uuid.UUID("4C4C4544-0042-3610-8052-B4C04F4E3732")
    t1 = structure(1, b"\x01\x02\x00\x03" + u.bytes_le + b"\x06\x00\x00", ["Dell Inc.", "PowerEdge", "7B6RN32"])
    t2 = structure(2, b"\x01\x02\x00\x03", ["Dell Inc.", "0H4R3F", "/7B6RN32/CNWS20016J00CF/"])
    t4 = structure(4, b"\x01\x03\x02\x00" + bytes.fromhex("EA060900FFFBEBBF"), ["CPU1", "Intel"])
    raw = hardware_id._parse_smbios(t1 + t2 + t4 + bytes([127, 4, 0, 0, 0, 0]))
    assert raw["system_uuid"] == str(u).lower() and raw["system_serial"] == "7B6RN32"
    assert raw["board_serial"] == "/7B6RN32/CNWS20016J00CF/" and raw["cpu_id"] == "EA060900FFFBEBBF"


# ------------------------------------------------------------------ request → license → install
def test_request_code_carries_only_hashes(vendor):
    with SessionLocal() as db:
        r = licensing.request_code(db, "alta")
    assert r["code"].startswith("CANEIT-REQ-1.") and r["installation_id"] == hardware_id.from_raw(SERVER_A).installation_id
    decoded = licensing.decode_code(licensing.REQUEST_PREFIX, r["code"])
    text = str(decoded)
    for secret in ("7B6RN32", "BFEBFBFF000906EA", "D4:81:D7", "3f1c2a9e"):
        assert secret not in text
    with pytest.raises(LicenseFormatError, match="copiado"):
        licensing.decode_code(licensing.REQUEST_PREFIX, r["code"][:-3] + "AAA")


def test_perpetual_license_installs_on_its_machine_only(vendor, monkeypatch):
    with SessionLocal() as db:
        lic = issue(licensing.request_code(db)["code"], blocks=3)
        status = licensing.install_license(db, lic, actor_id=None)
        assert status.state == "active" and status.seats_allowed == 60 and status.punching_allowed
        assert "vitalicia" in status.message.lower() and status.as_dict()["perpetual"] is True
    # Same machine after reinstalling CANE-IT or changing the network card: still valid.
    use_machine(monkeypatch, {**SERVER_A, "macs": ["00:1B:21:99:88:77"]})
    with SessionLocal() as db:
        assert licensing.evaluate(db).state == "active"
    # The full backup restored on another server: the license does not travel with it.
    use_machine(monkeypatch, SERVER_B)
    with SessionLocal() as db:
        status = licensing.evaluate(db)
        assert status.state == "other_machine" and status.punching_allowed is False
        assert status.installation_id in status.message and status.licensed_installation_id in status.message
        with pytest.raises(licensing.LicenseLimitError):
            licensing.ensure_seat_available(db)
        with pytest.raises(LicenseFormatError, match="es para el equipo"):
            licensing.install_license(db, lic, actor_id=None)


def test_forged_old_format_and_older_versions_are_refused(vendor):
    with SessionLocal() as db:
        code = licensing.request_code(db)["code"]
        lic = issue(code, blocks=2, license_id="CIT-2026-0001")
        head, body, sig = lic.split(".")
        with pytest.raises(LicenseFormatError):
            licensing.install_license(db, ".".join([head, body[:-2] + ("AA" if body[-2:] != "AA" else "BB"), sig]), actor_id=None)
        with pytest.raises(LicenseFormatError, match="formato anterior"):
            licensing.install_license(db, "CANEIT-LIC-1.abc.def", actor_id=None)
        other_key, _ = generate_keypair()
        payload = build_license(licensing.decode_code(licensing.REQUEST_PREFIX, code), blocks=50, customer="x", license_id=None, sequence=None)
        with pytest.raises(LicenseFormatError, match="firma"):
            licensing.install_license(db, sign_token(LICENSE_PREFIX, payload, load_private_key(other_key)), actor_id=None)
        assert licensing.install_license(db, issue(code, blocks=4, license_id="CIT-2026-0001", sequence=2), actor_id=None).blocks == 4
        with pytest.raises(LicenseFormatError, match="versión anterior"):
            licensing.install_license(db, lic, actor_id=None)


def test_more_blocks_request_keeps_the_license_number(vendor):
    with SessionLocal() as db:
        licensing.install_license(db, issue(licensing.request_code(db)["code"], blocks=1, license_id="CIT-2026-0002"), actor_id=None)
        req = licensing.decode_code(licensing.REQUEST_PREFIX, licensing.request_code(db, "bloques")["code"])
        assert req["reason"] == "bloques" and req["license_id"] == "CIT-2026-0002" and req["blocks"] == 1 and req["sequence"] == 1
        assert licensing.install_license(db, issue(licensing.request_code(db, "bloques")["code"], blocks=2), actor_id=None).seats_allowed == 40


# ------------------------------------------------------------------ recover / release
def test_release_and_recover_on_a_new_machine(vendor, monkeypatch):
    with SessionLocal() as db:
        lic = issue(licensing.request_code(db)["code"], blocks=2, license_id="CIT-2026-0003")
        licensing.install_license(db, lic, actor_id=None)
        release = licensing.release_license(db, actor_id=None)
        assert release["code"].startswith("CANEIT-BAJA-1.") and licensing.evaluate(db).state == "demo"
        with pytest.raises(LicenseFormatError):
            licensing.release_license(db, actor_id=None)
    # New server, fresh install: the customer kept the old license file and the release code.
    use_machine(monkeypatch, SERVER_B)
    with SessionLocal() as db:
        with pytest.raises(LicenseFormatError, match="número"):
            licensing.request_code(db, "recuperar")
        r = licensing.request_code(db, "recuperar", previous_license_text=lic, release_code=release["code"])
        req = licensing.decode_code(licensing.REQUEST_PREFIX, r["code"])
        assert req["license_id"] == "CIT-2026-0003" and req["from_installation_id"] == hardware_id.from_raw(SERVER_A).installation_id
        assert req["release"]["license_id"] == "CIT-2026-0003" and r["with_release"]
        # A release code from another license is refused.
        other = licensing._encode(licensing.RELEASE_PREFIX, {"license_id": "CIT-OTRA"})
        with pytest.raises(LicenseFormatError, match="otra licencia"):
            licensing.request_code(db, "recuperar", previous_license_text=lic, release_code=other)
        new = issue(r["code"], blocks=2)
        status = licensing.install_license(db, new, actor_id=None)
        assert status.state == "active" and status.license_id == "CIT-2026-0003" and status.sequence == 2


def test_recover_from_a_restored_backup_uses_the_installed_license(vendor, monkeypatch):
    with SessionLocal() as db:
        licensing.install_license(db, issue(licensing.request_code(db)["code"], license_id="CIT-2026-0004"), actor_id=None)
    use_machine(monkeypatch, SERVER_B)  # restored on another server: no file, no number needed
    with SessionLocal() as db:
        req = licensing.decode_code(licensing.REQUEST_PREFIX, licensing.request_code(db, "recuperar")["code"])
        assert req["license_id"] == "CIT-2026-0004" and req["from_installation_id"] == hardware_id.from_raw(SERVER_A).installation_id
        assert "release" not in req


def test_license_endpoints(vendor, monkeypatch):
    monkeypatch.setattr(licensing, "DEMO_SEATS", 10_000)
    name = f"jefa{uuid4().hex[:6]}"
    with SessionLocal() as db:
        db.add(AppUser(username=name, full_name="Administradora", password_hash=hash_password("Admin-Seguro-2026!"), role=Role.ADMIN, active=True))
        db.commit()
    with TestClient(main.app) as client:
        h = {"Authorization": "Bearer " + client.post("/api/auth/login", json={"username": name, "password": "Admin-Seguro-2026!"}).json()["access_token"]}
        r = client.post("/api/admin/license/request", headers=h, json={"reason": "alta"}).json()
        assert r["filename"].endswith(".txt") and r["installation_id"].startswith("CANE-")
        assert client.post("/api/admin/license/request", headers=h, json={"reason": "recuperar"}).status_code == 422
        ok = client.put("/api/admin/license", headers=h, json={"license_text": issue(r["code"], blocks=5)})
        assert ok.status_code == 200 and ok.json()["seats_allowed"] == 100
        assert client.post("/api/admin/license/check", headers=h).status_code in (404, 405)  # no online validation anymore
        rel = client.post("/api/admin/license/release", headers=h)
        assert rel.status_code == 200 and client.get("/api/admin/license", headers=h).json()["state"] == "demo"
        assert client.get("/api/setup/status").json()["installation_id"] == r["installation_id"]


def test_no_online_license_code_remains():
    root = Path(__file__).resolve().parents[1]
    assert not (root / "license_server").exists()
    source = (root / "app" / "licensing.py").read_text(encoding="utf-8") + (root / "app" / "main.py").read_text(encoding="utf-8")
    assert "check_online" not in source and "validation_url" not in source and "httpx" not in (root / "app" / "licensing.py").read_text(encoding="utf-8")
