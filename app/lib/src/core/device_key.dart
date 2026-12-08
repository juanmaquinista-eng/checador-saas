/// 1.1.0 · The phone's hardware key (Android Keystore / iOS Secure Enclave).
///
/// The private key never leaves the phone and the system only lets it sign right after huella, rostro or the
/// phone's PIN. The Hub keeps the public key and checks the signature of every punch, so a modified app can no
/// longer just "say" that the owner confirmed it. Native code: MainActivity.kt (Android), AppDelegate.swift (iOS).
library;

import 'package:flutter/services.dart';

const _channel = MethodChannel('mx.caneit.asistencia/device_key');

class DeviceKey {
  const DeviceKey(this.publicKey, this.kind);
  final String publicKey; // base64 SubjectPublicKeyInfo
  final String kind; // android-keystore | android-strongbox | ios-secure-enclave
}

class DeviceKeyException implements Exception {
  const DeviceKeyException(this.code, [this.detail]);

  /// NO_LOCK, NO_KEY, CANCELLED, LOCKOUT, NEEDS_PIN, FAILED, UNSUPPORTED
  final String code;
  final String? detail;
  bool get cancelled => code == 'CANCELLED';

  String get message => switch (code) {
        'NO_LOCK' => 'Tu teléfono no tiene bloqueo de pantalla. Configura huella, rostro o un PIN en Ajustes del teléfono para poder checar.',
        'LOCKOUT' => 'Demasiados intentos con la huella o el rostro. Desbloquea el teléfono con tu PIN e inténtalo de nuevo.',
        'NEEDS_PIN' => 'Este teléfono necesita tu PIN, patrón o huella (el reconocimiento facial no basta). Inténtalo de nuevo.',
        'NO_KEY' => 'Falta la llave de este teléfono. Pide a tu administrador un código de activación nuevo.',
        'CANCELLED' => 'Cancelaste la confirmación.',
        _ => 'No se pudo confirmar tu identidad${detail == null ? '' : ': $detail'}.',
      };

  @override
  String toString() => message;
}

class SignedPunch {
  const SignedPunch(this.signature, this.method);
  final String signature; // base64 DER ECDSA P-256 / SHA-256
  final String method; // biometric | device_credential
}

/// What the Hub verifies (same text as app/device_keys.py → punch_message).
String punchMessage(int sessionId, String idempotencyKey, String punchType, double latitude, double longitude) =>
    ['caneit-punch-v1', '$sessionId', idempotencyKey, punchType, latitude.toStringAsFixed(6), longitude.toStringAsFixed(6)]
        .join('\n');

/// 1.2.0 (Hub 0.9.3): v1 + the SHA-256 (lowercase hex) of the evidence selfie, empty without photo
/// (same text as app/device_keys.py → punch_message_v2).
String punchMessageV2(int sessionId, String idempotencyKey, String punchType, double latitude, double longitude,
        String? photoSha256) =>
    ['caneit-punch-v2', '$sessionId', idempotencyKey, punchType, latitude.toStringAsFixed(6), longitude.toStringAsFixed(6),
     (photoSha256 ?? '').toLowerCase()].join('\n');

Map<String, dynamic> _map(Object? raw) => raw is Map ? Map<String, dynamic>.from(raw) : const {};

/// Creates the key if needed (fresh: always a new one, used at activation) and returns its public half.
Future<DeviceKey> devicePublicKey({bool fresh = false}) async {
  try {
    final r = _map(await _channel.invokeMethod('publicKey', {'fresh': fresh}));
    if (r['error'] != null) throw DeviceKeyException('${r['error']}', r['message'] as String?);
    return DeviceKey(r['key'] as String, r['kind'] as String);
  } on MissingPluginException {
    throw const DeviceKeyException('UNSUPPORTED');
  } on PlatformException catch (e) {
    throw DeviceKeyException('FAILED', e.message);
  }
}

/// Shows the system prompt (huella, rostro o PIN) and signs [message] with the phone's key.
Future<SignedPunch> signWithDeviceKey(String message, {required String title, String? subtitle}) async {
  try {
    final r = _map(await _channel.invokeMethod('sign', {'message': message, 'title': title, 'subtitle': subtitle}));
    if (r['error'] != null) throw DeviceKeyException('${r['error']}', r['message'] as String?);
    return SignedPunch(r['signature'] as String, r['method'] as String? ?? 'biometric');
  } on MissingPluginException {
    throw const DeviceKeyException('UNSUPPORTED');
  } on PlatformException catch (e) {
    throw DeviceKeyException('FAILED', e.message);
  }
}
