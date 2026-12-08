import 'dart:convert';

import 'package:caneit_asistencia/src/core/api.dart';
import 'package:caneit_asistencia/src/core/session.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:http/http.dart' as http;
import 'package:http/testing.dart';

const _json = {'content-type': 'application/json; charset=utf-8'};

/// A fake Hub: issues rotating refresh tokens and can lose answers or end the session.
class FakeHub {
  int generation = 0;
  String access = 'a0';
  String refresh = 'r0';
  bool ended = false;
  int punchFailures = 0;
  final punches = <String>[];
  final calls = <String>[];

  Future<http.Response> handle(http.Request request) async {
    calls.add('${request.method} ${request.url.path}');
    final auth = request.headers['Authorization'];
    switch (request.url.path) {
      case '/api/mobile/v1/auth/refresh':
        final body = jsonDecode(request.body) as Map;
        if (ended || body['refresh_token'] != refresh) {
          return http.Response(jsonEncode({'detail': 'Tu acceso terminó.'}), 401, headers: _json);
        }
        generation++;
        access = 'a$generation';
        refresh = 'r$generation';
        return http.Response(jsonEncode({'access_token': access, 'refresh_token': refresh, 'expires_in': 1800}), 200, headers: _json);
      case '/api/mobile/v1/me':
        if (auth != 'Bearer $access') return http.Response(jsonEncode({'detail': 'caducó'}), 401, headers: _json);
        return http.Response(jsonEncode({'full_name': 'María', 'next_allowed': ['entry']}), 200, headers: _json);
      case '/api/mobile/v1/punches':
        if (auth != 'Bearer $access') return http.Response(jsonEncode({'detail': 'caducó'}), 401, headers: _json);
        final key = (jsonDecode(request.body) as Map)['idempotency_key'] as String;
        if (punchFailures > 0) {
          punchFailures--;
          punches.add(key); // recorded, but the answer is lost
          throw http.ClientException('connection reset');
        }
        punches.add(key);
        return http.Response(jsonEncode({'id': 1, 'punch_type': 'entry', 'recorded_at': '2026-11-30T15:00:00Z'}), 200, headers: _json);
    }
    return http.Response('{}', 404);
  }
}

SessionManager manager(FakeHub hub, MemoryStore store) => SessionManager(
      store: store,
      apiFactory: (server, pins) => HubApi(server, pins, client: MockClient(hub.handle)),
    );

Future<SessionManager> activated(FakeHub hub, MemoryStore store, {Duration expiresIn = const Duration(minutes: 30)}) async {
  final m = manager(hub, store);
  await m.adopt(Uri.parse('https://hub.example.com'), const [], {
    'access_token': hub.access,
    'refresh_token': hub.refresh,
    'expires_in': expiresIn.inSeconds,
    'profile': {'full_name': 'María', 'server': {'url': 'https://hub.example.com', 'tls_pins': []}},
  });
  return m;
}

void main() {
  test('la sesión se guarda y se recupera tal cual', () async {
    final hub = FakeHub(), store = MemoryStore();
    await activated(hub, store);
    final again = manager(hub, store);
    final loaded = await again.load();
    expect(loaded!.refreshToken, 'r0');
    expect(loaded.server.host, 'hub.example.com');
    expect(await again.deviceId(), await again.deviceId());
    expect((await again.deviceId()).length, greaterThanOrEqualTo(16));
  });

  test('renueva el token vencido antes de llamar y guarda el nuevo par', () async {
    final hub = FakeHub(), store = MemoryStore();
    final m = await activated(hub, store, expiresIn: const Duration(seconds: 30));
    final profile = await m.refreshProfile();
    expect(profile['full_name'], 'María');
    expect(hub.calls.first, 'POST /api/mobile/v1/auth/refresh');
    final saved = jsonDecode(store.values['session']!) as Map;
    expect(saved['refresh_token'], 'r1');
  });

  test('un 401 dispara una sola renovación y reintenta', () async {
    final hub = FakeHub(), store = MemoryStore();
    final m = await activated(hub, store);
    hub.access = 'otro'; // the server no longer accepts a0 (e.g. its key rotated)
    final profile = await m.refreshProfile();
    expect(profile['full_name'], 'María');
    expect(hub.calls, ['GET /api/mobile/v1/me', 'POST /api/mobile/v1/auth/refresh', 'GET /api/mobile/v1/me']);
  });

  test('sesión terminada en el servidor: se borra del teléfono', () async {
    final hub = FakeHub(), store = MemoryStore();
    final m = await activated(hub, store, expiresIn: const Duration(seconds: 1));
    hub.ended = true;
    await expectLater(m.refreshProfile(), throwsA(isA<SessionEndedException>()));
    expect(store.values.containsKey('session'), isFalse);
    expect(m.current, isNull);
  });

  test('checada con señal mala: reintenta con la misma clave y no duplica', () async {
    final hub = FakeHub(), store = MemoryStore();
    final m = await activated(hub, store);
    hub.punchFailures = 1;
    final result = await m.punch({'punch_type': 'entry', 'idempotency_key': 'app-entry-123456789'});
    expect(result['id'], 1);
    expect(hub.punches, ['app-entry-123456789', 'app-entry-123456789']); // same key: the server keeps one
  });

  test('un rechazo del servidor no se reintenta', () async {
    final hub = FakeHub(), store = MemoryStore();
    final m = manager(hub, store);
    await m.adopt(Uri.parse('https://hub.example.com'), const [], {
      'access_token': 'a0', 'refresh_token': 'r0', 'expires_in': 1800, 'profile': {},
    });
    final rejecting = SessionManager(
      store: store,
      apiFactory: (s, p) => HubApi(s, p, client: MockClient((r) async {
        hub.calls.add(r.url.path);
        return http.Response(jsonEncode({'detail': 'No hay una geocerca autorizada dentro del radio permitido.'}), 403, headers: _json);
      })),
    );
    await rejecting.load();
    await expectLater(
        rejecting.punch({'punch_type': 'entry', 'idempotency_key': 'k-1234567890'}),
        throwsA(predicate((e) => e is ApiException && e.status == 403 && e.message.contains('geocerca'))));
    expect(hub.calls.where((c) => c.endsWith('/punches')).length, 1);
  });
}
