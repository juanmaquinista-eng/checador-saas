/// HTTP client for the CANE-IT Attendance Hub mobile API (/api/mobile/v1).
library;

import 'dart:async';
import 'dart:convert';
import 'dart:io';

import 'package:http/http.dart' as http;
import 'package:http/io_client.dart';

import 'pinning.dart';

const Duration requestTimeout = Duration(seconds: 25);

/// An error the employee can read. [status] is the HTTP status (0 = no answer).
class ApiException implements Exception {
  const ApiException(this.message, {this.status = 0, this.network = false, this.certificate = false});
  final String message;
  final int status;
  final bool network;
  final bool certificate;
  @override
  String toString() => message;
}

/// The phone's session ended on the server (released, replaced, suspended…). The app must be activated again.
class SessionEndedException extends ApiException {
  const SessionEndedException(super.message) : super(status: 401);
}

String _detail(String body, int status) {
  try {
    final data = jsonDecode(body);
    if (data is Map && data['detail'] != null) {
      final detail = data['detail'];
      if (detail is String) return detail;
      if (detail is List && detail.isNotEmpty) {
        final first = detail.first;
        if (first is Map && first['msg'] is String) return first['msg'] as String;
      }
      if (detail is Map && detail['message'] is String) return detail['message'] as String;
    }
  } catch (_) {}
  if (status == 404) return 'El servidor no reconoce esta función. Puede que necesite actualizarse.';
  if (status == 429) return 'Demasiados intentos. Espera un momento e inténtalo de nuevo.';
  if (status >= 500) return 'El servidor de tu empresa tuvo un problema ($status). Inténtalo de nuevo en unos minutos.';
  return 'El servidor respondió con un error ($status).';
}

class HubApi {
  HubApi(this.server, this.pins, {http.Client? client, this.userAgent = 'CANE-IT-Asistencia'})
      : _client = client ?? IOClient(hubHttpClient(server, pins));

  final Uri server;
  final List<String> pins;
  final String userAgent;
  final http.Client _client;

  Uri _url(String path, [Map<String, String>? query]) =>
      server.replace(path: path, queryParameters: query == null || query.isEmpty ? null : query);

  Future<Map<String, dynamic>> request(String method, String path,
      {Object? body, String? token, Map<String, String>? query}) async {
    final headers = <String, String>{
      'Accept': 'application/json',
      'User-Agent': userAgent,
      if (body != null) 'Content-Type': 'application/json',
      if (token != null) 'Authorization': 'Bearer $token',
    };
    http.Response response;
    try {
      final req = http.Request(method, _url(path, query))..headers.addAll(headers);
      if (body != null) req.body = jsonEncode(body);
      final streamed = await _client.send(req).timeout(requestTimeout);
      response = await http.Response.fromStream(streamed).timeout(requestTimeout);
    } on HandshakeException {
      throw const ApiException(
          'No se pudo comprobar la identidad del servidor (certificado). Por seguridad no se envió nada. '
          'Avisa a tu administrador.',
          network: true,
          certificate: true);
    } on TlsException {
      throw const ApiException('La conexión segura con el servidor falló. Avisa a tu administrador.',
          network: true, certificate: true);
    } on TimeoutException {
      throw const ApiException('El servidor tardó demasiado en responder. Revisa tu señal e inténtalo de nuevo.',
          network: true);
    } on SocketException {
      throw const ApiException('No hay conexión con el servidor de tu empresa. Revisa tus datos móviles o Wi-Fi.',
          network: true);
    } on http.ClientException {
      throw const ApiException('No hay conexión con el servidor de tu empresa. Revisa tus datos móviles o Wi-Fi.',
          network: true);
    }
    if (response.statusCode >= 200 && response.statusCode < 300) {
      if (response.body.isEmpty) return <String, dynamic>{};
      final data = jsonDecode(utf8.decode(response.bodyBytes));
      if (data is Map<String, dynamic>) return data;
      return <String, dynamic>{'items': data};
    }
    throw ApiException(_detail(utf8.decode(response.bodyBytes, allowMalformed: true), response.statusCode),
        status: response.statusCode);
  }

  Future<Map<String, dynamic>> hello() async {
    final data = await request('GET', '/api/mobile/v1/hello');
    if (data['service'] != 'caneit-attendance-hub') {
      throw const ApiException('La dirección no corresponde a un servidor CANE-IT.');
    }
    return data;
  }

  Future<Map<String, dynamic>> preview(String code) =>
      request('POST', '/api/mobile/v1/enroll/preview', body: {'code': code});

  Future<Map<String, dynamic>> activate(
          {required String code,
          required String deviceId,
          required String deviceName,
          required String platform,
          required String appVersion,
          String? deviceKey,
          String? deviceKeyKind}) =>
      request('POST', '/api/mobile/v1/enroll/activate', body: {
        'code': code,
        'device_id': deviceId,
        'device_name': deviceName,
        'platform': platform,
        'app_version': appVersion,
        'device_key': ?deviceKey,
        'device_key_kind': ?deviceKeyKind,
      });

  Future<Map<String, dynamic>> refresh(String refreshToken, String deviceId) =>
      request('POST', '/api/mobile/v1/auth/refresh', body: {'refresh_token': refreshToken, 'device_id': deviceId});

  void close() => _client.close();
}
