/// 1.2.0 · Selfie de evidencia.
///
/// The camera's picture (720p or more) is turned into a small JPEG before it is signed: upright, the short side
/// 480 px, no metadata at all (no EXIF, so no GPS or phone model inside) and 40–80 KB. Its SHA-256 goes inside the
/// text the phone's hardware key signs ([punchMessageV2]), so the Hub can tell it is exactly the photo the employee
/// confirmed with huella, rostro o PIN.
library;

import 'dart:math' as math;
import 'dart:typed_data';

import 'package:crypto/crypto.dart';
import 'package:image/image.dart' as img;

/// The Hub refuses photos bigger than 300 KB or with a side under 240 / over 1280 px.
const int evidenceShortSide = 480;
const int evidenceMaxBytes = 240000;
const int evidenceMaxLongSide = 1280;

class EvidencePhoto {
  const EvidencePhoto(this.jpeg, this.sha256, this.width, this.height);
  final Uint8List jpeg;
  final String sha256; // lowercase hex, the value that is signed
  final int width;
  final int height;
}

class EvidencePhotoException implements Exception {
  const EvidencePhotoException(this.message);
  final String message;
  @override
  String toString() => message;
}

/// Pure function (runs in a background isolate via `compute`).
EvidencePhoto prepareEvidencePhoto(Uint8List raw) {
  final decoded = img.decodeImage(raw);
  if (decoded == null) throw const EvidencePhotoException('No se pudo leer la foto. Tómala de nuevo.');
  var image = img.bakeOrientation(decoded);
  final shortSide = math.min(image.width, image.height);
  if (shortSide < 240) throw const EvidencePhotoException('La cámara de este teléfono dio una foto demasiado pequeña.');
  if (shortSide > evidenceShortSide) {
    final portrait = image.height >= image.width;
    image = img.copyResize(image,
        width: portrait ? evidenceShortSide : null,
        height: portrait ? null : evidenceShortSide,
        interpolation: img.Interpolation.average);
  }
  final longSide = math.max(image.width, image.height);
  if (longSide > evidenceMaxLongSide) {
    // Very tall sensors: keep the centre (the face) within the size the Hub accepts.
    final portrait = image.height >= image.width;
    image = img.copyCrop(image,
        x: portrait ? 0 : (image.width - evidenceMaxLongSide) ~/ 2,
        y: portrait ? (image.height - evidenceMaxLongSide) ~/ 2 : 0,
        width: portrait ? image.width : evidenceMaxLongSide,
        height: portrait ? evidenceMaxLongSide : image.height);
  }
  image.exif = img.ExifData(); // nothing but pixels leaves the phone
  image.iccProfile = null;
  Uint8List jpeg = img.encodeJpg(image, quality: 72);
  for (final quality in const [62, 52, 42, 34]) {
    if (jpeg.length <= evidenceMaxBytes) break;
    jpeg = img.encodeJpg(image, quality: quality);
  }
  if (jpeg.length > evidenceMaxBytes) throw const EvidencePhotoException('La foto quedó demasiado grande. Tómala de nuevo.');
  return EvidencePhoto(jpeg, sha256.convert(jpeg).toString(), image.width, image.height);
}
