import 'package:material_ui/material_ui.dart';

import '../app_state.dart';
import '../core/api.dart';
import '../theme.dart';

class PrivacyScreen extends StatefulWidget {
  const PrivacyScreen({super.key, required this.notice, this.onAccepted, this.readOnly = false});
  final String notice;
  final VoidCallback? onAccepted;
  final bool readOnly;
  @override
  State<PrivacyScreen> createState() => _PrivacyScreenState();
}

class _PrivacyScreenState extends State<PrivacyScreen> {
  bool _busy = false;
  String? _error;

  Future<void> _accept() async {
    final app = AppScope.read(context);
    setState(() {
      _busy = true;
      _error = null;
    });
    try {
      await app.sessions.acceptPrivacy();
      widget.onAccepted?.call();
    } on SessionEndedException catch (e) {
      await app.sessionEnded(e.message);
    } on ApiException catch (e) {
      if (mounted) setState(() => _error = e.message);
    } finally {
      if (mounted) setState(() => _busy = false);
    }
  }

  @override
  Widget build(BuildContext context) {
    return Scaffold(
      appBar: AppBar(title: const Text('Aviso de privacidad')),
      body: SafeArea(
        child: Column(children: [
          Expanded(
            child: ListView(padding: const EdgeInsets.all(22), children: [
              if (!widget.readOnly)
                const Padding(
                  padding: EdgeInsets.only(bottom: 16),
                  child: Text('Antes de registrar tu asistencia, lee cómo se usan tus datos.',
                      style: TextStyle(fontSize: 16, color: muted, height: 1.4)),
                ),
              Text(widget.notice.isEmpty ? 'Sin aviso de privacidad configurado.' : widget.notice,
                  style: const TextStyle(fontSize: 15, height: 1.5, color: ink)),
            ]),
          ),
          if (!widget.readOnly)
            Padding(
              padding: const EdgeInsets.fromLTRB(22, 8, 22, 18),
              child: Column(children: [
                if (_error != null) ...[Notice(_error!, color: dangerRed), const SizedBox(height: 12)],
                FilledButton(onPressed: _busy ? null : _accept, child: const Text('Leí y acepto')),
              ]),
            ),
        ]),
      ),
    );
  }
}
