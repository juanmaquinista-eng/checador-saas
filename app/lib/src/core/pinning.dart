/// Certificate pinning for servers that use their own (self-signed) certificate.
///
/// The pin is the Base64 SHA-256 of the certificate's SubjectPublicKeyInfo, the same value the Hub computes
/// (`tls.spki_pin`). When a server has a pin, the app trusts that public key and nothing else: no certificate
/// authority, no other server. Without a pin the normal system validation applies (Cloudflare, public CAs).
library;

import 'dart:convert';
import 'dart:io';
import 'dart:typed_data';

import 'package:crypto/crypto.dart';

class _Tlv {
  _Tlv(this.tag, this.start, this.contentStart, this.end);
  final int tag;
  final int start;
  final int contentStart;
  final int end;
}

_Tlv _readTlv(Uint8List der, int offset) {
  if (offset + 2 > der.length) throw const FormatException('DER truncado');
  final tag = der[offset];
  var pos = offset + 1;
  var length = der[pos++];
  if (length & 0x80 != 0) {
    final count = length & 0x7f;
    if (count == 0 || count > 4 || pos + count > der.length) throw const FormatException('Longitud DER no válida');
    length = 0;
    for (var i = 0; i < count; i++) {
      length = (length << 8) | der[pos++];
    }
  }
  final end = pos + length;
  if (end > der.length) throw const FormatException('DER truncado');
  return _Tlv(tag, offset, pos, end);
}

List<_Tlv> _children(Uint8List der, _Tlv parent) {
  final out = <_Tlv>[];
  var pos = parent.contentStart;
  while (pos < parent.end) {
    final child = _readTlv(der, pos);
    out.add(child);
    pos = child.end;
  }
  return out;
}

/// Returns the DER bytes of the SubjectPublicKeyInfo of an X.509 certificate.
Uint8List subjectPublicKeyInfo(Uint8List certificateDer) {
  final cert = _readTlv(certificateDer, 0);
  if (cert.tag != 0x30) throw const FormatException('No es un certificado');
  final tbs = _children(certificateDer, cert).first;
  var fields = _children(certificateDer, tbs);
  if (fields.isNotEmpty && fields.first.tag == 0xA0) fields = fields.sublist(1); // explicit version
  // serialNumber, signature, issuer, validity, subject, subjectPublicKeyInfo
  if (fields.length < 6 || fields[5].tag != 0x30) throw const FormatException('Certificado incompleto');
  return Uint8List.sublistView(certificateDer, fields[5].start, fields[5].end);
}

String spkiPin(Uint8List certificateDer) => base64.encode(sha256.convert(subjectPublicKeyInfo(certificateDer)).bytes);

/// HttpClient for one Hub. With pins, only a certificate whose public key matches is accepted.
HttpClient hubHttpClient(Uri server, List<String> pins) {
  final pinned = pins.isNotEmpty;
  final client = HttpClient(context: SecurityContext(withTrustedRoots: !pinned))
    ..connectionTimeout = const Duration(seconds: 12)
    ..idleTimeout = const Duration(seconds: 20)
    ..userAgent = null;
  if (pinned) {
    final port = server.hasPort ? server.port : 443;
    client.badCertificateCallback = (X509Certificate cert, String host, int p) {
      if (host != server.host || p != port) return false;
      try {
        return pins.contains(spkiPin(cert.der));
      } catch (_) {
        return false;
      }
    };
  }
  return client;
}
