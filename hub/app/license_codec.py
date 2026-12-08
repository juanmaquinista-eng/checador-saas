"""Signed-token format for CANE-IT licenses (verified offline by every installation).

Format: ``<PREFIX>.<base64url(json payload)>.<base64url(ed25519 signature)>``.
The signature covers ``<PREFIX>.<payload part>``. The vendor's «Emisor de licencias» page produces the
same format with WebCrypto, and ``scripts/license_tool.py`` with this module.
"""
from __future__ import annotations

import base64
import json
from typing import Any

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey, Ed25519PublicKey

LICENSE_PREFIX = "CANEIT-LIC-2"  # 0.8.0: perpetual, offline, tied to the hardware ID
SEATS_PER_BLOCK = 20


class LicenseFormatError(ValueError):
    pass


def _b64e(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii")


def _b64d(text: str) -> bytes:
    try:
        return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))
    except (ValueError, TypeError) as exc:
        raise LicenseFormatError("Codificación base64 no válida.") from exc


def generate_keypair() -> tuple[str, str]:
    """Return (private_key_b64, public_key_b64) as raw 32-byte keys."""
    from cryptography.hazmat.primitives import serialization
    private = Ed25519PrivateKey.generate()
    priv = private.private_bytes(serialization.Encoding.Raw, serialization.PrivateFormat.Raw, serialization.NoEncryption())
    pub = private.public_key().public_bytes(serialization.Encoding.Raw, serialization.PublicFormat.Raw)
    return base64.b64encode(priv).decode("ascii"), base64.b64encode(pub).decode("ascii")


def load_private_key(b64: str) -> Ed25519PrivateKey:
    try:
        return Ed25519PrivateKey.from_private_bytes(base64.b64decode(b64.strip(), validate=True))
    except Exception as exc:
        raise LicenseFormatError("La clave privada de licencias no es válida.") from exc


def load_public_key(b64: str) -> Ed25519PublicKey:
    try:
        return Ed25519PublicKey.from_public_bytes(base64.b64decode(b64.strip(), validate=True))
    except Exception as exc:
        raise LicenseFormatError("La clave pública de licencias no es válida.") from exc


def sign_token(prefix: str, payload: dict[str, Any], private_key: Ed25519PrivateKey) -> str:
    body = _b64e(json.dumps(payload, separators=(",", ":"), sort_keys=True, ensure_ascii=False).encode("utf-8"))
    signed = f"{prefix}.{body}"
    return f"{signed}.{_b64e(private_key.sign(signed.encode('ascii')))}"


def verify_token(prefix: str, token: str, public_key: Ed25519PublicKey) -> dict[str, Any]:
    token = "".join((token or "").split())  # tolerate line breaks from copy/paste
    parts = token.split(".")
    if len(parts) != 3 or parts[0] != prefix:
        raise LicenseFormatError("El texto no tiene el formato de licencia de CANE-IT.")
    signed = f"{parts[0]}.{parts[1]}"
    try:
        public_key.verify(_b64d(parts[2]), signed.encode("ascii"))
    except InvalidSignature as exc:
        from cryptography.hazmat.primitives import serialization
        raw = public_key.public_bytes(serialization.Encoding.Raw, serialization.PublicFormat.Raw)
        start = base64.b64encode(raw).decode("ascii")[:8]
        raise LicenseFormatError(
            "La firma de la licencia no es válida para este instalador. Se firmó con una llave distinta a la que "
            f"reconoce esta instalación (su llave pública empieza con «{start}…»; compárala con la del Emisor), "
            "o el archivo se modificó después de firmarse.") from exc
    try:
        payload = json.loads(_b64d(parts[1]).decode("utf-8"))
    except (ValueError, UnicodeDecodeError) as exc:
        raise LicenseFormatError("El contenido de la licencia está dañado.") from exc
    if not isinstance(payload, dict):
        raise LicenseFormatError("El contenido de la licencia está dañado.")
    return payload
