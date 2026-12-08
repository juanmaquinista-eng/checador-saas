import 'package:intl/intl.dart';

const punchLabels = <String, String>{
  'entry': 'Entrada',
  'exit': 'Salida',
  'break_start': 'Salida a comer',
  'break_end': 'Regreso de comer',
};

const punchVerbs = <String, String>{
  'entry': 'Registrar entrada',
  'exit': 'Registrar salida',
  'break_start': 'Salir a comer',
  'break_end': 'Regresar de comer',
};

String punchLabel(String? type) => punchLabels[type] ?? (type ?? '');

/// «Entrada registrada», «Regreso de comer registrado»: the participle agrees with the noun.
String punchDoneLabel(String? type) =>
    '${punchLabel(type)} ${type == 'break_end' ? 'registrado' : 'registrada'}';

final _time = DateFormat('HH:mm', 'es_MX');
final _day = DateFormat("EEEE d 'de' MMMM", 'es_MX');
final _short = DateFormat("d MMM, HH:mm", 'es_MX');

DateTime? parseServerTime(Object? value) {
  if (value is! String || value.isEmpty) return null;
  return DateTime.tryParse(value)?.toLocal();
}

String timeOf(DateTime value) => _time.format(value);

String friendlyDate(DateTime value) {
  final now = DateTime.now();
  final today = DateTime(now.year, now.month, now.day);
  final day = DateTime(value.year, value.month, value.day);
  final diff = today.difference(day).inDays;
  if (diff == 0) return 'hoy a las ${_time.format(value)}';
  if (diff == 1) return 'ayer a las ${_time.format(value)}';
  return _short.format(value);
}

String longDay(DateTime value) {
  final text = _day.format(value);
  return text.isEmpty ? text : text[0].toUpperCase() + text.substring(1);
}

/// 1.2.10 > 1.2.9
int compareVersions(String a, String b) {
  List<int> parts(String v) => v.split(RegExp(r'[.+-]')).take(3).map((p) => int.tryParse(p) ?? 0).toList();
  final x = parts(a), y = parts(b);
  for (var i = 0; i < 3; i++) {
    final l = i < x.length ? x[i] : 0, r = i < y.length ? y[i] : 0;
    if (l != r) return l.compareTo(r);
  }
  return 0;
}
