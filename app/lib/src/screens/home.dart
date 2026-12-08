import 'dart:convert';
import 'dart:math';

import 'package:material_ui/material_ui.dart';

import '../app_state.dart';
import '../core/api.dart';
import '../core/device_key.dart';
import '../core/evidence_photo.dart';
import '../core/labels.dart';
import '../core/location.dart';
import '../theme.dart';
import 'account.dart';
import 'history.dart';
import 'privacy.dart';
import 'selfie.dart';

class HomeShell extends StatefulWidget {
  const HomeShell({super.key});
  @override
  State<HomeShell> createState() => _HomeShellState();
}

class _HomeShellState extends State<HomeShell> with WidgetsBindingObserver {
  int _tab = 0;
  final _historyKey = GlobalKey<HistoryTabState>();

  @override
  void initState() {
    super.initState();
    WidgetsBinding.instance.addObserver(this);
    WidgetsBinding.instance.addPostFrameCallback((_) => _refresh(quiet: true));
  }

  @override
  void dispose() {
    WidgetsBinding.instance.removeObserver(this);
    super.dispose();
  }

  @override
  void didChangeAppLifecycleState(AppLifecycleState state) {
    if (state == AppLifecycleState.resumed) _refresh(quiet: true);
  }

  Future<void> _refresh({bool quiet = false}) async {
    final app = AppScope.read(context);
    try {
      await app.sessions.refreshProfile();
      if (mounted) setState(() {});
    } on SessionEndedException catch (e) {
      await app.sessionEnded(e.message);
    } on ApiException catch (e) {
      if (!quiet && mounted) ScaffoldMessenger.of(context).showSnackBar(SnackBar(content: Text(e.message)));
    }
  }

  @override
  Widget build(BuildContext context) {
    final app = AppScope.of(context);
    final profile = app.sessions.current?.profile ?? const <String, dynamic>{};
    final privacy = profile['privacy'] is Map ? Map<String, dynamic>.from(profile['privacy'] as Map) : const <String, dynamic>{};
    if (privacy['required'] == true && privacy['accepted'] != true) {
      return PrivacyScreen(notice: '${privacy['text'] ?? ''}', onAccepted: () => setState(() {}));
    }
    final company = (profile['company'] as String?)?.trim();
    return Scaffold(
      appBar: AppBar(
        title: Text(company == null || company.isEmpty ? 'CANE-IT Asistencia' : company,
            style: const TextStyle(fontWeight: FontWeight.w800, fontSize: 19)),
      ),
      body: IndexedStack(index: _tab, children: [
        CheckTab(onRefresh: _refresh, onPunched: () => _historyKey.currentState?.reload()),
        HistoryTab(key: _historyKey),
        const AccountTab(),
      ]),
      bottomNavigationBar: NavigationBar(
        selectedIndex: _tab,
        onDestinationSelected: (i) {
          setState(() => _tab = i);
          if (i == 1) _historyKey.currentState?.reload();
        },
        destinations: const [
          NavigationDestination(icon: Icon(Icons.fingerprint), label: 'Checar'),
          NavigationDestination(icon: Icon(Icons.history), label: 'Historial'),
          NavigationDestination(icon: Icon(Icons.person_outline), label: 'Mi cuenta'),
        ],
      ),
    );
  }
}

IconData punchIcon(String type) => switch (type) {
      'entry' => Icons.login,
      'exit' => Icons.logout,
      'break_start' => Icons.restaurant_outlined,
      _ => Icons.work_outline,
    };

class CheckTab extends StatefulWidget {
  const CheckTab({super.key, required this.onRefresh, required this.onPunched});
  final Future<void> Function({bool quiet}) onRefresh;
  final VoidCallback onPunched;
  @override
  State<CheckTab> createState() => _CheckTabState();
}

class _PendingKey {
  _PendingKey(this.key, this.created);
  final String key;
  final DateTime created;
}

class _CheckTabState extends State<CheckTab> {
  final Map<String, _PendingKey> _pending = {};
  bool _busy = false;

  String _keyFor(String type) {
    final existing = _pending[type];
    if (existing != null && DateTime.now().difference(existing.created) < const Duration(minutes: 3)) return existing.key;
    final random = Random.secure();
    final key = 'app-$type-${DateTime.now().millisecondsSinceEpoch}-${List.generate(8, (_) => random.nextInt(36).toRadixString(36)).join()}';
    _pending[type] = _PendingKey(key, DateTime.now());
    return key;
  }

