/// Gets a fresh, precise location for a punch, explaining every problem in plain words.
library;

import 'dart:async';
import 'dart:io';

import 'package:geolocator/geolocator.dart';

class LocationProblem implements Exception {
  const LocationProblem(this.message, {this.canOpenSettings = false, this.appSettings = false});
  final String message;
  final bool canOpenSettings;
  final bool appSettings;
  @override
  String toString() => message;
}

class Fix {
  const Fix(this.latitude, this.longitude, this.accuracy, this.mocked);
  final double latitude;
  final double longitude;
  final double accuracy;
  final bool mocked;
}

Future<void> ensureLocationPermission() async {
  if (!await Geolocator.isLocationServiceEnabled()) {
    throw const LocationProblem('La ubicación del teléfono está apagada. Enciéndela para checar.', canOpenSettings: true);
  }
  var permission = await Geolocator.checkPermission();
  if (permission == LocationPermission.denied) {
    permission = await Geolocator.requestPermission();
  }
  if (permission == LocationPermission.denied) {
    throw const LocationProblem('Para checar, la app necesita tu ubicación. Toca «Checar» otra vez y elige «Permitir».');
  }
  if (permission == LocationPermission.deniedForever) {
    throw const LocationProblem(
        'El permiso de ubicación está bloqueado para esta app. Ábrelo en Ajustes y elige «Permitir mientras se usa la app».',
        canOpenSettings: true,
        appSettings: true);
  }
  if (Platform.isIOS || Platform.isAndroid) {
    final accuracy = await Geolocator.getLocationAccuracy();
    if (accuracy == LocationAccuracyStatus.reduced) {
      throw const LocationProblem(
          'La app tiene solo la ubicación aproximada. Activa «Ubicación precisa» para esta app en Ajustes.',
          canOpenSettings: true,
          appSettings: true);
    }
  }
}

/// Listens to the GPS until the accuracy is good enough or [timeout] passes, and returns the best reading.
/// Readings older than 15 s (cached by the phone) are ignored.
Future<Fix> acquireFix({required double maxAccuracy, Duration timeout = const Duration(seconds: 25),
    void Function(double accuracy)? onProgress}) async {
  await ensureLocationPermission();
  final settings = Platform.isAndroid
      ? AndroidSettings(accuracy: LocationAccuracy.best, distanceFilter: 0, intervalDuration: const Duration(seconds: 1))
      : Platform.isIOS
          ? AppleSettings(accuracy: LocationAccuracy.best, distanceFilter: 0, pauseLocationUpdatesAutomatically: false)
          : const LocationSettings(accuracy: LocationAccuracy.best);
  final good = maxAccuracy < 15 ? maxAccuracy : 15.0;
  final started = DateTime.now();
  Position? best;
  final completer = Completer<Fix>();
  late final StreamSubscription<Position> subscription;
  Timer? timer;

  void finish() {
    if (completer.isCompleted) return;
    timer?.cancel();
    subscription.cancel();
    if (best == null) {
      completer.completeError(const LocationProblem(
          'No se pudo obtener tu ubicación. Sal a un lugar abierto o cerca de una ventana e inténtalo de nuevo.'));
    } else {
      completer.complete(Fix(best!.latitude, best!.longitude, best!.accuracy, best!.isMocked));
    }
  }

  subscription = Geolocator.getPositionStream(locationSettings: settings).listen((position) {
    final age = DateTime.now().difference(position.timestamp).abs();
    if (age > const Duration(seconds: 15)) return;
    if (best == null || position.accuracy < best!.accuracy) best = position;
    onProgress?.call(best!.accuracy);
    final waited = DateTime.now().difference(started);
    if (best!.accuracy <= good || (waited > const Duration(seconds: 6) && best!.accuracy <= maxAccuracy)) finish();
  }, onError: (Object error) {
    if (!completer.isCompleted) {
      timer?.cancel();
      subscription.cancel();
      completer.completeError(error is LocationServiceDisabledException
          ? const LocationProblem('La ubicación del teléfono está apagada. Enciéndela para checar.', canOpenSettings: true)
          : const LocationProblem('No se pudo leer el GPS. Inténtalo de nuevo.'));
    }
  });
  timer = Timer(timeout, finish);
  return completer.future;
}

Future<void> openLocationSettings({bool app = false}) async {
  if (app) {
    await Geolocator.openAppSettings();
  } else {
    await Geolocator.openLocationSettings();
  }
}
