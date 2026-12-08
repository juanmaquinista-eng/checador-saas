import 'package:flutter/services.dart';
import 'package:material_ui/material_ui.dart';

import '../core/activation_link.dart';
import '../theme.dart';

class ManualCodeScreen extends StatefulWidget {
  const ManualCodeScreen({super.key, this.prefill});

  /// Server (and certificate fingerprint) from an iPhone activation link; only the code is missing.
  final ActivationData? prefill;
  @override
  State<ManualCodeScreen> createState() => _ManualCodeScreenState();
}

class _ManualCodeScreenState extends State<ManualCodeScreen> {
  final _server = TextEditingController();
  final _code = TextEditingController();
  String? _error;

  @override
  void initState() {
    super.initState();
    final p = widget.prefill;
    if (p != null) _server.text = p.serverLabel;
  }

  void _submit() {
    try {
      Navigator.of(context).pop(parseManual(_server.text, _code.text, prefill: widget.prefill));
    } on ActivationLinkError catch (e) {
      setState(() => _error = e.message);
    }
  }

  @override
  Widget build(BuildContext context) {
    return Scaffold(
      appBar: AppBar(title: const Text('Escribir el código')),
      body: SafeArea(
        child: ListView(padding: const EdgeInsets.all(24), children: [
          Text(
              widget.prefill == null
                  ? 'Copia los dos datos tal como aparecen en el correo de invitación.'
                  : 'La dirección ya está escrita. Escribe el código que aparece en la página de activación o en el correo.',
              style: const TextStyle(fontSize: 16, color: muted, height: 1.4)),
          const SizedBox(height: 24),
          TextField(
            controller: _server,
            keyboardType: TextInputType.url,
            autocorrect: false,
            textInputAction: TextInputAction.next,
            decoration: const InputDecoration(labelText: 'Dirección', hintText: 'asistencia.empresa.com'),
          ),
          const SizedBox(height: 16),
          TextField(
            controller: _code,
            autocorrect: false,
            textCapitalization: TextCapitalization.characters,
            inputFormatters: [FilteringTextInputFormatter.allow(RegExp(r'[0-9A-Za-z\- ]')), LengthLimitingTextInputFormatter(30)],
            style: const TextStyle(fontFamily: 'monospace', letterSpacing: 1.2, fontSize: 17),
            decoration: const InputDecoration(labelText: 'Código', hintText: 'XXXX-XXXX-XXXX-XXXX-XXXX'),
            onSubmitted: (_) => _submit(),
          ),
          if (_error != null) ...[const SizedBox(height: 16), Notice(_error!, color: dangerRed)],
          const SizedBox(height: 24),
          FilledButton(onPressed: _submit, child: const Text('Continuar')),
        ]),
      ),
    );
  }
}