  Future<void> _punch(String type) async {
    if (_busy) return;
    final app = AppScope.read(context);
    final profile = app.sessions.current!.profile;
    setState(() => _busy = true);
    try {
      // 1.1.0: the punch is signed with the phone's hardware key right after the GPS reading (huella, rostro o PIN).
      final mustSign = profile['require_device_auth'] == true || profile['device_key_registered'] == true;
      final sessionId = (profile['session_id'] as num?)?.toInt();
      if (!mounted) return;
      final maxAccuracy = (profile['max_gps_accuracy_m'] as num?)?.toDouble() ?? 50;
      final ok = await showModalBottomSheet<bool>(
        context: context,
        isDismissible: false,
        enableDrag: false,
        isScrollControlled: true,
        showDragHandle: false,
        builder: (_) => PunchSheet(
          type: type,
          run: (onAccuracy) async {
            // 1.2.0: the evidence selfie comes first, while the employee is looking at the phone. A Hub older than
            // 0.9.3 doesn't send photo_evidence: then the punch is signed exactly as in 1.1.0.
            final evidence = profile['photo_evidence'] is Map ? Map<String, dynamic>.from(profile['photo_evidence'] as Map) : null;
            final photoMode = evidence == null ? null : '${evidence['mode']}';
            EvidencePhoto? photo;
            if (photoMode == 'optional' || photoMode == 'required') {
              if (!mounted) throw const PunchCancelled();
              final taken = await Navigator.of(context).push<SelfieResult>(MaterialPageRoute(
                  fullscreenDialog: true,
                  builder: (_) => SelfieScreen(required: photoMode == 'required', punchLabel: punchLabel(type))));
              if (taken == null) throw const PunchCancelled();
              photo = taken.photo;
            }
            final fix = await acquireFix(maxAccuracy: maxAccuracy, onProgress: onAccuracy);
            final idempotencyKey = _keyFor(type);
            // Six decimals (~0.1 m): the signed text and the numbers sent are exactly the same on both sides.
            final lat = double.parse(fix.latitude.toStringAsFixed(6));
            final lon = double.parse(fix.longitude.toStringAsFixed(6));
            final body = <String, dynamic>{
              'punch_type': type,
              'latitude': lat,
              'longitude': lon,
              'accuracy_m': max(fix.accuracy, 0.5),
              'mock_location': fix.mocked,
              'idempotency_key': idempotencyKey,
              'device_auth': 'skipped',
            };
            final v2 = photoMode != null;
            if (v2) body['signature_version'] = 2;
            if (photo != null) body['photo_jpeg'] = base64Encode(photo.jpeg);
            if (mustSign && sessionId != null) {
              try {
                final signed = await signWithDeviceKey(
                    v2
                        ? punchMessageV2(sessionId, idempotencyKey, type, lat, lon, photo?.sha256)
                        : punchMessage(sessionId, idempotencyKey, type, lat, lon),
                    title: 'Confirma que eres tú',
                    subtitle: 'Registrar: ${punchLabel(type).toLowerCase()}');
                body['device_signature'] = signed.signature;
                body['device_auth'] = signed.method;
              } on DeviceKeyException catch (e) {
                if (e.code != 'NO_LOCK' && e.code != 'NO_KEY') rethrow;
                body['device_auth'] = 'unavailable'; // the Hub answers with the reason (no screen lock / new code)
              }
            }
            return app.sessions.punch(body);
          },
          onRejectedKeyDone: () => _pending.remove(type),
        ),
      );
      if (ok == true) {
        _pending.remove(type);
        widget.onPunched();
        await widget.onRefresh(quiet: true);
      }
    } on SessionEndedException catch (e) {
      await app.sessionEnded(e.message);
    } finally {
      if (mounted) setState(() => _busy = false);
    }
  }

