import 'dart:io';

import 'package:caneit_asistencia/src/core/pinning.dart';
import 'package:flutter_test/flutter_test.dart';

void main() {
  for (final kind in ['ec', 'rsa']) {
    test('la huella SPKI coincide con la que calcula el Hub ($kind)', () {
      final der = File('test/fixtures/$kind.der').readAsBytesSync();
      final expected = File('test/fixtures/$kind.pin').readAsStringSync().trim();
      expect(spkiPin(der), expected);
    });
  }

  test('un certificado truncado no pasa', () {
    final der = File('test/fixtures/ec.der').readAsBytesSync();
    expect(() => spkiPin(der.sublist(0, 40)), throwsFormatException);
  });
}
