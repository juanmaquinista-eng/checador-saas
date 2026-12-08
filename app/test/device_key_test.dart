import 'package:caneit_asistencia/src/core/device_key.dart';
import 'package:flutter/services.dart';
import 'package:flutter_test/flutter_test.dart';

void main() {
  TestWidgetsFlutterBinding.ensureInitialized();
  const channel = MethodChannel('mx.caneit.asistencia/device_key');

  test('el mensaje firmado es el mismo que verifica el Hub', () {
    // Same values as tests/test_v092_device_key.py → punch_message on the Hub.
    expect(punchMessage(42, 'k-abc', 'entry', 28.70001, -106.10001),
        'caneit-punch-v1\n42\nk-abc\nentry\n28.700010\n-106.100010');
    expect(punchMessage(7, 'k', 'exit', 1.0000004, -0.0000005), 'caneit-punch-v1\n7\nk\nexit\n1.000000\n-0.000000');
  });

  test('sin bloqueo de pantalla se explica qué hacer', () async {
    TestDefaultBinaryMessengerBinding.instance.defaultBinaryMessenger
        .setMockMethodCallHandler(channel, (call) async => {'error': 'NO_LOCK'});
    await expectLater(devicePublicKey(), throwsA(isA<DeviceKeyException>().having((e) => e.message, 'message', contains('bloqueo'))));
  });

  test('la firma y el método llegan del sistema', () async {
    TestDefaultBinaryMessengerBinding.instance.defaultBinaryMessenger.setMockMethodCallHandler(channel, (call) async {
      expect(call.method, 'sign');
      expect((call.arguments as Map)['message'], 'm');
      return {'signature': 'c2ln', 'method': 'device_credential'};
    });
    final signed = await signWithDeviceKey('m', title: 't');
    expect(signed.signature, 'c2ln');
    expect(signed.method, 'device_credential');
  });

  test('cancelar no es un error', () async {
    TestDefaultBinaryMessengerBinding.instance.defaultBinaryMessenger
        .setMockMethodCallHandler(channel, (call) async => {'error': 'CANCELLED'});
    await expectLater(signWithDeviceKey('m', title: 't'), throwsA(isA<DeviceKeyException>().having((e) => e.cancelled, 'cancelled', true)));
  });
}
