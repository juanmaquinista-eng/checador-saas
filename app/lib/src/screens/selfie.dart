/// 1.2.0 · Takes the evidence selfie with the FRONT camera only. There is no gallery and no switch to the rear
/// camera: the photo is always taken live, inside the app, at the moment of the punch.
library;

import 'dart:io';

import 'package:camera/camera.dart';
import 'package:flutter/foundation.dart';
import 'package:geolocator/geolocator.dart';
import 'package:material_ui/material_ui.dart';

import '../core/evidence_photo.dart';

/// What the screen returns. `null` from the route means the employee cancelled the punch.
class SelfieResult {
  const SelfieResult.photo(EvidencePhoto this.photo) : skipped = false;
  const SelfieResult.skipped() : photo = null, skipped = true;
  final EvidencePhoto? photo;
  final bool skipped;
}

class SelfieScreen extends StatefulWidget {
  const SelfieScreen({super.key, required this.required, required this.punchLabel});

  /// When the company requires the photo there is no «Checar sin foto».
  final bool required;
  final String punchLabel;

  @override
  State<SelfieScreen> createState() => _SelfieScreenState();
}

enum _Problem { noFrontCamera, denied, failed }

class _SelfieScreenState extends State<SelfieScreen> with WidgetsBindingObserver {
  CameraController? _controller;
  CameraDescription? _front;
  _Problem? _problem;
  String? _error;
  bool _taking = false;

  @override
  void initState() {
    super.initState();
    WidgetsBinding.instance.addObserver(this);
    _start();
  }

  @override
  void dispose() {
    WidgetsBinding.instance.removeObserver(this);
    _controller?.dispose();
    super.dispose();
  }

  @override
  void didChangeAppLifecycleState(AppLifecycleState state) {
    // The camera permission dialog also makes the app «inactive»: while the camera is still opening, nothing is
    // closed or reopened here, or two cameras would be opened at once (low-end phones allow only one).
    if (_starting) return;
    final controller = _controller;
    if (state == AppLifecycleState.inactive || state == AppLifecycleState.paused) {
      if (controller == null) return;
      _controller = null;
      controller.dispose();
      if (mounted) setState(() {});
    } else if (state == AppLifecycleState.resumed && controller == null && (_problem == null || _openedSettings)) {
      // Back from another app (the camera was closed above) or from Ajustes. After a denied permission the screen
      // waits for the employee: reopening here would ask for the permission again in an endless loop.
      _openedSettings = false;
      _start();
    }
  }

  bool _openedSettings = false;

  bool _starting = false;

  Future<void> _start() async {
    if (_starting) return;
    _starting = true;
    if (_problem != null || _error != null) {
      setState(() {
        _problem = null;
        _error = null;
      });
    }
    try {
      _front ??= (await availableCameras()).where((c) => c.lensDirection == CameraLensDirection.front).firstOrNull;
      if (_front == null) {
        if (mounted) setState(() => _problem = _Problem.noFrontCamera);
        return;
      }
      // 480p is all the evidence photo needs (it is reduced to 480 px anyway): less memory and a faster photo on
      // low-end phones than asking the sensor for 720p or more.
      final controller = CameraController(_front!, ResolutionPreset.medium,
          enableAudio: false, imageFormatGroup: ImageFormatGroup.jpeg);
      await controller.initialize();
      try {
        await controller.setFlashMode(FlashMode.off);
      } on CameraException {
        // Front cameras usually have no flash.
      }
      if (!mounted) {
        await controller.dispose();
        return;
      }
      setState(() => _controller = controller);
    } on CameraException catch (e) {
      if (!mounted) return;
      final denied = e.code.startsWith('CameraAccessDenied') || e.code == 'CameraAccessRestricted';
      setState(() {
        _problem = denied ? _Problem.denied : _Problem.failed;
        _error = e.description;
      });
    } finally {
      _starting = false;
    }
  }

  Future<void> _take() async {
    final controller = _controller;
    if (controller == null || !controller.value.isInitialized || _taking) return;
    setState(() => _taking = true);
    try {
      final file = await controller.takePicture();
      final raw = await file.readAsBytes();
      // The camera leaves the full-size picture in the app's cache: erase it right away (it is the employee's face
      // and, on a phone with little storage, every punch would leave another file behind).
      try {
        await File(file.path).delete();
      } on FileSystemException {
        // Already gone.
      }
      final photo = await compute(prepareEvidencePhoto, raw);
      if (mounted) Navigator.of(context).pop(SelfieResult.photo(photo));
    } on EvidencePhotoException catch (e) {
      if (mounted) {
        setState(() => _taking = false);
        ScaffoldMessenger.of(context).showSnackBar(SnackBar(content: Text(e.message)));
      }
    } on CameraException catch (e) {
      if (mounted) {
        setState(() => _taking = false);
        ScaffoldMessenger.of(context).showSnackBar(
            SnackBar(content: Text('No se pudo tomar la foto${e.description == null ? '' : ': ${e.description}'}. Inténtalo de nuevo.')));
      }
    }
  }

  void _skip() => Navigator.of(context).pop(const SelfieResult.skipped());

