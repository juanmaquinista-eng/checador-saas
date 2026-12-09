import 'package:flutter/foundation.dart';
import 'package:flutter/services.dart';
import 'package:intl/date_symbol_data_local.dart';
import 'package:material_ui/material_ui.dart';

import 'src/app_state.dart';
import 'src/screens/home.dart';
import 'src/screens/welcome.dart';
import 'src/theme.dart';

Future<void> main() async {
  WidgetsFlutterBinding.ensureInitialized();
  await initializeDateFormatting('es_MX');
  // The bundled fonts are under the SIL OFL 1.1, which asks for its text to travel with them («Licencias de terceros»).
  LicenseRegistry.addLicense(() async* {
    for (final (font, file) in [('IBM Plex Sans', 'OFL-IBM-Plex-Sans.txt'), ('Familjen Grotesk', 'OFL-Familjen-Grotesk.txt')]) {
      yield LicenseEntryWithLineBreaks([font], await rootBundle.loadString('assets/fonts/$file'));
    }
  });
  await SystemChrome.setPreferredOrientations([DeviceOrientation.portraitUp]);
  final state = AppState();
  runApp(CaneItApp(state: state));
  await state.start();
}

class CaneItApp extends StatelessWidget {
  const CaneItApp({super.key, required this.state});
  final AppState state;

  @override
  Widget build(BuildContext context) {
    return AppScope(
      state: state,
      child: MaterialApp(
        title: 'CANE-IT Asistencia',
        debugShowCheckedModeBanner: false,
        theme: buildTheme(),
        locale: const Locale('es', 'MX'),
        supportedLocales: const [Locale('es', 'MX'), Locale('es')],
        // Material + Cupertino + Widgets in Spanish (iOS text menus use the Cupertino strings).
        localizationsDelegates: GlobalMaterialLocalizations.delegates,
        home: const _Root(),
      ),
    );
  }
}

class _Root extends StatelessWidget {
  const _Root();
  @override
  Widget build(BuildContext context) {
    final app = AppScope.of(context);
    switch (app.phase) {
      case Phase.loading:
        return const Scaffold(body: Center(child: BrandMark(size: 72)));
      case Phase.welcome:
        return const WelcomeScreen();
      case Phase.active:
        return const HomeShell();
    }
  }
}
