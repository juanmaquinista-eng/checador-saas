import 'package:image_picker/image_picker.dart';
import 'package:material_ui/material_ui.dart';
import 'package:mobile_scanner/mobile_scanner.dart';

import '../app_state.dart';
import '../core/activation_link.dart';
import '../theme.dart';
import 'confirm.dart';
import 'manual_code.dart';
import 'scan.dart';

class WelcomeScreen extends StatefulWidget {
  const WelcomeScreen({super.key});
  @override
  State<WelcomeScreen> createState() => _WelcomeScreenState();
}

class _WelcomeScreenState extends State<WelcomeScreen> {
  bool _busy = false;

  @override
  void initState() {
    super.initState();
    WidgetsBinding.instance.addPostFrameCallback((_) {
      final app = AppScope.read(context);
      final pending = app.takePendingLink();
      if (pending != null) _confirm(pending);
      app.activationLinks.listen((_) {
        final link = app.takePendingLink();
        if (link != null && mounted) _confirm(link);
      });
    });
  }

  Future<void> _confirm(ActivationData data) async {
    var ready = data;
    if (data.needsCode) {
      final typed = await Navigator.of(context)
          .push<ActivationData>(MaterialPageRoute(builder: (_) => ManualCodeScreen(prefill: data)));
      if (typed == null || !mounted) return;
      ready = typed;
    }
    await Navigator.of(context).push(MaterialPageRoute<void>(builder: (_) => ConfirmScreen(data: ready)));
  }

  Future<void> _scan() async {
    final data = await Navigator.of(context).push<ActivationData>(MaterialPageRoute(builder: (_) => const ScanScreen()));
    if (data != null && mounted) _confirm(data);
  }

  Future<void> _manual() async {
    final data = await Navigator.of(context).push<ActivationData>(MaterialPageRoute(builder: (_) => const ManualCodeScreen()));
    if (data != null && mounted) _confirm(data);
  }

  Future<void> _fromImage() async {
    final messenger = ScaffoldMessenger.of(context);
    setState(() => _busy = true);
    final controller = MobileScannerController(autoStart: false, formats: const [BarcodeFormat.qrCode]);
    try {
      final picked = await ImagePicker().pickImage(source: ImageSource.gallery);
      if (picked == null) return;
      final capture = await controller.analyzeImage(picked.path);
      final value = capture?.barcodes.map((b) => b.rawValue).whereType<String>().firstOrNull;
      if (value == null) {
        messenger.showSnackBar(const SnackBar(content: Text('No se encontró un código QR en esa imagen. Usa una captura donde se vea completo.')));
        return;
      }
      _confirm(parseActivation(value));
    } on ActivationLinkError catch (e) {
      messenger.showSnackBar(SnackBar(content: Text(e.message)));
    } catch (_) {
      messenger.showSnackBar(const SnackBar(content: Text('No se pudo leer la imagen.')));
    } finally {
      await controller.dispose();
      if (mounted) setState(() => _busy = false);
    }
  }

  @override
  Widget build(BuildContext context) {
    final app = AppScope.of(context);
    return Scaffold(
      body: SafeArea(
        child: ListView(
          padding: const EdgeInsets.fromLTRB(24, 32, 24, 24),
          children: [
            const Align(alignment: Alignment.centerLeft, child: BrandMark()),
            const SizedBox(height: 28),
            const Text('Te damos la bienvenida a CANE-IT Asistencia', style: TextStyle(fontSize: 26, fontWeight: FontWeight.w800, color: ink, height: 1.2)),
            const SizedBox(height: 12),
            const Text('Para empezar, escanea el código QR que tu empresa te envió por correo. No necesitas usuario ni contraseña.',
                style: TextStyle(fontSize: 16, color: muted, height: 1.45)),
            if (app.endedMessage != null) ...[
              const SizedBox(height: 20),
              Notice('${app.endedMessage}', color: dangerRed, icon: Icons.lock_outline),
            ],
            if (app.linkError != null) ...[
              const SizedBox(height: 20),
              Notice(app.linkError!, color: dangerRed, icon: Icons.link_off),
            ],
            const SizedBox(height: 32),
            FilledButton.icon(
              onPressed: _busy ? null : _scan,
              icon: const Icon(Icons.qr_code_scanner, size: 26),
              label: const Text('Escanear código QR'),
            ),
            const SizedBox(height: 12),
            OutlinedButton.icon(
              onPressed: _busy ? null : _fromImage,
              icon: const Icon(Icons.image_outlined),
              label: const Text('Usar una captura del correo'),
            ),
            const SizedBox(height: 12),
            OutlinedButton.icon(
              onPressed: _busy ? null : _manual,
              icon: const Icon(Icons.keyboard_outlined),
              label: const Text('Escribir el código'),
            ),
            const SizedBox(height: 28),
            const Notice(
              '¿Abriste el correo en este mismo teléfono? Toca el botón «Activar en este teléfono» del correo y la app se configura sola.',
              color: brandBlue,
              icon: Icons.mark_email_read_outlined,
            ),
          ],
        ),
      ),
    );
  }
}