  @override
  Widget build(BuildContext context) {
    final app = AppScope.of(context);
    final profile = app.sessions.current?.profile ?? const <String, dynamic>{};
    final name = '${profile['full_name'] ?? ''}'.split(' ').first;
    final next = [for (final t in (profile['next_allowed'] as List? ?? const [])) '$t'];
    final allowed = [for (final t in (profile['allowed_punch_types'] as List? ?? const [])) '$t'];
    final last = profile['last_punch'] is Map ? Map<String, dynamic>.from(profile['last_punch'] as Map) : null;
    final lastAt = parseServerTime(last?['recorded_at']);
    final fences = [for (final f in (profile['geofences'] as List? ?? const [])) Map<String, dynamic>.from(f as Map)];
    final enabled = profile['mobile_access_enabled'] == true;
    final licensed = profile['punching_allowed_by_license'] != false;
    final minVersion = profile['min_app_version'] as String?;

    return RefreshIndicator(
      onRefresh: () => widget.onRefresh(),
      child: ListView(padding: const EdgeInsets.fromLTRB(20, 8, 20, 28), children: [
        Text('Hola, $name', style: const TextStyle(fontSize: 26, fontWeight: FontWeight.w800, color: ink)),
        const SizedBox(height: 4),
        Text(longDay(DateTime.now()), style: const TextStyle(fontSize: 15, color: muted)),
        const SizedBox(height: 20),
        if (minVersion != null && compareVersions(app.appVersion, minVersion) < 0) ...[
          const Notice('Hay una versión más nueva de la app. Actualízala para seguir checando sin problemas.'),
          const SizedBox(height: 14),
        ],
        Card(
          child: Padding(
            padding: const EdgeInsets.all(18),
            child: Row(children: [
              Container(
                width: 48,
                height: 48,
                decoration: BoxDecoration(color: brandBlue.withValues(alpha: .1), borderRadius: BorderRadius.circular(14)),
                child: Icon(last == null ? Icons.schedule : punchIcon('${last['punch_type']}'), color: brandBlue),
              ),
              const SizedBox(width: 14),
              Expanded(
                child: Column(crossAxisAlignment: CrossAxisAlignment.start, children: [
                  const Text('Último registro', style: TextStyle(color: muted, fontSize: 13, fontWeight: FontWeight.w600)),
                  const SizedBox(height: 3),
                  Text(last == null ? 'Sin registros todavía' : '${punchLabel('${last['punch_type']}')} ${lastAt == null ? '' : friendlyDate(lastAt)}',
                      style: const TextStyle(fontSize: 17, fontWeight: FontWeight.w700, color: ink)),
                  if (last?['geofence_name'] != null)
                    Text('${last!['geofence_name']}', style: const TextStyle(color: muted, fontSize: 13)),
                ]),
              ),
            ]),
          ),
        ),
        const SizedBox(height: 22),
        if (!enabled)
          const Notice('Tu administrador todavía no habilita tus checadas desde la app. Cuando lo haga, aquí aparecerán los botones.')
        else if (!licensed)
          const Notice('Las checadas desde la app están detenidas temporalmente en el servidor de tu empresa. Avisa a tu administrador.',
              color: dangerRed)
        else if (next.isEmpty && allowed.isNotEmpty)
          const Notice('Ahora no tienes ningún registro disponible. Desliza hacia abajo para actualizar.')
        else
          for (var i = 0; i < next.length; i++) ...[
            if (i == 0)
              SizedBox(
                height: 76,
                child: FilledButton.icon(
                  onPressed: _busy ? null : () => _punch(next[i]),
                  icon: Icon(punchIcon(next[i]), size: 28),
                  label: Text(punchVerbs[next[i]] ?? punchLabel(next[i]), style: const TextStyle(fontSize: 19)),
                ),
              )
            else
              OutlinedButton.icon(
                onPressed: _busy ? null : () => _punch(next[i]),
                icon: Icon(punchIcon(next[i])),
                label: Text(punchVerbs[next[i]] ?? punchLabel(next[i])),
              ),
            const SizedBox(height: 12),
          ],
        if (fences.isNotEmpty) ...[
          const SizedBox(height: 14),
          const Text('Lugares donde puedes checar', style: TextStyle(color: muted, fontWeight: FontWeight.w700, fontSize: 13)),
          const SizedBox(height: 8),
          for (final f in fences)
            Padding(
              padding: const EdgeInsets.only(bottom: 6),
              child: Row(children: [
                const Icon(Icons.place_outlined, size: 18, color: muted),
                const SizedBox(width: 6),
                Expanded(child: Text('${f['name']}', style: const TextStyle(color: ink))),
                Text('${f['radius_m']} m', style: const TextStyle(color: muted, fontSize: 13)),
              ]),
            ),
        ],
      ]),
    );
  }
}

/// The employee closed the photo screen: nothing is sent.
class PunchCancelled implements Exception {
  const PunchCancelled();
}

typedef PunchRunner = Future<Map<String, dynamic>> Function(void Function(double accuracy) onAccuracy);

enum _Step { locating, sending, done, failed }

class PunchSheet extends StatefulWidget {
  const PunchSheet({super.key, required this.type, required this.run, required this.onRejectedKeyDone});
  final String type;
  final PunchRunner run;
  final VoidCallback onRejectedKeyDone;
  @override
  State<PunchSheet> createState() => _PunchSheetState();
}

class _PunchSheetState extends State<PunchSheet> {
  _Step step = _Step.locating;
  double? accuracy;
  Map<String, dynamic>? result;
  String? error;
  LocationProblem? locationProblem;
  bool networkError = false;

  @override
  void initState() {
    super.initState();
    _go();
  }

