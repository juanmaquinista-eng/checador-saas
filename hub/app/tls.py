"""Local HTTPS certificate: self-signed by default, or one uploaded from the panel."""
from __future__ import annotations

import ipaddress
import socket
from datetime import datetime, timedelta, timezone
from pathlib import Path

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import NameOID

from app.config import data_path, settings

TLS_DIR = "security/tls"


class CertificateError(ValueError):
    pass


def _local_names() -> tuple[list[str], list[str]]:
    names = {"localhost"}
    ips = {"127.0.0.1"}
    import os
    try:
        host = socket.gethostname()
        names.add(host)
        domain = os.environ.get("USERDNSDOMAIN", "")
        if domain:
            names.add(f"{host}.{domain}".lower())
        ips.update(local_ipv4())
    except OSError:
        pass
    return sorted(names), sorted(ips)


def local_ipv4() -> set[str]:
    """Local IPv4 addresses without DNS lookups (UDP connect sends no packets)."""
    ips: set[str] = set()
    for target in ("10.255.255.255", "192.168.255.255", "172.31.255.255"):
        try:
            with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as probe:
                probe.connect((target, 1))
                address = probe.getsockname()[0]
                if not address.startswith(("127.", "0.")):
                    ips.add(address)
        except OSError:
            continue
    return ips


def self_signed_paths() -> tuple[Path, Path]:
    base = data_path(TLS_DIR)
    return base / "caneit-selfsigned.crt", base / "caneit-selfsigned.key"


def ca_paths() -> tuple[Path, Path]:
    base = data_path(TLS_DIR)
    return base / "caneit-ca.crt", base / "caneit-ca.key"


CA_ORG = "CANE-IT Attendance Hub"
PRIVATE_NETWORKS = ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16", "127.0.0.0/8", "100.64.0.0/10", "169.254.0.0/16",
                    "::1/128", "fc00::/7", "fe80::/10")


def _load_ca():
    cert_path, key_path = ca_paths()
    try:
        cert = x509.load_pem_x509_certificate(cert_path.read_bytes())
        key = serialization.load_pem_private_key(key_path.read_bytes(), password=None)
        return cert, key
    except (OSError, ValueError, TypeError):
        return None, None


def _ca_covers(cert: x509.Certificate, names: list[str]) -> bool:
    try:
        nc = cert.extensions.get_extension_for_class(x509.NameConstraints).value
    except x509.ExtensionNotFound:
        return False
    permitted = {str(n.value).lower() for n in (nc.permitted_subtrees or []) if isinstance(n, x509.DNSName)}
    return all(name.lower() in permitted for name in names)


def private_ips(ips: list[str]) -> list[str]:
    nets = [ipaddress.ip_network(n) for n in PRIVATE_NETWORKS]
    return [ip for ip in ips if any(ipaddress.ip_address(ip) in net for net in nets if net.version == ipaddress.ip_address(ip).version)]


def ensure_local_ca(names: list[str] | None = None) -> tuple[x509.Certificate, ec.EllipticCurvePrivateKey]:
    """0.9.1 · A certificate authority of this server only, so staff browsers can trust the panel without warnings.

    It is limited by Name Constraints to this server's names and to private networks, so even its key could not be
    used to impersonate any internet site to the computers that trust it.
    """
    if names is None:
        names, _ = _local_names()
    cert, key = _load_ca()
    if cert is not None and isinstance(key, ec.EllipticCurvePrivateKey) and _ca_covers(cert, names) \
            and cert.not_valid_after_utc - datetime.now(timezone.utc) > timedelta(days=60):
        return cert, key
    key = ec.generate_private_key(ec.SECP256R1())
    import secrets as _secrets
    host = (names[-1] if names else "localhost")[:40]
    subject = x509.Name([
        x509.NameAttribute(NameOID.ORGANIZATION_NAME, CA_ORG),
        x509.NameAttribute(NameOID.COMMON_NAME, f"CANE-IT Attendance Hub CA {host} {_secrets.token_hex(2).upper()}"),
    ])
    now = datetime.now(timezone.utc)
    permitted = [x509.DNSName(n) for n in sorted(set(names) | {"localhost"})] + \
        [x509.IPAddress(ipaddress.ip_network(net)) for net in PRIVATE_NETWORKS]
    cert = (
        x509.CertificateBuilder().subject_name(subject).issuer_name(subject).public_key(key.public_key())
        .serial_number(x509.random_serial_number()).not_valid_before(now - timedelta(minutes=5))
        .not_valid_after(now + timedelta(days=3650))
        .add_extension(x509.BasicConstraints(ca=True, path_length=0), critical=True)
        .add_extension(x509.KeyUsage(digital_signature=False, content_commitment=False, key_encipherment=False,
                                     data_encipherment=False, key_agreement=False, key_cert_sign=True, crl_sign=True,
                                     encipher_only=False, decipher_only=False), critical=True)
        .add_extension(x509.NameConstraints(permitted_subtrees=permitted, excluded_subtrees=None), critical=True)
        .add_extension(x509.SubjectKeyIdentifier.from_public_key(key.public_key()), critical=False)
        .sign(key, hashes.SHA256())
    )
    old_cert, _ = _load_ca()
    cert_path, key_path = ca_paths()
    cert_path.parent.mkdir(parents=True, exist_ok=True)
    if old_cert is not None:
        _untrust_on_this_server(format(old_cert.serial_number, "x"))
    (cert_path.parent / "caneit-ca.serial").write_text(format(cert.serial_number, "x"), encoding="ascii")
    key_path.write_bytes(key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                                           serialization.NoEncryption()))
    cert_path.write_bytes(cert.public_bytes(serialization.Encoding.PEM))
    _trust_on_this_server(cert_path)
    return cert, key


