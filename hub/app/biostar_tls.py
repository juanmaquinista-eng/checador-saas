"""0.7.3: trusting BioStar X's own certificate without turning verification off, and clear connection errors.

BioStar X installs with a self-signed certificate. Instead of disabling TLS verification (forbidden in
production), the administrator reviews the certificate's SHA-256 fingerprint and trusts that exact
certificate. From then on CANE-IT accepts that certificate and no other: a different certificate at the
same address (renewal or interception) is refused until someone reviews it again.
"""
from __future__ import annotations

import hashlib
import socket
import ssl
from datetime import timezone
from urllib.parse import urlsplit

from cryptography import x509
from cryptography.x509.oid import NameOID


def _endpoint(base_url: str) -> tuple[str, int]:
    parts = urlsplit(base_url.strip())
    if parts.scheme.lower() != "https" or not parts.hostname:
        raise ValueError("La dirección debe utilizar HTTPS, por ejemplo https://127.0.0.1.")
    return parts.hostname, parts.port or 443


def fingerprint(der: bytes) -> str:
    digest = hashlib.sha256(der).hexdigest().upper()
    return ":".join(digest[i:i + 2] for i in range(0, len(digest), 2))


def pem_fingerprint(pem: str) -> str:
    return fingerprint(ssl.PEM_cert_to_DER_cert(pem))


def _name(name: x509.Name) -> str:
    cn = name.get_attributes_for_oid(NameOID.COMMON_NAME)
    if cn:
        return str(cn[0].value)
    return name.rfc4514_string() or "(sin nombre)"


def _system_trusts(host: str, port: int, timeout: float) -> bool:
    try:
        with socket.create_connection((host, port), timeout=timeout) as raw:
            with ssl.create_default_context().wrap_socket(raw, server_hostname=host):
                return True
    except (OSError, ssl.SSLError):
        return False


def fetch_certificate(base_url: str, timeout: float = 8.0) -> dict:
    """Read the certificate BioStar X presents (without trusting it) so a person can review it."""
    host, port = _endpoint(base_url)
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    context.check_hostname = False
    context.verify_mode = ssl.CERT_NONE  # reading only: nothing is sent and nothing is trusted here
    _allow_legacy_certificate(context)
    try:
        with socket.create_connection((host, port), timeout=timeout) as raw:
            with context.wrap_socket(raw, server_hostname=host) as tls:
                der = tls.getpeercert(binary_form=True)
    except Exception as exc:  # noqa: BLE001
        raise ConnectionError(describe_error(exc, base_url, timeout)) from exc
    if not der:
        raise ConnectionError("BioStar X no presentó un certificado.")
    cert = x509.load_der_x509_certificate(der)
    try:
        names = cert.extensions.get_extension_for_class(x509.SubjectAlternativeName).value
        alt = [str(v) for v in names.get_values_for_type(x509.DNSName)] + [str(v) for v in names.get_values_for_type(x509.IPAddress)]
    except x509.ExtensionNotFound:
        alt = []
    not_after = cert.not_valid_after_utc if hasattr(cert, "not_valid_after_utc") else cert.not_valid_after.replace(tzinfo=timezone.utc)
    not_before = cert.not_valid_before_utc if hasattr(cert, "not_valid_before_utc") else cert.not_valid_before.replace(tzinfo=timezone.utc)
    from datetime import datetime
    now = datetime.now(timezone.utc)
    return {
        "host": host,
        "port": port,
        "sha256": fingerprint(der),
        "subject": _name(cert.subject),
        "issuer": _name(cert.issuer),
        "self_signed": cert.issuer == cert.subject,
        "names": alt,
        "valid_from": not_before.isoformat(),
        "valid_until": not_after.isoformat(),
        "expired": now > not_after,
        "not_yet_valid": now < not_before,
        "system_trusted": _system_trusts(host, port, timeout),
        "pem": ssl.DER_cert_to_PEM_cert(der),
    }


class PinnedCertificateMismatch(ssl.SSLError):
    """BioStar X presented a certificate other than the one an administrator approved."""


def _check_pin(der: bytes | None, expected: str) -> None:
    if not der or fingerprint(der) != expected:
        raise PinnedCertificateMismatch(f"certificado distinto al aprobado ({fingerprint(der) if der else 'sin certificado'})")


class _PinnedSSLObject(ssl.SSLObject):
    """Used by the async client (httpx/anyio): the handshake only completes if the exact approved certificate was presented."""

    def do_handshake(self):
        super().do_handshake()
        _check_pin(self.getpeercert(binary_form=True), self.context.caneit_pin)


