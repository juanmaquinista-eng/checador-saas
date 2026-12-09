/// The activated phone: server, tokens and the last profile, kept in the Keystore (Android) / Keychain (iOS).
library;

import 'dart:async';
import 'dart:convert';
import 'dart:math';

import 'package:flutter_secure_storage/flutter_secure_storage.dart';

import 'api.dart';
import 'device_key.dart';

const _storage = FlutterSecureStorage(
  aOptions: AndroidOptions(),
  iOptions: IOSOptions(accessibility: KeychainAccessibility.first_unlock_this_device),
);

abstract class SecureStore {
  Future<String?> read(String key);
  Future<void> write(String key, String value);
  Future<void> delete(String key);
}

class DeviceSecureStore implements SecureStore {
  @override
  Future<String?> read(String key) => _storage.read(key: key);
  @override
  Future<void> write(String key, String value) => _storage.write(key: key, value: value);
  @override
  Future<void> delete(String key) => _storage.delete(key: key);
}

class MemoryStore implements SecureStore {
  final Map<String, String> values = {};
  @override
  Future<String?> read(String key) async => values[key];
  @override
  Future<void> write(String key, String value) async => values[key] = value;
  @override
  Future<void> delete(String key) async => values.remove(key);
}

class SessionData {
  SessionData({
    required this.server,
    required this.pins,
    required this.accessToken,
    required this.accessExpires,
    required this.refreshToken,
    required this.profile,
  });

  final Uri server;
  List<String> pins;
  String accessToken;
  DateTime accessExpires;
  String refreshToken;
  Map<String, dynamic> profile;

  Map<String, dynamic> toJson() => {
        'server': server.toString(),
        'pins': pins,
        'access_token': accessToken,
        'access_expires': accessExpires.toUtc().toIso8601String(),
        'refresh_token': refreshToken,
        'profile': profile,
      };

  static SessionData fromJson(Map<String, dynamic> json) => SessionData(
        server: Uri.parse(json['server'] as String),
        pins: [for (final p in (json['pins'] as List? ?? const [])) p as String],
        accessToken: json['access_token'] as String,
        accessExpires: DateTime.parse(json['access_expires'] as String),
        refreshToken: json['refresh_token'] as String,
        profile: Map<String, dynamic>.from(json['profile'] as Map),
      );
}

/// Owns the session and every authorized call. Refreshes tokens once at a time and saves them before use.
class SessionManager {
  SessionManager({SecureStore? store, this.apiFactory}) : store = store ?? DeviceSecureStore();

  final SecureStore store;
  final HubApi Function(Uri server, List<String> pins)? apiFactory;
  SessionData? current;
  HubApi? _api;
  Future<void>? _refreshing;

  HubApi apiFor(Uri server, List<String> pins) =>
      apiFactory != null ? apiFactory!(server, pins) : HubApi(server, pins, userAgent: userAgent);

  String userAgent = 'CANE-IT-Asistencia';

  HubApi get api => _api ??= apiFor(current!.server, current!.pins);

  Future<String> deviceId() async {
    final existing = await store.read('device_id');
    if (existing != null && existing.length >= 16) return existing;
    final random = Random.secure();
    final bytes = List<int>.generate(16, (_) => random.nextInt(256));
    final id = 'cit-${bytes.map((b) => b.toRadixString(16).padLeft(2, '0')).join()}';
    await store.write('device_id', id);
    return id;
  }

  Future<SessionData?> load() async {
    final raw = await store.read('session');
    if (raw == null) return null;
    try {
      current = SessionData.fromJson(jsonDecode(raw) as Map<String, dynamic>);
      _api = null;
      return current;
    } catch (_) {
      await store.delete('session');
      return null;
    }
  }

  Future<void> _save() async {
    if (current != null) await store.write('session', jsonEncode(current!.toJson()));
  }

  Future<void> clear() async {
    current = null;
    _api?.close();
    _api = null;
    await store.delete('session');
  }

  static DateTime _expiry(Map<String, dynamic> tokens) =>
      DateTime.now().toUtc().add(Duration(seconds: (tokens['expires_in'] as num?)?.toInt() ?? 1800));