def _trust_on_this_server(cert_path: Path) -> None:
    """Windows: the browser on the server itself trusts the panel too (the service runs as SYSTEM)."""
    try:
        from app import winsvc
        if winsvc.IS_WINDOWS:
            winsvc.run_hidden(["certutil.exe", "-addstore", "-f", "Root", str(cert_path)], timeout=30)
    except Exception:  # noqa: BLE001 - the panel still works; the guide explains how to trust it by hand
        pass


def _untrust_on_this_server(serial_hex: str) -> None:
    try:
        from app import winsvc
        if winsvc.IS_WINDOWS:
            winsvc.run_hidden(["certutil.exe", "-delstore", "Root", serial_hex], timeout=30)
    except Exception:  # noqa: BLE001
        pass


def ensure_self_signed(force: bool = False) -> tuple[Path, Path]:
    """The server's own certificate. Since 0.9.1 it is issued by the server's local CA (same key as before, so phones
    that pinned it keep working); file names stay the same for compatibility."""
    cert_path, key_path = self_signed_paths()
    names, ips = _local_names()
    ca_cert, ca_key = ensure_local_ca(names)
    if cert_path.exists() and key_path.exists() and not force:
        try:
            current = x509.load_pem_x509_certificates(cert_path.read_bytes())[0]
            fresh = current.not_valid_after_utc - datetime.now(timezone.utc) > timedelta(days=30)
            if fresh and current.issuer == ca_cert.subject:
                return cert_path, key_path
        except (ValueError, IndexError):
            pass
    cert_path.parent.mkdir(parents=True, exist_ok=True)
    key = None
    if key_path.exists() and not force:
        # Renewing keeps the same key, so phones that pin this server's public key keep working.
        try:
            loaded = serialization.load_pem_private_key(key_path.read_bytes(), password=None)
            key = loaded if isinstance(loaded, ec.EllipticCurvePrivateKey) else None
        except (ValueError, TypeError):
            key = None
    key = key or ec.generate_private_key(ec.SECP256R1())
    subject = x509.Name([
        x509.NameAttribute(NameOID.ORGANIZATION_NAME, CA_ORG),
        x509.NameAttribute(NameOID.COMMON_NAME, names[-1] if names else "localhost"),
    ])
    now = datetime.now(timezone.utc)
    # Only private addresses: the local CA may not certify public ones (its Name Constraints say so).
    san = [x509.DNSName(n) for n in names] + [x509.IPAddress(ipaddress.ip_address(i)) for i in private_ips(ips)]
    cert = (
        x509.CertificateBuilder().subject_name(subject).issuer_name(ca_cert.subject).public_key(key.public_key())
        .serial_number(x509.random_serial_number()).not_valid_before(now - timedelta(minutes=5))
        .not_valid_after(now + timedelta(days=825))
        .add_extension(x509.SubjectAlternativeName(san), critical=False)
        .add_extension(x509.BasicConstraints(ca=False, path_length=None), critical=True)
        .add_extension(x509.KeyUsage(digital_signature=True, content_commitment=False, key_encipherment=False,
                                     data_encipherment=False, key_agreement=False, key_cert_sign=False, crl_sign=False,
                                     encipher_only=False, decipher_only=False), critical=True)
        .add_extension(x509.ExtendedKeyUsage([x509.oid.ExtendedKeyUsageOID.SERVER_AUTH]), critical=False)
        .add_extension(x509.SubjectKeyIdentifier.from_public_key(key.public_key()), critical=False)
        .add_extension(x509.AuthorityKeyIdentifier.from_issuer_public_key(ca_key.public_key()), critical=False)
        .sign(ca_key, hashes.SHA256())
    )
    key_path.write_bytes(key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                                           serialization.NoEncryption()))
    # Full chain: the server presents its certificate and the local CA.
    cert_path.write_bytes(cert.public_bytes(serialization.Encoding.PEM) + ca_cert.public_bytes(serialization.Encoding.PEM))
    return cert_path, key_path


