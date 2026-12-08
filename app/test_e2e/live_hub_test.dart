// End-to-end test against a live Attendance Hub (not part of the normal test run).
// Run: CANEIT_E2E=/path/seed.json flutter test test_e2e/live_hub_test.dart
// The seed file comes from the Hub's e2e/seed.py (activation link of a fresh invitation).
import 'dart:convert';
import 'dart:io';

import 'package:caneit_asistencia/src/core/activation_link.dart';
import 'package:caneit_asistencia/src/core/api.dart';
import 'package:caneit_asistencia/src/core/session.dart';
import 'package:flutter_test/flutter_test.dart';

void main() {
  final seedPath = Platform.environment['CANEIT_E2E'];
  if (seedPath == null) {
    test('e2e skipped (CANEIT_E2E not set)', () {}, skip: true);
    return;
  }
  final seed = jsonDecode(File(seedPath).readAsStringSync()) as Map<String, dynamic>;
  final link = seed['link'] as String;
  final fence = seed['fence'] as Map<String, dynamic>;
  final data = parseActivation(link);

  test('un certificado distinto al del QR se rechaza antes de enviar nada', () async {
    final wrong = HubApi(data.server, ['AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA=']);
    try {
      await wrong.hello();
      fail('se aceptó un certificado que no coincide');
    } on ApiException catch (e) {
      expect(e.certificate, isTrue);
    } finally {
      wrong.close();
    }
  });

  test('sin huella (sin pin) el certificado autofirmado tampoco se acepta', () async {
    final unpinned = HubApi(data.server, const []);
    try {
      await unpinned.hello();
      fail('se aceptó un certificado autofirmado sin huella');
    } on ApiException catch (e) {
      expect(e.network, isTrue);
    } finally {
      unpinned.close();
    }
  });

  test('flujo completo: QR → activar → aviso → checar → historial → renovar → desvincular', () async {
    expect(data.pins, isNotEmpty);
    final store = MemoryStore();
    final sessions = SessionManager(store: store);
    final api = sessions.apiFor(data.server, data.pins);

    final hello = await api.hello();
    expect(hello['service'], 'caneit-attendance-hub');
    final preview = await api.preview(data.code);
    expect(preview['full_name'] ?? preview['name'], contains('María'));

    final device = await sessions.deviceId();
    final tokens = await api.activate(
        code: data.code, deviceId: device, deviceName: 'Pixel e2e', platform: 'android', appVersion: '1.0.0');
    await sessions.adopt(data.server, data.pins, tokens);
    expect(sessions.current!.profile['full_name'], 'María Pérez Soto');

    // The same code cannot be used by another phone.
    try {
      await api.activate(code: data.code, deviceId: 'cit-otro-telefono-0000000000', deviceName: 'Otro', platform: 'ios', appVersion: '1.0.0');
      fail('el código se pudo usar dos veces');
    } on ApiException catch (e) {
      expect(e.status, anyOf(400, 404, 409, 410));
    }

    final privacy = sessions.current!.profile['privacy'] as Map;
    if (privacy['required'] == true && privacy['accepted'] != true) {
      // Before accepting the notice the server refuses punches.
      try {
        await sessions.punch({'punch_type': 'entry', 'latitude': fence['latitude'], 'longitude': fence['longitude'],
          'accuracy_m': 8.0, 'mock_location': false, 'idempotency_key': 'e2e-sin-aviso', 'device_auth': 'biometric'});
        fail('se aceptó una checada sin aceptar el aviso de privacidad');
      } on ApiException catch (e) {
        expect(e.status, inInclusiveRange(400, 499));
      }
      await sessions.acceptPrivacy();
      expect((sessions.current!.profile['privacy'] as Map)['accepted'], isTrue);
    }

    final key = 'e2e-${DateTime.now().microsecondsSinceEpoch}';
    final payload = {
      'punch_type': 'entry',
      'latitude': fence['latitude'],
      'longitude': fence['longitude'],
      'accuracy_m': 8.0,
      'mock_location': false,
      'idempotency_key': key,
      'device_auth': 'biometric',
    };
    final punched = await sessions.punch(payload);
    expect(punched['punch_type'], 'entry');
    // Retrying with the same key (answer lost) does not record it twice.
    final again = await sessions.punch(payload);
    expect(again['id'], punched['id']);

    // Outside the geofence → rejected with a reason, not retried.
    try {
      await sessions.punch({...payload, 'punch_type': 'exit', 'latitude': 28.70, 'idempotency_key': '$key-far'});
      fail('se aceptó una checada fuera de la geocerca');
    } on ApiException catch (e) {
      expect(e.status, inInclusiveRange(400, 499));
      expect(e.message, isNotEmpty);
      stdout.writeln('rechazo fuera de geocerca: ${e.message}');
    }

    final items = await sessions.history();
    expect(items.where((i) => i['punch_type'] == 'entry'), hasLength(1));

    // Force a refresh: expired access token → new pair, profile still loads.
    final oldRefresh = sessions.current!.refreshToken;
    sessions.current!.accessExpires = DateTime.now().toUtc().subtract(const Duration(minutes: 1));
    final profile = await sessions.refreshProfile();
    expect(sessions.current!.refreshToken, isNot(oldRefresh));
    expect(profile['last_punch'], isNotNull);

    // A restarted app loads the session from the secure store.
    final reopened = SessionManager(store: store);
    expect(await reopened.load(), isNotNull);
    expect((await reopened.refreshProfile())['full_name'], 'María Pérez Soto');

    await reopened.logout();
    expect(await store.read('session'), isNull);
    // The server closed the session: the old refresh token is refused.
    try {
      await api.refresh(sessions.current!.refreshToken, device);
      fail('la sesión siguió viva después de desvincular');
    } on ApiException catch (e) {
      expect(e.status, anyOf(401, 403));
    }
    api.close();
  });
}
