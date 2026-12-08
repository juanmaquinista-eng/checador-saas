import 'package:material_ui/material_ui.dart';

import '../app_state.dart';
import '../theme.dart';
import 'privacy.dart';

class AccountTab extends StatelessWidget {
  const AccountTab({super.key});

  Future<void> _unlink(BuildContext context) async {
    final app = AppScope.read(context);
    final ok = await showDialog<bool>(
      context: context,
      builder: (ctx) => AlertDialog(
        title: const Text('¿Desvincular este teléfono?'),
        content: const Text('Ya no podrás checar desde este teléfono. Para volver a usarlo necesitarás un código nuevo de tu administrador.'),
        actions: [
          TextButton(onPressed: () => Navigator.of(ctx).pop(false), child: const Text('Cancelar')),
          TextButton(onPressed: () => Navigator.of(ctx).pop(true), style: TextButton.styleFrom(foregroundColor: dangerRed), child: const Text('Desvincular')),
        ],
      ),
    );
    if (ok == true) await app.unlink();
  }

  @override
  Widget build(BuildContext context) {
    final app = AppScope.of(context);
    final session = app.sessions.current;
    final profile = session?.profile ?? const <String, dynamic>{};
    final privacy = profile['privacy'] is Map ? Map<String, dynamic>.from(profile['privacy'] as Map) : const <String, dynamic>{};
    Widget row(String label, String value, {IconData? icon}) => ListTile(
          leading: icon == null ? null : Icon(icon, color: muted),
          title: Text(label, style: const TextStyle(fontSize: 13, color: muted)),
          subtitle: Text(value.isEmpty ? '—' : value, style: const TextStyle(fontSize: 16, color: ink, fontWeight: FontWeight.w600)),
        );
    final server = session?.server;
    final serverLabel = server == null ? '' : (server.hasPort && server.port != 443 ? '${server.host}:${server.port}' : server.host);
    return ListView(padding: const EdgeInsets.fromLTRB(20, 8, 20, 24), children: [
      const Text('Mi cuenta', style: TextStyle(fontSize: 24, fontWeight: FontWeight.w800, color: ink)),
      const SizedBox(height: 14),
      Card(
        child: Column(children: [
          row('Nombre', '${profile['full_name'] ?? ''}', icon: Icons.badge_outlined),
          row('Departamento', '${profile['department'] ?? ''}', icon: Icons.apartment_outlined),
          row('Empresa', '${profile['company'] ?? ''}', icon: Icons.business_outlined),
        ]),
      ),
      const SizedBox(height: 14),
      Card(
        child: Column(children: [
          row('Servidor', serverLabel, icon: session?.pins.isNotEmpty == true ? Icons.verified_user_outlined : Icons.dns_outlined),
          row('Este teléfono', app.deviceName, icon: Icons.smartphone),
          row('Versión de la app', app.appVersion, icon: Icons.info_outline),
        ]),
      ),
      const SizedBox(height: 14),
      OutlinedButton.icon(
        onPressed: () => Navigator.of(context).push(MaterialPageRoute<void>(
            builder: (_) => PrivacyScreen(notice: '${privacy['text'] ?? ''}', readOnly: true))),
        icon: const Icon(Icons.privacy_tip_outlined),
        label: const Text('Aviso de privacidad'),
      ),
      const SizedBox(height: 12),
      OutlinedButton.icon(
        onPressed: () => _unlink(context),
        style: OutlinedButton.styleFrom(foregroundColor: dangerRed),
        icon: const Icon(Icons.link_off),
        label: const Text('Desvincular este teléfono'),
      ),
      const SizedBox(height: 18),
      const Text('La app solo usa tu ubicación en el momento en que tocas un botón para checar. No te rastrea.',
          textAlign: TextAlign.center, style: TextStyle(color: muted, fontSize: 13, height: 1.4)),
    ]);
  }
}
