"""0.9.2 · Punches signed by a key that lives inside the phone and only works after huella, rostro or PIN.

0.9.0 trusted a word sent by the app ("biometric"). A modified app could send it without asking anybody. Since 0.9.2
app 1.1.0 creates, at activation, an EC P-256 key pair in the phone's secure hardware (Android Keystore / iOS Secure
Enclave). The private key never leaves the phone and the system only lets it sign right after the person unlocks it
with huella, rostro or the phone PIN. The Hub stores the public key with the phone session and checks the signature of
every punch before processing it.

What it proves: the punch was approved on the activated phone by someone who could unlock it. What it can't prove
on a rooted phone with a compromised system: that is the domain of device attestation (Play Integrity / App Attest),
planned for store distribution.
"""
from __future__ import annotations

import base64
import binascii

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec

KEY_KINDS = ("android-keystore", "android-strongbox", "ios-secure-enclave")
SIGNATURE_PREFIX = "caneit-punch-v1"
# 0.9.3 (app 1.2.0): the same text plus the SHA-256 (hex) of the evidence selfie, empty when there is no photo.
SIGNATURE_PREFIX_V2 = "caneit-punch-v2"


class DeviceKeyError(ValueError):
    pass


def normalize_public_key(raw: str) -> str:
    """Accepts a base64 SubjectPublicKeyInfo (DER). Only EC P-256, the curve both phone platforms keep in hardware."""
    try:
        der = base64.b64decode((raw or "").strip(), validate=True)
        key = serialization.load_der_public_key(der)
    except (binascii.Error, ValueError) as exc:
        raise DeviceKeyError("La llave del teléfono no es válida.") from exc
    if not isinstance(key, ec.EllipticCurvePublicKey) or not isinstance(key.curve, ec.SECP256R1):
        raise DeviceKeyError("La llave del teléfono debe ser EC P-256.")
    return base64.b64encode(key.public_bytes(serialization.Encoding.DER,
                                             serialization.PublicFormat.SubjectPublicKeyInfo)).decode("ascii")


def punch_message(session_id: int, idempotency_key: str, punch_type: str, latitude: float, longitude: float) -> bytes:
    """Exactly what the app signs (the app builds the same text; coordinates with 6 decimals)."""
    return "\n".join([SIGNATURE_PREFIX, str(session_id), idempotency_key, punch_type,
                      f"{latitude:.6f}", f"{longitude:.6f}"]).encode("utf-8")


def punch_message_v2(session_id: int, idempotency_key: str, punch_type: str, latitude: float, longitude: float,
                     photo_sha256: str | None) -> bytes:
    """0.9.3: v1 + the photo's SHA-256 in lowercase hex ("" without photo). Changing the photo breaks the signature."""
    return "\n".join([SIGNATURE_PREFIX_V2, str(session_id), idempotency_key, punch_type,
                      f"{latitude:.6f}", f"{longitude:.6f}", (photo_sha256 or "").lower()]).encode("utf-8")


def verify(public_key_b64: str, message: bytes, signature_b64: str | None) -> bool:
    if not public_key_b64 or not signature_b64:
        return False
    try:
        key = serialization.load_der_public_key(base64.b64decode(public_key_b64))
        signature = base64.b64decode(signature_b64.strip(), validate=True)
        key.verify(signature, message, ec.ECDSA(hashes.SHA256()))  # type: ignore[union-attr]
        return True
    except (InvalidSignature, binascii.Error, ValueError, TypeError):
        return False