  Future<void> _go() async {
    setState(() {
      step = _Step.locating;
      error = null;
      locationProblem = null;
      accuracy = null;
    });
    try {
      final data = await widget.run((a) {
        if (mounted) setState(() => accuracy = a);
      });
      if (mounted) {
        setState(() {
          result = data;
          step = _Step.done;
        });
      }
    } on LocationProblem catch (e) {
      if (mounted) {
        setState(() {
          locationProblem = e;
          error = e.message;
          step = _Step.failed;
        });
      }
    } on PunchCancelled {
      if (mounted) Navigator.of(context).pop(false);
    } on SessionEndedException catch (e) {
      if (!mounted) return;
      final app = AppScope.read(context);
      Navigator.of(context).pop(false);
      await app.sessionEnded(e.message);
    } on DeviceKeyException catch (e) {
      if (!mounted) return;
      if (e.cancelled) {
        Navigator.of(context).pop(false);
        return;
      }
      setState(() {
        error = e.message;
        step = _Step.failed;
      });
    } on ApiException catch (e) {
      if (!e.network) widget.onRejectedKeyDone();
      if (mounted) {
        setState(() {
          networkError = e.network;
          error = e.message;
          step = _Step.failed;
        });
      }
    }
  }

  @override
  Widget build(BuildContext context) {
    final label = punchLabel(widget.type);
    Widget body;
    switch (step) {
      case _Step.locating:
      case _Step.sending:
        body = Column(mainAxisSize: MainAxisSize.min, children: [
          const SizedBox(height: 8),
          const SizedBox(width: 56, height: 56, child: CircularProgressIndicator(strokeWidth: 5)),
          const SizedBox(height: 22),
          Text('Registrando ${label.toLowerCase()}…',
              style: const TextStyle(fontSize: 20, fontWeight: FontWeight.w800, color: ink)),
          const SizedBox(height: 8),
          Text(accuracy == null ? 'Buscando tu ubicación con el GPS…' : 'Precisión del GPS: ${accuracy!.round()} m',
              style: const TextStyle(color: muted, fontSize: 15)),
          const SizedBox(height: 8),
        ]);
      case _Step.done:
        final at = parseServerTime(result?['recorded_at']) ?? DateTime.now();
        body = Column(mainAxisSize: MainAxisSize.min, children: [
          Container(
            width: 76,
            height: 76,
            decoration: BoxDecoration(color: okGreen.withValues(alpha: .12), shape: BoxShape.circle),
            child: const Icon(Icons.check_rounded, color: okGreen, size: 48),
          ),
          const SizedBox(height: 16),
          Text(punchDoneLabel(widget.type), style: const TextStyle(fontSize: 22, fontWeight: FontWeight.w800, color: ink)),
          const SizedBox(height: 6),
          Text('${timeOf(at)} · ${result?['geofence_name'] ?? ''}', style: const TextStyle(fontSize: 16, color: muted)),
          if (result?['photo'] is Map) ...[
            const SizedBox(height: 6),
            const Row(mainAxisSize: MainAxisSize.min, children: [
              Icon(Icons.photo_camera_outlined, size: 16, color: muted),
              SizedBox(width: 6),
              Text('Con foto de evidencia', style: TextStyle(fontSize: 14, color: muted)),
            ]),
          ],
          const SizedBox(height: 22),
          FilledButton(onPressed: () => Navigator.of(context).pop(true), child: const Text('Listo')),
        ]);
      case _Step.failed:
        final problem = locationProblem;
        body = Column(mainAxisSize: MainAxisSize.min, crossAxisAlignment: CrossAxisAlignment.stretch, children: [
          Center(
            child: Container(
              width: 76,
              height: 76,
              decoration: BoxDecoration(color: dangerRed.withValues(alpha: .1), shape: BoxShape.circle),
              child: Icon(networkError ? Icons.wifi_off_rounded : Icons.close_rounded, color: dangerRed, size: 44),
            ),
          ),
          const SizedBox(height: 16),
          Text(networkError ? 'Sin conexión' : 'No se registró', textAlign: TextAlign.center,
              style: const TextStyle(fontSize: 22, fontWeight: FontWeight.w800, color: ink)),
          const SizedBox(height: 10),
          Text(error ?? '', textAlign: TextAlign.center, style: const TextStyle(fontSize: 16, color: ink, height: 1.4)),
          if (networkError) ...[
            const SizedBox(height: 8),
            const Text('Si se alcanzó a registrar, no se duplicará al reintentar.', textAlign: TextAlign.center,
                style: TextStyle(fontSize: 13, color: muted)),
          ],
          const SizedBox(height: 22),
          if (problem != null && problem.canOpenSettings)
            Padding(
              padding: const EdgeInsets.only(bottom: 12),
              child: OutlinedButton(onPressed: () => openLocationSettings(app: problem.appSettings), child: const Text('Abrir ajustes')),
            ),
          FilledButton(onPressed: _go, child: const Text('Intentar de nuevo')),
          const SizedBox(height: 10),
          TextButton(onPressed: () => Navigator.of(context).pop(false), child: const Text('Cerrar')),
        ]);
    }
    return SafeArea(
      child: Padding(padding: const EdgeInsets.fromLTRB(24, 28, 24, 20), child: body),
    );
  }
}
