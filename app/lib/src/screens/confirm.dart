import 'package:material_ui/material_ui.dart';

import '../app_state.dart';
import '../core/activation_link.dart';
import '../core/api.dart';
import '../core/device_key.dart';
import '../core/labels.dart';
import '../theme.dart';

class ConfirmScreen extends StatefulWidget {
  const ConfirmScreen({super.key, required this.data});
  final ActivationData data;
  @override
  State<ConfirmScreen> createState() => _ConfirmScreenState();
}

class _ConfirmScreenState extends State<ConfirmScreen> {
  HubApi? _api;
  Map<String, dynamic>? _preview;
  String? _error;
  bool _loading = true;
  bool _activating = false;
  bool _tooOld = false;

  @override
  void initState() {
    super.initState();
    WidgetsBinding.instance.addPostFrameCallback((_) => _load());
  }

  Future<void> _load() async {
    final app = AppScope.read(context);
    setState(() {
      _loading = true;
      _error = null;
    });
    _api?.close();
    _api = app.sessions.apiFor(widget.data.server, widget.data.pins);
    try {
      final hello = await _api!.hello();
      final minVersion = hello['min_app_version'] as String?;
      _tooOld = minVersion != null && compareVersions(app.appVersion, minVersion) < 0;
      final preview = await _api!.preview(widget.data.code);
      if (mounted) setState(() => _preview = preview);
    } on ApiException catch (e) {
      if (mounted) setState(() => _error = e.message);
    } finally {
      if (mounted) setState(() => _loading = false);
    }
  }

  Future<void> _activate() async {
    final app = AppScope.read(context);
    final navigator = Navigator.of(context);
    setState(() {
      _activating = true;
      _error = null;
    });
    final deviceId = await app.sessions.deviceId();
    // 1.1.0: a new hardware key for this activation. Without a screen lock there is no key; the phone is activated
    // anyway and registers its key as soon as a lock is set (the Hub explains it when checking in).
    DeviceKey? key;
    try {
      key = await devicePublicKey(fresh: true);
    } on DeviceKeyException {
      key = null;
    }
    Map<String, dynamic>? tokens;
    ApiException? failure;
    // A lost answer on a weak signal is retried: the server lets the same phone repeat the activation.
    for (var attempt = 0; attempt < 3 && tokens == null; attempt++) {
      try {
        tokens = await _api!.activate(
            code: widget.data.code,
            deviceId: deviceId,
            deviceName: app.deviceName,
            platform: app.platform,
            appVersion: app.appVersion,
            deviceKey: key?.publicKey,
            deviceKeyKind: key?.kind);
      } on ApiException catch (e) {
        failure = e;
        if (!e.network || e.certificate) break;
        await Future<void>.delayed(Duration(seconds: 2 * (attempt + 1)));
      }
    }
    if (tokens == null) {
      if (mounted) {
        setState(() {
          _activating = false;
          _error = failure?.message ?? 'No se pudo activar.';
        });
      }
      return;
    }
    await app.sessions.adopt(widget.data.server, widget.data.pins, tokens);
    app.activated();
    navigator.popUntil((route) => route.isFirst);
  }

  @override
  void dispose() {
    _api?.close();
    super.dispose();
  }

  @override
  Widget build(BuildContext context) {
    final preview = _preview;
    final company = (preview?['company'] as String?)?.trim();
    final expires = parseServerTime(preview?['expires_at']);
    return Scaffold(
      appBar: AppBar(title: const Text('Activar este teléfono')),
      body: SafeArea(
        child: ListView(padding: const EdgeInsets.all(24), children: [
          if (_loading) ...[
            const SizedBox(height: 60),
            const Center(child: CircularProgressIndicator()),
            const SizedBox(height: 20),
            Text('Conectando con ${widget.data.serverLabel}…', textAlign: TextAlign.center, style: const TextStyle(color: muted)),
          ] else if (preview == null) ...[
            Notice(_error ?? 'No se pudo comprobar el código.', color: dangerRed, icon: Icons.error_outline),
            const SizedBox(height: 20),
            FilledButton(onPressed: _load, child: const Text('Intentar de nuevo')),
            const SizedBox(height: 12),
            OutlinedButton(onPressed: () => Navigator.of(context).pop(), child: const Text('Regresar')),
          ] else ...[
            Card(
              child: Padding(
                padding: const EdgeInsets.all(22),
                child: Column(crossAxisAlignment: CrossAxisAlignment.start, children: [
                  Text(company == null || company.isEmpty ? 'Tu empresa' : company,
                      style: const TextStyle(fontSize: 14, color: muted, fontWeight: FontWeight.w600)),
                  const SizedBox(height: 10),
                  const Text('¿Eres tú?', style: TextStyle(fontSize: 15, color: muted)),
                  const SizedBox(height: 4),
                  Text('${preview['full_name']}', style: const TextStyle(fontSize: 24, fontWeight: FontWeight.w800, color: ink)),
                  const SizedBox(height: 14),
                  Row(children: [
                    const Icon(Icons.dns_outlined, size: 18, color: muted),
                    const SizedBox(width: 6),
                    Expanded(child: Text(widget.data.serverLabel, style: const TextStyle(color: muted))),
                    if (widget.data.pins.isNotEmpty) const Tooltip(message: 'Certificado verificado', child: Icon(Icons.verified_user_outlined, size: 18, color: okGreen)),
                  ]),
                  if (expires != null) ...[
                    const SizedBox(height: 6),
                    Text('El código vence ${friendlyDate(expires)}.', style: const TextStyle(color: muted, fontSize: 13)),
                  ],
                ]),
              ),
            ),
            const SizedBox(height: 18),
            const Text('Al activar, este teléfono quedará ligado a tu cuenta para registrar tu asistencia. '
                'Si antes usabas la app en otro teléfono, ese dejará de funcionar.',
                style: TextStyle(color: muted, height: 1.4)),
            if (_tooOld) ...[
              const SizedBox(height: 16),
              const Notice('Hay una versión más nueva de la app. Actualízala desde la tienda o desde el enlace del correo.'),
            ],
            if (_error != null) ...[const SizedBox(height: 16), Notice(_error!, color: dangerRed, icon: Icons.error_outline)],
            const SizedBox(height: 24),
            FilledButton(
              onPressed: _activating ? null : _activate,
              child: _activating
                  ? const SizedBox(width: 24, height: 24, child: CircularProgressIndicator(strokeWidth: 3, color: Colors.white))
                  : const Text('Sí, soy yo. Activar'),
            ),
            const SizedBox(height: 12),
            OutlinedButton(
              onPressed: _activating
                  ? null
                  : () {
                      final messenger = ScaffoldMessenger.of(context);
                      Navigator.of(context).pop();
                      messenger.showSnackBar(const SnackBar(
                          content: Text('No actives un código que no es tuyo. Avisa a tu administrador para que lo cancele.')));
                    },
              child: const Text('No soy yo'),
            ),
          ],
        ]),
      ),
    );
  }
}
