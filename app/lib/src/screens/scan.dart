import 'package:material_ui/material_ui.dart';
import 'package:mobile_scanner/mobile_scanner.dart';

import '../core/activation_link.dart';
import '../theme.dart';

class ScanScreen extends StatefulWidget {
  const ScanScreen({super.key});
  @override
  State<ScanScreen> createState() => _ScanScreenState();
}

class _ScanScreenState extends State<ScanScreen> {
  final controller = MobileScannerController(formats: const [BarcodeFormat.qrCode], detectionSpeed: DetectionSpeed.normal);
  String? _error;
  String? _lastBad;
  bool _done = false;

  void _onDetect(BarcodeCapture capture) {
    if (_done) return;
    for (final barcode in capture.barcodes) {
      final value = barcode.rawValue;
      if (value == null || value == _lastBad) continue;
      try {
        final data = parseActivation(value);
        _done = true;
        Navigator.of(context).pop(data);
        return;
      } on ActivationLinkError catch (e) {
        _lastBad = value;
        setState(() => _error = e.message);
      }
    }
  }

  @override
  void dispose() {
    controller.dispose();
    super.dispose();
  }

  @override
  Widget build(BuildContext context) {
    return Scaffold(
      backgroundColor: Colors.black,
      appBar: AppBar(
        backgroundColor: Colors.black,
        foregroundColor: Colors.white,
        title: const Text('Escanear código QR'),
        actions: [
          IconButton(tooltip: 'Linterna', onPressed: () => controller.toggleTorch(), icon: const Icon(Icons.flashlight_on_outlined)),
        ],
      ),
      body: Stack(fit: StackFit.expand, children: [
        MobileScanner(
          controller: controller,
          onDetect: _onDetect,
          errorBuilder: (context, error) => _CameraError(error: error),
        ),
        IgnorePointer(
          child: Center(
            child: Container(
              width: 250,
              height: 250,
              decoration: BoxDecoration(border: Border.all(color: Colors.white, width: 3), borderRadius: BorderRadius.circular(24)),
            ),
          ),
        ),
        Positioned(
          left: 20,
          right: 20,
          bottom: 36,
          child: Container(
            padding: const EdgeInsets.all(14),
            decoration: BoxDecoration(color: Colors.black.withValues(alpha: .7), borderRadius: BorderRadius.circular(14)),
            child: Text(_error ?? 'Apunta al código QR del correo de invitación. Se lee solo.',
                textAlign: TextAlign.center,
                style: TextStyle(color: _error == null ? Colors.white : onDarkError, fontSize: 15, height: 1.35)),
          ),
        ),
      ]),
    );
  }
}

class _CameraError extends StatelessWidget {
  const _CameraError({required this.error});
  final MobileScannerException error;
  @override
  Widget build(BuildContext context) {
    final denied = error.errorCode == MobileScannerErrorCode.permissionDenied;
    return Container(
      color: Colors.black,
      padding: const EdgeInsets.all(28),
      alignment: Alignment.center,
      child: Text(
        denied
            ? 'La app necesita la cámara para leer el código QR. Permite el acceso en Ajustes, o regresa y usa una captura del correo.'
            : 'No se pudo abrir la cámara. Regresa y usa una captura del correo o escribe el código.',
        textAlign: TextAlign.center,
        style: const TextStyle(color: Colors.white, fontSize: 16, height: 1.4),
      ),
    );
  }
}