  @override
  Widget build(BuildContext context) {
    final controller = _controller;
    return Scaffold(
      backgroundColor: Colors.black,
      appBar: AppBar(
        backgroundColor: Colors.black,
        foregroundColor: Colors.white,
        title: Text('Foto de evidencia · ${widget.punchLabel}'),
      ),
      body: SafeArea(
        child: _problem != null
            ? _problemView()
            : Column(children: [
                Expanded(
                  child: Center(
                    child: controller == null || !controller.value.isInitialized
                        ? const CircularProgressIndicator(color: Colors.white)
                        : _Preview(controller: controller),
                  ),
                ),
                const Padding(
                  padding: EdgeInsets.fromLTRB(28, 12, 28, 6),
                  child: Text('Mira a la cámara y toca el botón.',
                      textAlign: TextAlign.center, style: TextStyle(color: Colors.white, fontSize: 18, fontWeight: FontWeight.w700)),
                ),
                const Padding(
                  padding: EdgeInsets.fromLTRB(28, 0, 28, 14),
                  child: Text('La foto se guarda como evidencia de esta checada en el servidor de tu empresa. No se usa para reconocimiento facial.',
                      textAlign: TextAlign.center, style: TextStyle(color: Color(0xFFB9C3D3), fontSize: 13, height: 1.4)),
                ),
                Semantics(
                  button: true,
                  label: 'Tomar foto',
                  child: GestureDetector(
                    onTap: _taking ? null : _take,
                    child: Container(
                      width: 78,
                      height: 78,
                      decoration: BoxDecoration(shape: BoxShape.circle, border: Border.all(color: Colors.white, width: 5)),
                      padding: const EdgeInsets.all(5),
                      child: _taking
                          ? const CircularProgressIndicator(color: Colors.white, strokeWidth: 4)
                          : Container(decoration: const BoxDecoration(color: Colors.white, shape: BoxShape.circle)),
                    ),
                  ),
                ),
                SizedBox(
                  height: 56,
                  child: widget.required
                      ? null
                      : TextButton(
                          onPressed: _taking ? null : _skip,
                          style: TextButton.styleFrom(foregroundColor: const Color(0xFFB9C3D3)),
                          child: const Text('Checar sin foto'),
                        ),
                ),
              ]),
      ),
    );
  }

  Widget _problemView() {
    final (title, text) = switch (_problem!) {
      _Problem.noFrontCamera => ('Sin cámara frontal', 'Este teléfono no tiene cámara frontal disponible.'),
      _Problem.denied => ('Permite la cámara', 'Para checar, tu empresa pide una foto de evidencia. Permite el uso de la cámara para CANE-IT Asistencia en Ajustes del teléfono.'),
      _Problem.failed => ('No se pudo abrir la cámara', 'Cierra otras apps que estén usando la cámara e inténtalo de nuevo.${_error == null ? '' : '\n($_error)'}'),
    };
    return Padding(
      padding: const EdgeInsets.all(28),
      child: Column(mainAxisAlignment: MainAxisAlignment.center, crossAxisAlignment: CrossAxisAlignment.stretch, children: [
        const Icon(Icons.no_photography_outlined, color: Colors.white, size: 56),
        const SizedBox(height: 18),
        Text(title, textAlign: TextAlign.center, style: const TextStyle(color: Colors.white, fontSize: 22, fontWeight: FontWeight.w800)),
        const SizedBox(height: 10),
        Text(text, textAlign: TextAlign.center, style: const TextStyle(color: Color(0xFFD5DCE7), fontSize: 16, height: 1.4)),
        const SizedBox(height: 26),
        if (_problem == _Problem.denied)
          FilledButton(
              onPressed: () {
                _openedSettings = true;
                Geolocator.openAppSettings();
              },
              child: const Text('Abrir ajustes'))
        else if (_problem == _Problem.failed)
          FilledButton(onPressed: _start, child: const Text('Intentar de nuevo')),
        if (!widget.required) ...[
          const SizedBox(height: 10),
          OutlinedButton(
            onPressed: _skip,
            style: OutlinedButton.styleFrom(foregroundColor: Colors.white, side: const BorderSide(color: Color(0xFF55627A))),
            child: const Text('Checar sin foto'),
          ),
        ],
        const SizedBox(height: 10),
        TextButton(
          onPressed: () => Navigator.of(context).pop(),
          style: TextButton.styleFrom(foregroundColor: const Color(0xFFB9C3D3)),
          child: const Text('Cancelar checada'),
        ),
      ]),
    );
  }
}

/// Live preview in an oval, mirrored like a mirror (the saved photo is not mirrored).
class _Preview extends StatelessWidget {
  const _Preview({required this.controller});
  final CameraController controller;

  @override
  Widget build(BuildContext context) {
    final ratio = controller.value.aspectRatio; // landscape ratio from the sensor
    return LayoutBuilder(builder: (context, box) {
      final width = (box.maxWidth * .78).clamp(200.0, 380.0);
      final height = (width * 4 / 3).clamp(0.0, box.maxHeight * .95);
      return SizedBox(
        width: width,
        height: height,
        child: ClipOval(
          child: FittedBox(
            fit: BoxFit.cover,
            child: SizedBox(width: 1000, height: 1000 * ratio, child: CameraPreview(controller)),
          ),
        ),
      );
    });
  }
}
