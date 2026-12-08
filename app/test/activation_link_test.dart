import 'package:caneit_asistencia/src/core/activation_link.dart';
import 'package:caneit_asistencia/src/core/labels.dart';
import 'package:flutter_test/flutter_test.dart';

const pin = 'n4bQgYhMfWWaL+qgxVrQFaO/TxsrC4Is0V1sFbDwCgg=';

void main() {
  group('QR y enlaces', () {
    test('enlace https del QR (túnel, sin huella)', () {
      final d = parseActivation('https://asistencia.empresa.com/activar#c=K7QM-3XRT-ABCD-EFGH-JKLM');
      expect(d.server.toString(), 'https://asistencia.empresa.com');
      expect(d.code, 'K7QM3XRTABCDEFGHJKLM');
      expect(d.displayCode, 'K7QM-3XRT-ABCD-EFGH-JKLM');
      expect(d.pins, isEmpty);
      expect(d.serverLabel, 'asistencia.empresa.com');
    });

    test('enlace con puerto y huella del certificado', () {
      final encoded = Uri.encodeComponent(pin);
      final d = parseActivation('https://200.10.20.30:8443/activar#c=K7QM-3XRT-ABCD-EFGH-JKLM&k=$encoded');
      expect(d.server.toString(), 'https://200.10.20.30:8443');
      expect(d.pins, [pin]);
      expect(d.serverLabel, '200.10.20.30:8443');
    });

    test('enlace de la app abierto desde la página /activar', () {
      final d = parseActivation('caneitasistencia://activar?u=https%3A%2F%2Fasistencia.empresa.com&c=K7QM-3XRT-ABCD-EFGH-JKLM&k=${Uri.encodeComponent(pin)}');
      expect(d.server.host, 'asistencia.empresa.com');
      expect(d.pins, [pin]);
    });

    test('enlace de iPhone sin código: abre la captura con la dirección ya escrita (1.1.0)', () {
      final d = parseActivation('caneitasistencia://activar?u=https%3A%2F%2F192.168.1.20%3A8443&k=${Uri.encodeComponent(pin)}');
      expect(d.needsCode, isTrue);
      expect(d.serverLabel, '192.168.1.20:8443');
      final typed = parseManual('192.168.1.20:8443', 'k7qm 3xrt abcd efgh jklm', prefill: d);
      expect(typed.needsCode, isFalse);
      expect(typed.pins, [pin]);
      // Si cambian la dirección, la huella del enlace ya no aplica.
      expect(parseManual('otra.empresa.com', 'K7QM3XRTABCDEFGHJKLM', prefill: d).pins, isEmpty);
    });

    test('rechaza QR ajenos, http y códigos incompletos', () {
      for (final bad in [
        'https://otra-cosa.com/pagina',
        'http://asistencia.empresa.com/activar#c=K7QM-3XRT-ABCD-EFGH-JKLM',
        'https://asistencia.empresa.com/activar#c=K7QM-3XRT',
        'https://asistencia.empresa.com/activar#c=K7QM-3XRT-ABCD-EFGH-JKL0',  // 0 no está en el alfabeto
        'WIFI:S:Oficina;T:WPA;P:secreto;;',
        'texto cualquiera',
        'caneitasistencia://otra?u=https%3A%2F%2Fx.com&c=K7QM3XRTABCDEFGHJKLM',
        'https://asistencia.empresa.com/activar#c=K7QM-3XRT-ABCD-EFGH-JKLM&k=corta',
      ]) {
        expect(() => parseActivation(bad), throwsA(isA<ActivationLinkError>()), reason: bad);
      }
    });

    test('captura manual', () {
      final d = parseManual(' Asistencia.Empresa.com/ ', 'k7qm 3xrt abcd efgh jklm');
      expect(d.server.toString(), 'https://asistencia.empresa.com');
      expect(d.code, 'K7QM3XRTABCDEFGHJKLM');
      expect(() => parseManual('http://x.com', 'K7QM3XRTABCDEFGHJKLM'), throwsA(isA<ActivationLinkError>()));
      expect(() => parseManual('x.com', 'K7QM3XRT'), throwsA(isA<ActivationLinkError>()));
      expect(parseManual('192.168.1.20:8443', 'K7QM3XRTABCDEFGHJKLM').server.port, 8443);
    });
  });

  test('comparación de versiones', () {
    expect(compareVersions('1.0.0', '1.0.0'), 0);
    expect(compareVersions('1.2.10', '1.2.9'), greaterThan(0));
    expect(compareVersions('1.0.0+3', '1.0.1'), lessThan(0));
  });
}
