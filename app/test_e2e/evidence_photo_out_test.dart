// Writes a selfie processed exactly as the app does (prepareEvidencePhoto) so the Hub's end-to-end test sends
// real app output. Run: CANEIT_PHOTO_OUT=/tmp/selfie.jpg flutter test test_e2e/evidence_photo_out_test.dart
import 'dart:io';
import 'dart:math';

import 'package:caneit_asistencia/src/core/evidence_photo.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:image/image.dart' as img;

void main() {
  final out = Platform.environment['CANEIT_PHOTO_OUT'];
  test('foto de evidencia para la prueba punta a punta', () {
    final rnd = Random(3);
    final shot = img.Image(width: 1280, height: 720);
    for (final p in shot) {
      p
        ..r = (120 + rnd.nextInt(90)) % 256
        ..g = (p.x ~/ 6 + rnd.nextInt(40)) % 256
        ..b = (p.y ~/ 4 + rnd.nextInt(40)) % 256;
    }
    shot.exif.imageIfd['Orientation'] = 6;
    final photo = prepareEvidencePhoto(img.encodeJpg(shot, quality: 90));
    stdout.writeln('selfie ${photo.width}x${photo.height} ${photo.jpeg.length} bytes sha256=${photo.sha256}');
    if (out != null) File(out).writeAsBytesSync(photo.jpeg);
  });
}