def active_paths() -> tuple[Path, Path]:
    if settings.tls_cert_file and settings.tls_key_file:
        cert, key = data_path(settings.tls_cert_file), data_path(settings.tls_key_file)
        if cert.exists() and key.exists():
            return cert, key
    return ensure_self_signed()


def spki_pin(cert_path: Path | None = None) -> str:
    """Base64 SHA-256 of the certificate's public key (SubjectPublicKeyInfo), the value the app pins."""
    import base64
    import hashlib
    path = cert_path or active_paths()[0]
    cert = x509.load_pem_x509_certificates(path.read_bytes())[0]
    spki = cert.public_key().public_bytes(serialization.Encoding.DER, serialization.PublicFormat.SubjectPublicKeyInfo)
    return base64.b64encode(hashlib.sha256(spki).digest()).decode("ascii")


def active_is_self_signed() -> bool:
    """True when phones can't validate the certificate on their own (self-signed or issued by the local CA), so
    the activation QR carries the pin."""
    try:
        cert = x509.load_pem_x509_certificates(active_paths()[0].read_bytes())[0]
    except (OSError, ValueError):
        return True
    if cert.subject == cert.issuer:
        return True
    ca_cert, _ = _load_ca()
    return ca_cert is not None and cert.issuer == ca_cert.subject


def describe(cert_path: Path) -> dict:
    cert = x509.load_pem_x509_certificate(cert_path.read_bytes())
    try:
        san = cert.extensions.get_extension_for_class(x509.SubjectAlternativeName).value
        names = [str(v) for v in san.get_values_for_type(x509.DNSName)] + [str(v) for v in san.get_values_for_type(x509.IPAddress)]
    except x509.ExtensionNotFound:
        names = []
    return {
        "subject": cert.subject.rfc4514_string(),
        "issuer": cert.issuer.rfc4514_string(),
        "self_signed": cert.subject == cert.issuer,
        "local_ca": bool((_load_ca()[0] is not None) and cert.issuer == _load_ca()[0].subject),
        "not_after": cert.not_valid_after_utc.isoformat(),
        "names": names,
        "fingerprint_sha256": cert.fingerprint(hashes.SHA256()).hex(":").upper(),
    }


def install_custom(cert_pem: bytes, key_pem: bytes) -> tuple[str, str]:
    """Validate an uploaded PEM certificate (with chain) and key; store them in the data folder."""
    try:
        chain = x509.load_pem_x509_certificates(cert_pem)
    except ValueError as exc:
        raise CertificateError("El certificado no está en formato PEM.") from exc
    try:
        key = serialization.load_pem_private_key(key_pem, password=None)
    except (ValueError, TypeError) as exc:
        raise CertificateError("La llave privada no es PEM o está protegida con contraseña.") from exc
    leaf = chain[0]
    leaf_pub = leaf.public_key().public_bytes(serialization.Encoding.DER, serialization.PublicFormat.SubjectPublicKeyInfo)
    key_pub = key.public_key().public_bytes(serialization.Encoding.DER, serialization.PublicFormat.SubjectPublicKeyInfo)
    if leaf_pub != key_pub:
        raise CertificateError("La llave privada no corresponde al certificado.")
    if leaf.not_valid_after_utc <= datetime.now(timezone.utc):
        raise CertificateError("El certificado ya venció.")
    base = data_path(TLS_DIR)
    base.mkdir(parents=True, exist_ok=True)
    (base / "custom.crt").write_bytes(cert_pem)
    (base / "custom.key").write_bytes(key_pem)
    return f"{TLS_DIR}/custom.crt", f"{TLS_DIR}/custom.key"
