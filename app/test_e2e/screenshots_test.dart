// Screenshots for the guide, rendered from the real screens with answers captured from a live Hub.
// Run: flutter test test_e2e/screenshots_test.dart --update-goldens   (PNG files land in test_e2e/capturas/)
import 'dart:convert';
import 'dart:io';

import 'package:caneit_asistencia/main.dart';
import 'package:caneit_asistencia/src/app_state.dart';
import 'package:caneit_asistencia/src/core/activation_link.dart';
import 'package:caneit_asistencia/src/core/api.dart';
import 'package:caneit_asistencia/src/core/session.dart';
import 'package:caneit_asistencia/src/screens/confirm.dart';
import 'package:caneit_asistencia/src/screens/home.dart';
import 'package:caneit_asistencia/src/screens/privacy.dart';
import 'package:caneit_asistencia/src/theme.dart';
import 'package:flutter/services.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:http/http.dart' as http;
import 'package:http/testing.dart';
import 'package:intl/date_symbol_data_local.dart';
import 'package:material_ui/material_ui.dart';

const _json = {'content-type': 'application/json; charset=utf-8'};
const company = 'Grupo Industrial del Norte';
final fontsDir = Platform.environment['FLUTTER_FONTS']!;

Future<void> _font(String family, List<String> files, {String? dir}) async {
  final loader = FontLoader(family);
  for (final f in files) {
    loader.addFont(Future.value(ByteData.sublistView(File('${dir ?? fontsDir}/$f').readAsBytesSync())));
  }
  await loader.load();
}

late Map<String, dynamic> live;

Map<String, dynamic> profile() {
  final me = Map<String, dynamic>.from(live['me'] as Map);
  me['company'] = company;
  final now = DateTime.now().toUtc();
  me['last_punch'] = {'punch_type': 'break_start', 'geofence_name': 'Planta Chihuahua',
    'recorded_at': DateTime.utc(now.year, now.month, now.day, 13, 2).toIso8601String()};
  me['next_allowed'] = ['break_end'];
  me['server'] = {'url': 'https://asistencia.gin.mx', 'tls_pins': []};
  return me;
}

List<Map<String, dynamic>> history() {
  final now = DateTime.now().toUtc();
  DateTime at(int days, int h, int m) => DateTime.utc(now.year, now.month, now.day, h, m).subtract(Duration(days: days));
  Map<String, dynamic> item(int id, String type, DateTime t, {List<String> flags = const []}) => {
        'id': id, 'employee_name': 'María Pérez Soto', 'geofence_name': 'Planta Chihuahua', 'punch_type': type,
        'recorded_at': t.toIso8601String(), 'distance_m': 12.0, 'accuracy_m': 7.0, 'sync_status': 'synced',
        'sync_message': null, 'flags': flags, 'channel': 'app'};
  // Chihuahua is UTC-6: 14:00Z = 8:00 local.
  return [
    item(9, 'break_start', at(0, 13, 2)),
    item(8, 'entry', at(0, 7, 57)),
    item(7, 'exit', at(1, 17, 4)),
    item(6, 'break_end', at(1, 14, 1)),
    item(5, 'break_start', at(1, 13, 0)),
    item(4, 'entry', at(1, 8, 2)),
    item(3, 'exit', at(2, 17, 10)),
    item(2, 'entry', at(2, 7, 55)),
  ];
}

Future<http.Response> fakeHub(http.Request r) async {
  switch (r.url.path) {
    case '/api/mobile/v1/hello':
      return http.Response(jsonEncode(live['hello']), 200, headers: _json);
    case '/api/mobile/v1/enroll/preview':
      return http.Response(jsonEncode({...live['preview'] as Map, 'company': company}), 200, headers: _json);
    case '/api/mobile/v1/me':
      return http.Response(jsonEncode(profile()), 200, headers: _json);
    case '/api/mobile/v1/punches':
      return http.Response(jsonEncode(history()), 200, headers: _json);
  }
  return http.Response('{}', 404, headers: _json);
}

Future<AppState> state({bool active = true, bool privacyAccepted = true}) async {
  final sessions = SessionManager(
      store: MemoryStore(), apiFactory: (s, p) => HubApi(s, p, client: MockClient(fakeHub)));
  final app = AppState(sessions: sessions)..deviceName = 'Pixel 8';
  if (active) {
    final p = profile();
    (p['privacy'] as Map)['accepted'] = privacyAccepted;
    await sessions.adopt(Uri.parse('https://asistencia.gin.mx'), const [],
        {'access_token': 'a', 'refresh_token': 'r', 'expires_in': 1800, 'profile': p});
    app.phase = Phase.active;
  } else {
    app.phase = Phase.welcome;
  }
  return app;
}

Widget wrap(AppState app, Widget home) => AppScope(
      state: app,
      child: MaterialApp(
        debugShowCheckedModeBanner: false,
        theme: buildTheme(),
        locale: const Locale('es', 'MX'),
        supportedLocales: const [Locale('es', 'MX'), Locale('es')],
        localizationsDelegates: GlobalMaterialLocalizations.delegates,
        home: home,
      ),
    );

