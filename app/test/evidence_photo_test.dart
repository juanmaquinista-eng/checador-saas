import 'dart:math';
import 'dart:typed_data';

import 'package:caneit_asistencia/src/core/device_key.dart';
import 'package:caneit_asistencia/src/core/evidence_photo.dart';
import 'package:crypto/crypto.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:image/image.dart' as img;

Uint8List cameraShot({int width = 1280, int height = 720, int orientation = 6}) {
  // A landscape sensor picture with EXIF orientation 6 (phone held upright) and some texture, like a real camera.
  final rnd = Random(7);
  final image = img.Image(width: width, height: height);
  for (final p in image) {
    p
      ..r = (p.x * 255 ~/ width + rnd.nextInt(40)) % 256
      ..g = (p.y * 255 ~/ height + rnd.nextInt(40)) % 256
      ..b = rnd.nextInt(256);
  }
  image.exif.imageIfd['Orientation'] = orientation;
  image.exif.imageIfd['Model'] = 'Telefono de prueba';
  return img.encodeJpg(image, quality: 92);
}

void main() {
  test('la firma v2 es el mismo texto que verifica el Hub 0.9.3', () {
    // Same values as app/device_keys.py → punch_message_v2.
    expect(punchMessageV2(42, 'k-abc', 'entry', 28.70001, -106.10001, 'ABCDEF'),
        'caneit-punch-v2\n42\nk-abc\nentry\n28.700010\n-106.100010\nabcdef');
    expect(punchMessageV2(7, 'k', 'exit', 1, 2, null), 'caneit-punch-v2\n7\nk\nexit\n1.000000\n2.000000\n');
  });

  test('la selfie queda derecha, de 480 px, sin metadatos y con su huella', () {
    final photo = prepareEvidencePhoto(cameraShot());
    expect(photo.width, 480); // rotated upright by the EXIF orientation: portrait
    expect(photo.height, 853);
    expect(photo.jpeg.length, lessThanOrEqualTo(evidenceMaxBytes));
    expect(photo.jpeg.length, greaterThan(4000));
    expect(photo.sha256, sha256.convert(photo.jpeg).toString());
    final back = img.decodeJpg(photo.jpeg)!;
    expect(back.width, 480);
    expect(back.exif.isEmpty, isTrue); // no orientation, phone model or GPS inside
  });

  test('una foto pequeña se conserva y una que no es imagen se rechaza', () {
    final small = prepareEvidencePhoto(cameraShot(width: 640, height: 480, orientation: 1));
    expect([small.width, small.height], [640, 480]);
    expect(() => prepareEvidencePhoto(Uint8List.fromList(List.filled(500, 7))), throwsA(isA<EvidencePhotoException>()));
    expect(() => prepareEvidencePhoto(cameraShot(width: 200, height: 150, orientation: 1)), throwsA(isA<EvidencePhotoException>()));
  });
}
