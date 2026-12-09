import 'package:material_ui/material_ui.dart';

import '../app_state.dart';
import '../core/api.dart';
import '../theme.dart';

/// Before the first check-in: the company's privacy notice, and two separate boxes (terms of use and the notice),
/// each with a link to read its document.
class PrivacyScreen extends StatefulWidget {
  const PrivacyScreen({super.key, required this.notice, this.terms = '', this.onAccepted, this.readOnly = false});
  final String notice;
  final String terms;
  final VoidCallback? onAccepted;
  final bool readOnly;
  @override
  State<PrivacyScreen> createState() => _PrivacyScreenState();
}

class _PrivacyScreenState extends State<PrivacyScreen> {
  bool _busy = false;
  bool _terms = false;
  bool _privacy = false;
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

  Widget _box(String label, String title, String text, bool value, ValueChanged<bool> onChanged) => Row(children: [
        Checkbox(value: value, onChanged: _busy ? null : (v) => onChanged(v ?? false)),
        Expanded(
          child: GestureDetector(
            onTap: _busy ? null : () => onChanged(!value),
            child: Text(label, style: const TextStyle(fontSize: 15, color: ink, height: 1.35)),
          ),
        ),
        TextButton(onPressed: () => LegalTextScreen.open(context, title, text), child: const Text('Leer')),
      ]);

  @override
  Widget build(BuildContext context) {
    if (widget.readOnly) return LegalTextScreen(title: 'Aviso de privacidad', text: widget.notice);
    return Scaffold(
      appBar: AppBar(title: const Text('Aviso de privacidad')),
      body: SafeArea(
        child: Column(children: [
          Expanded(
            child: ListView(padding: const EdgeInsets.all(22), children: [
              const Padding(
                padding: EdgeInsets.only(bottom: 16),
                child: Text('Antes de registrar tu asistencia, lee cómo se usan tus datos.',
                    style: TextStyle(fontSize: 16, color: muted, height: 1.4)),
              ),
              Text(widget.notice.isEmpty ? 'Sin aviso de privacidad configurado.' : widget.notice,
                  style: const TextStyle(fontSize: 15, height: 1.5, color: ink)),
            ]),
          ),
          Padding(
            padding: const EdgeInsets.fromLTRB(12, 8, 12, 18),
            child: Column(children: [
              _box('Acepto los Términos y condiciones', 'Términos y condiciones', widget.terms, _terms,
                  (v) => setState(() => _terms = v)),
              _box('Leí y acepto el Aviso de privacidad de mi empresa', 'Aviso de privacidad', widget.notice, _privacy,
                  (v) => setState(() => _privacy = v)),
              const SizedBox(height: 8),
              if (_error != null) ...[Notice(_error!, color: dangerRed), const SizedBox(height: 12)],
              Padding(
                padding: const EdgeInsets.symmetric(horizontal: 10),
                child: FilledButton(
                    onPressed: _busy || !_terms || !_privacy ? null : _accept, child: const Text('Aceptar y continuar')),
              ),
            ]),
          ),
        ]),
      ),
    );
  }
}

/// A legal document, read only.
class LegalTextScreen extends StatelessWidget {
  const LegalTextScreen({super.key, required this.title, required this.text});
  final String title;
  final String text;

  static void open(BuildContext context, String title, String text) => Navigator.of(context)
      .push(MaterialPageRoute<void>(builder: (_) => LegalTextScreen(title: title, text: text)));

  @override
  Widget build(BuildContext context) => Scaffold(
        appBar: AppBar(title: Text(title)),
        body: SafeArea(
          child: ListView(padding: const EdgeInsets.all(22), children: [
            SelectableText(text.isEmpty ? 'Documento no disponible.' : text,
                style: const TextStyle(fontSize: 15, height: 1.5, color: ink)),
          ]),
        ),
      );
}