Future<void> shot(WidgetTester tester, String name) async {
  await tester.runAsync(() => Future<void>.delayed(const Duration(milliseconds: 50)));
  await tester.pump(const Duration(milliseconds: 400));
  await tester.pump(const Duration(milliseconds: 400));
  await expectLater(find.byType(MaterialApp), matchesGoldenFile('capturas/$name.png'));
}

void main() {
  setUpAll(() async {
    live = jsonDecode(File('test_e2e/fixture_live.json').readAsStringSync()) as Map<String, dynamic>;
    await initializeDateFormatting('es_MX');
    await _font('Roboto', ['Roboto-Regular.ttf', 'Roboto-Medium.ttf', 'Roboto-Bold.ttf', 'Roboto-Black.ttf', 'Roboto-Light.ttf']);
    await _font('MaterialIcons', ['MaterialIcons-Regular.otf']);
    await _font('IBM Plex Sans', ['IBMPlexSans-Regular.ttf', 'IBMPlexSans-SemiBold.ttf'], dir: 'assets/fonts');
    await _font('Familjen Grotesk', ['FamiljenGrotesk-SemiBold.ttf'], dir: 'assets/fonts');
  });

  setUp(() {
    final binding = TestWidgetsFlutterBinding.ensureInitialized();
    binding.platformDispatcher.views.first.physicalSize = const Size(1080, 2340);
    binding.platformDispatcher.views.first.devicePixelRatio = 2.625;
  });

  testWidgets('01 bienvenida', (tester) async {
    final app = await tester.runAsync(() => state(active: false));
    await tester.pumpWidget(CaneItApp(state: app!));
    await shot(tester, '01-bienvenida');
  });

  testWidgets('02 confirmar', (tester) async {
    final app = await tester.runAsync(() => state(active: false));
    await tester.pumpWidget(wrap(app!, ConfirmScreen(
        data: parseActivation('https://asistencia.gin.mx/activar#c=ZA94-QJEG-VURJ-BZWR-XQET'))));
    // preview's expires_at comes from the live capture; the screen shows it in local time.
    await tester.pump();
    for (var i = 0; i < 4; i++) {
      await tester.runAsync(() => Future<void>.delayed(const Duration(milliseconds: 60)));
      await tester.pump();
    }
    await shot(tester, '02-confirmar');
  });

  testWidgets('03 aviso de privacidad', (tester) async {
    final app = await tester.runAsync(() => state());
    final notice = (profile()['privacy'] as Map)['text'] as String;
    await tester.pumpWidget(wrap(app!, PrivacyScreen(notice: notice, onAccepted: () {})));
    await shot(tester, '03-aviso-privacidad');
  });

  Future<void> home(WidgetTester tester, int tab, String name) async {
    final app = await tester.runAsync(() => state());
    await tester.pumpWidget(CaneItApp(state: app!));
    for (var i = 0; i < 4; i++) {
      await tester.runAsync(() => Future<void>.delayed(const Duration(milliseconds: 60)));
      await tester.pump();
    }
    if (tab > 0) {
      await tester.tap(find.text(tab == 1 ? 'Historial' : 'Mi cuenta'));
      for (var i = 0; i < 4; i++) {
        await tester.runAsync(() => Future<void>.delayed(const Duration(milliseconds: 60)));
        await tester.pump();
      }
    }
    await shot(tester, name);
  }

  testWidgets('04 checar', (tester) => home(tester, 0, '04-checar'));
  testWidgets('05 historial', (tester) => home(tester, 1, '05-historial'));
  testWidgets('06 mi cuenta', (tester) => home(tester, 2, '06-mi-cuenta'));

  testWidgets('07 checada registrada', (tester) async {
    final app = await tester.runAsync(() => state());
    final punch = Map<String, dynamic>.from(live['punch'] as Map)
      ..['punch_type'] = 'break_end'
      ..['recorded_at'] = DateTime.utc(2026, 11, 30, 13, 58).toIso8601String()
      ..['flags'] = <String>[]
      ..['distance_m'] = 14.0;
    await tester.pumpWidget(wrap(app!, Scaffold(
      appBar: AppBar(title: Text(company, style: display.copyWith(fontSize: 19))),
      body: Builder(builder: (context) {
        WidgetsBinding.instance.addPostFrameCallback((_) {
          showModalBottomSheet<bool>(
              context: context, isDismissible: false, enableDrag: false, isScrollControlled: true,
              builder: (_) => PunchSheet(type: 'break_end', run: (onAccuracy) async => punch, onRejectedKeyDone: () {}));
        });
        return const SizedBox.expand();
      }),
    )));
    await tester.pump();
    await tester.pump(const Duration(milliseconds: 500));
    await shot(tester, '07-checada-registrada');
  });
}
