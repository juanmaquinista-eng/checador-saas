import 'dart:async';
import 'dart:io';

import 'package:app_links/app_links.dart';
import 'package:device_info_plus/device_info_plus.dart';
import 'package:material_ui/material_ui.dart';
import 'package:package_info_plus/package_info_plus.dart';

import 'core/activation_link.dart';
import 'core/session.dart';

enum Phase { loading, welcome, active }

/// Root state: whether this phone is activated, plus links that arrive from the activation page.
class AppState extends ChangeNotifier {
  AppState({SessionManager? sessions}) : sessions = sessions ?? SessionManager();

  final SessionManager sessions;
  Phase phase = Phase.loading;
  String appVersion = '1.0.0';
  String deviceName = 'Teléfono';
  String platform = Platform.isIOS ? 'ios' : 'android';
  String? endedMessage;
  final _links = StreamController<ActivationData>.broadcast();
  Stream<ActivationData> get activationLinks => _links.stream;
  ActivationData? pendingLink;
  String? linkError;
  StreamSubscription<Uri>? _linkSub;
  String? _lastLink;

  Future<void> start() async {
    try {
      final info = await PackageInfo.fromPlatform();
      appVersion = info.version;
    } catch (_) {}
    try {
      final plugin = DeviceInfoPlugin();
      if (Platform.isAndroid) {
        final a = await plugin.androidInfo;
        final brand = a.manufacturer.isEmpty ? '' : '${a.manufacturer[0].toUpperCase()}${a.manufacturer.substring(1)} ';
        deviceName = '$brand${a.model}'.trim();
      } else if (Platform.isIOS) {
        final i = await plugin.iosInfo;
        deviceName = i.modelName.isNotEmpty ? i.modelName : i.model;
      }
    } catch (_) {}
    sessions.userAgent = 'CANE-IT-Asistencia/$appVersion ($platform)';
    final session = await sessions.load();
    phase = session == null ? Phase.welcome : Phase.active;
    notifyListeners();
    try {
      _linkSub = AppLinks().uriLinkStream.listen(_onLink, onError: (_) {});
    } catch (_) {}
  }

  void _onLink(Uri uri) {
    final text = uri.toString();
    if (text == _lastLink) return;
    _lastLink = text;
    try {
      final data = parseActivation(text);
      pendingLink = data;
      linkError = null;
      _links.add(data);
    } on ActivationLinkError catch (e) {
      linkError = e.message;
    }
    notifyListeners();
  }

  ActivationData? takePendingLink() {
    final link = pendingLink;
    pendingLink = null;
    return link;
  }

  void activated() {
    endedMessage = null;
    phase = Phase.active;
    notifyListeners();
  }

  Future<void> sessionEnded(String message) async {
    await sessions.clear();
    endedMessage = message;
    phase = Phase.welcome;
    notifyListeners();
  }

  Future<void> unlink() async {
    await sessions.logout();
    endedMessage = null;
    phase = Phase.welcome;
    notifyListeners();
  }

  @override
  void dispose() {
    _linkSub?.cancel();
    _links.close();
    super.dispose();
  }
}

class AppScope extends InheritedNotifier<AppState> {
  const AppScope({super.key, required AppState state, required super.child}) : super(notifier: state);
  static AppState of(BuildContext context) => context.dependOnInheritedWidgetOfExactType<AppScope>()!.notifier!;
  static AppState read(BuildContext context) => context.getInheritedWidgetOfExactType<AppScope>()!.notifier!;
}