  /// Stores the session returned by /enroll/activate.
  Future<SessionData> adopt(Uri server, List<String> pins, Map<String, dynamic> tokens) async {
    final profile = Map<String, dynamic>.from(tokens['profile'] as Map);
    // The server can announce its certificate pin (or a new one); keep what came with the QR as a fallback.
    final serverInfo = profile['server'];
    final announced = serverInfo is Map ? [for (final p in (serverInfo['tls_pins'] as List? ?? const [])) p as String] : <String>[];
    current = SessionData(
      server: server,
      pins: {...pins, ...announced}.toList(),
      accessToken: tokens['access_token'] as String,
      accessExpires: _expiry(tokens),
      refreshToken: tokens['refresh_token'] as String,
      profile: profile,
    );
    _api = null;
    await _save();
    return current!;
  }

  Future<void> _refresh() {
    return _refreshing ??= () async {
      try {
        final session = current!;
        final tokens = await api.refresh(session.refreshToken, await deviceId());
        session
          ..accessToken = tokens['access_token'] as String
          ..refreshToken = tokens['refresh_token'] as String
          ..accessExpires = _expiry(tokens);
        await _save(); // saved before the new pair is used: the server keeps the old one until then
      } on ApiException catch (e) {
        if (e.status == 401 || e.status == 403) {
          await clear();
          throw SessionEndedException(e.message);
        }
        rethrow;
      } finally {
        _refreshing = null;
      }
    }();
  }

  /// Calls the API with a valid access token, refreshing it when needed (once, then retries once).
  Future<Map<String, dynamic>> authorized(String method, String path, {Object? body, Map<String, String>? query}) async {
    if (current == null) throw const SessionEndedException('Este teléfono no está activado.');
    if (DateTime.now().toUtc().isAfter(current!.accessExpires.subtract(const Duration(seconds: 60)))) {
      await _refresh();
    }
    try {
      return await api.request(method, path, body: body, token: current!.accessToken, query: query);
    } on ApiException catch (e) {
      if (e.status != 401) rethrow;
      await _refresh();
      try {
        return await api.request(method, path, body: body, token: current!.accessToken, query: query);
      } on ApiException catch (again) {
        if (again.status == 401) {
          await clear();
          throw SessionEndedException(again.message);
        }
        rethrow;
      }
    }
  }

  Future<Map<String, dynamic>> refreshProfile() async {
    var profile = await authorized('GET', '/api/mobile/v1/me');
    // 1.1.0: a phone activated with 1.0.0 (or without a screen lock back then) registers its hardware key once.
    if (profile['device_key_registered'] == false) {
      try {
        final key = await devicePublicKey();
        await authorized('POST', '/api/mobile/v1/device-key', body: {'device_key': key.publicKey, 'device_key_kind': key.kind});
        profile = await authorized('GET', '/api/mobile/v1/me');
      } on DeviceKeyException {
        // No screen lock yet: the Hub explains it when checking in.
      } on ApiException {
        // Already registered or not possible now: retried on the next refresh.
      }
    }
    current!.profile = profile;
    await _save();
    return profile;
  }

  Future<List<Map<String, dynamic>>> history({int limit = 40}) async {
    final data = await authorized('GET', '/api/mobile/v1/punches', query: {'limit': '$limit'});
    return [for (final item in (data['items'] as List? ?? const [])) Map<String, dynamic>.from(item as Map)];
  }

  Future<void> acceptPrivacy() async {
    // Hub 1.0.0: the two boxes the screen shows, terms of use and the company's notice.
    await authorized('POST', '/api/mobile/v1/privacy/accept', body: {'terms': true, 'privacy': true});
    await refreshProfile();
  }

  /// Sends a punch. Network failures are retried with the same idempotency key, so the server never
  /// records it twice. Rejections (outside the geofence, sequence…) come back as [ApiException] with the reason.
  Future<Map<String, dynamic>> punch(Map<String, dynamic> payload) async {
    ApiException? last;
    for (var attempt = 0; attempt < 3; attempt++) {
      try {
        return await authorized('POST', '/api/mobile/v1/punches', body: payload);
      } on SessionEndedException {
        rethrow;
      } on ApiException catch (e) {
        final retriable = e.network && !e.certificate || e.status >= 500 || e.status == 429;
        if (!retriable) rethrow;
        last = e;
        await Future<void>.delayed(Duration(seconds: 2 * (attempt + 1)));
      }
    }
    throw last!;
  }

  Future<void> logout() async {
    try {
      await authorized('POST', '/api/mobile/v1/auth/logout').timeout(const Duration(seconds: 8));
    } catch (_) {
      // Unlinking always works on the phone, even without signal.
    }
    await clear();
  }
}