class _PinnedSSLSocket(ssl.SSLSocket):
    def do_handshake(self, *args, **kwargs):
        super().do_handshake(*args, **kwargs)
        _check_pin(self.getpeercert(binary_form=True), self.context.caneit_pin)


class _PinnedContext(ssl.SSLContext):
    sslobject_class = _PinnedSSLObject
    sslsocket_class = _PinnedSSLSocket
    caneit_pin = ""


def pinned_context(pem: str) -> ssl.SSLContext:
    """Accept exactly this certificate, compared byte for byte (SHA-256) right after the TLS handshake and
    before anything (user name, password) is sent.

    0.7.4: the check no longer relies on OpenSSL's chain rules. Factory certificates of on-premise products
    often break them (strict X.509 checks, key usage, CA flags, expiry), so a certificate the administrator
    approved was still refused. Pinning the exact bytes is stricter than any CA: no other certificate passes.
    """
    context = _PinnedContext(ssl.PROTOCOL_TLS_CLIENT)
    context.check_hostname = False
    context.verify_mode = ssl.CERT_NONE  # verification is the exact fingerprint comparison in the handshake
    context.minimum_version = ssl.TLSVersion.TLSv1_2
    context.caneit_pin = pem_fingerprint(pem)
    _allow_legacy_certificate(context)
    return context


def _allow_legacy_certificate(context: ssl.SSLContext) -> None:
    """Factory certificates of on-premise products are sometimes RSA-1024 or SHA-1. The exact certificate
    is pinned, so accepting its older algorithm does not open the door to any other certificate."""
    try:
        context.set_ciphers("DEFAULT:@SECLEVEL=1")
    except ssl.SSLError:
        pass


def _chain(exc: BaseException):
    seen = set()
    while exc is not None and id(exc) not in seen:
        seen.add(id(exc))
        yield exc
        for arg in getattr(exc, "args", ()):
            if isinstance(arg, BaseException):
                yield arg
        exc = exc.__cause__ or exc.__context__


def describe_error(exc: BaseException, base_url: str, timeout: float | None = None) -> str:
    """Turn a connection failure into a message a person can act on."""
    try:
        host, port = _endpoint(base_url)
        where = f"{host}:{port}"
    except ValueError:
        where = base_url
    text = " ".join(str(e) for e in _chain(exc)).lower()
    for e in _chain(exc):
        if isinstance(e, PinnedCertificateMismatch) or "distinto al aprobado" in text:
            return (f"El certificado que presenta BioStar X en {where} no es el que se aprobó (BioStar X lo cambió o la "
                    "dirección apunta a otro servidor). Usa «Ver certificado» para revisarlo y aprobarlo de nuevo.")
        if isinstance(e, ssl.SSLCertVerificationError) or "certificate verify failed" in text:
            reason = (getattr(e, "verify_message", "") or text).lower()
            if "too weak" in reason or "too small" in reason:
                return (f"El certificado de BioStar X en {where} usa un cifrado demasiado antiguo. Genera uno nuevo en "
                        "BioStar X (RSA de 2048 bits o más) y vuelve a aprobarlo.")
            if "expired" in reason:
                return (f"El certificado de BioStar X en {where} está vencido. Renuévalo en BioStar X o revisa la fecha "
                        "y hora de este servidor.")
            detail = getattr(e, "verify_message", "") or ""
            return (f"El certificado de BioStar X en {where} no es de confianza para CANE-IT (es el certificado de fábrica "
                    "o uno autofirmado). Usa «Ver certificado» para revisarlo y confiar en él."
                    + (f" Detalle técnico: {detail}." if detail else ""))
        if isinstance(e, ConnectionRefusedError) or "connection refused" in text or "10061" in text:
            return (f"Nadie responde en {where}. Revisa el puerto (el «Public Access Port» de BioStar X, normalmente 443) "
                    "y que los servicios de BioStar X estén iniciados.")
        if isinstance(e, socket.gaierror) or "name or service not known" in text or "getaddrinfo" in text or "11001" in text:
            return f"No se encontró el equipo «{where.split(':')[0]}». Revisa la dirección o usa la IP del servidor de BioStar X."
        if isinstance(e, (TimeoutError, socket.timeout)) or "timed out" in text or "timeout" in type(e).__name__.lower():
            return (f"BioStar X no respondió en {where} en {int(timeout or 0) or 'el tiempo'} s. Revisa la dirección, "
                    "el firewall y que BioStar X esté iniciado.")
        if isinstance(e, ssl.SSLError) and ("wrong version" in text or "record layer" in text or "http_request" in text):
            return f"En {where} responde un servicio sin HTTPS. Revisa el puerto: BioStar X publica su API por HTTPS."
    return f"No se pudo conectar con BioStar X en {where}: {type(exc).__name__}."
