/// Reads what the employee scans, taps or types and turns it into the data needed to activate.
///
/// Accepted inputs:
/// * The link inside the QR / e-mail button: `https://servidor/activar#c=XXXX-XXXX-XXXX-XXXX-XXXX&k=<pin>`
/// * The app link opened by the activation page: `caneitasistencia://activar?u=https://servidor&c=…&k=…`
/// * The iPhone link opened by the activation page (since 1.1.0): `caneitasistencia://activar?u=https://servidor&k=…`
///   without the code. On iOS another app could claim the same scheme, so the page never puts the code in it: the
///   app opens manual entry with the server already filled and the employee types the code shown on the page.
/// * Manual entry: a server address plus the 20-character code.
library;

const String appScheme = 'caneitasistencia';
const String codeAlphabet = '23456789ABCDEFGHJKLMNPQRSTUVWXYZ';
const int codeLength = 20;

class ActivationData {
  const ActivationData({required this.server, required this.code, this.pins = const []});

  /// `https://host[:port]`, without a trailing slash.
  final Uri server;

  /// 20 characters, upper case, without dashes.
  final String code;

  /// Base64 SHA-256 of the server's public key, when the server uses its own certificate.
  final List<String> pins;

  /// True for a link that only carries the server: the employee still has to type the code.
  bool get needsCode => code.isEmpty;

  String get displayCode => [for (var i = 0; i < code.length; i += 4) code.substring(i, i + 4)].join('-');

  String get serverLabel => server.hasPort && server.port != 443 ? '${server.host}:${server.port}' : server.host;
}

class ActivationLinkError implements Exception {
  const ActivationLinkError(this.message);
  final String message;
  @override
  String toString() => message;
}

/// Normalizes a code typed or scanned: ignores spaces, dashes and lower case. Returns null if it is not valid.
String? normalizeCode(String raw) {
  final cleaned = raw.toUpperCase().replaceAll(RegExp(r'[^0-9A-Z]'), '');
  if (cleaned.length != codeLength) return null;
  for (final ch in cleaned.split('')) {
    if (!codeAlphabet.contains(ch)) return null;
  }
  return cleaned;
}

/// `asistencia.empresa.com`, `https://asistencia.empresa.com/`, `200.1.2.3:8443` → `https://host[:port]`.
Uri? normalizeServer(String raw) {
  var value = raw.trim();
  if (value.isEmpty) return null;
  if (!value.contains('://')) value = 'https://$value';
  final uri = Uri.tryParse(value);
  if (uri == null || uri.scheme.toLowerCase() != 'https' || uri.host.isEmpty) return null;
  if (uri.userInfo.isNotEmpty) return null;
  if (uri.path.isNotEmpty && uri.path != '/') return null;
  if (uri.hasQuery || uri.hasFragment) return null;
  final port = uri.hasPort && uri.port != 443 ? uri.port : null;
  return Uri(scheme: 'https', host: uri.host.toLowerCase(), port: port);
}

List<String> _pins(String? raw) {
  if (raw == null || raw.isEmpty) return const [];
  final pin = raw.trim();
  // Base64 of 32 bytes is 44 characters ending in '='.
  if (!RegExp(r'^[A-Za-z0-9+/]{43}=$').hasMatch(pin)) {
    throw const ActivationLinkError('El código QR está incompleto (huella del servidor no válida). Pide uno nuevo.');
  }
  return [pin];
}

ActivationData parseManual(String server, String code, {ActivationData? prefill}) {
  final base = normalizeServer(server);
  if (base == null) {
    throw const ActivationLinkError('Escribe la dirección tal como aparece en el correo, por ejemplo asistencia.empresa.com.');
  }
  final normalized = normalizeCode(code);
  if (normalized == null) {
    throw const ActivationLinkError('El código debe tener 20 letras y números, como aparece en el correo.');
  }
  // The certificate fingerprint from the link is kept only while the address is the same one the link gave.
  final pins = prefill != null && prefill.server == base ? prefill.pins : const <String>[];
  return ActivationData(server: base, code: normalized, pins: pins);
}

/// Parses a scanned QR or an incoming link. Throws [ActivationLinkError] with a message for the employee.
ActivationData parseActivation(String raw) {
  final text = raw.trim();
  final uri = Uri.tryParse(text);
  if (uri == null || uri.scheme.isEmpty) {
    throw const ActivationLinkError('Este código QR no es de CANE-IT Asistencia. Escanea el que viene en el correo de invitación.');
  }
  final scheme = uri.scheme.toLowerCase();
  if (scheme == appScheme) {
    if (uri.host != 'activar') {
      throw const ActivationLinkError('El enlace no es de activación.');
    }
    final server = normalizeServer(uri.queryParameters['u'] ?? '');
    final rawCode = uri.queryParameters['c'] ?? '';
    if (server != null && rawCode.isEmpty) {
      return ActivationData(server: server, code: '', pins: _pins(uri.queryParameters['k']));
    }
    final code = normalizeCode(rawCode);
    if (server == null || code == null) {
      throw const ActivationLinkError('El enlace de activación está incompleto. Vuelve a abrirlo desde el correo.');
    }
    return ActivationData(server: server, code: code, pins: _pins(uri.queryParameters['k']));
  }
  if (scheme == 'https') {
    if (uri.path != '/activar') {
      throw const ActivationLinkError('Este código QR no es de CANE-IT Asistencia. Escanea el que viene en el correo de invitación.');
    }
    final fragment = Uri.splitQueryString(uri.fragment);
    final code = normalizeCode(fragment['c'] ?? '');
    final server = normalizeServer(Uri(scheme: 'https', host: uri.host, port: uri.hasPort ? uri.port : null).toString());
    if (server == null || code == null) {
      throw const ActivationLinkError('El código QR está incompleto. Pide a tu administrador uno nuevo.');
    }
    return ActivationData(server: server, code: code, pins: _pins(fragment['k']));
  }
  if (scheme == 'http') {
    throw const ActivationLinkError('Por seguridad la app solo se conecta con HTTPS. Pide a tu administrador un código nuevo.');
  }
  throw const ActivationLinkError('Este código QR no es de CANE-IT Asistencia. Escanea el que viene en el correo de invitación.');
}
