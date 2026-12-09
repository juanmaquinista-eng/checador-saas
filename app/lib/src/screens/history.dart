import 'package:material_ui/material_ui.dart';

import '../app_state.dart';
import '../core/api.dart';
import '../core/labels.dart';
import '../theme.dart';
import 'home.dart' show punchIcon;

class HistoryTab extends StatefulWidget {
  const HistoryTab({super.key});
  @override
  State<HistoryTab> createState() => HistoryTabState();
}

class HistoryTabState extends State<HistoryTab> {
  List<Map<String, dynamic>>? _items;
  String? _error;
  bool _loading = false;

  Future<void> reload() async {
    if (_loading) return;
    final app = AppScope.read(context);
    setState(() => _loading = true);
    try {
      final items = await app.sessions.history();
      if (mounted) {
        setState(() {
          _items = items;
          _error = null;
        });
      }
    } on SessionEndedException catch (e) {
      await app.sessionEnded(e.message);
    } on ApiException catch (e) {
      if (mounted) setState(() => _error = e.message);
    } finally {
      if (mounted) setState(() => _loading = false);
    }
  }

  @override
  void initState() {
    super.initState();
    WidgetsBinding.instance.addPostFrameCallback((_) => reload());
  }

  @override
  Widget build(BuildContext context) {
    final items = _items;
    return RefreshIndicator(
      onRefresh: reload,
      child: ListView(padding: const EdgeInsets.fromLTRB(20, 8, 20, 24), children: [
        Text('Tus registros', style: display.copyWith(fontSize: 24)),
        const SizedBox(height: 14),
        if (_error != null) ...[Notice(_error!, color: dangerRed), const SizedBox(height: 12)],
        if (items == null && _error == null) const Padding(padding: EdgeInsets.all(40), child: Center(child: CircularProgressIndicator())),
        if (items != null && items.isEmpty) const Notice('Todavía no tienes registros desde la app.', color: brandBlue),
        if (items != null && items.isNotEmpty)
          Card(
            clipBehavior: Clip.antiAlias,
            child: Column(children: [
              for (var i = 0; i < items.length; i++) ...[
                if (i > 0) const Divider(height: 1, indent: 72),
                _HistoryTile(item: items[i]),
              ],
            ]),
          ),
      ]),
    );
  }
}

class _HistoryTile extends StatelessWidget {
  const _HistoryTile({required this.item});
  final Map<String, dynamic> item;
  @override
  Widget build(BuildContext context) {
    final at = parseServerTime(item['recorded_at']);
    final type = '${item['punch_type']}';
    final synced = item['sync_status'] == 'synced';
    return ListTile(
          contentPadding: const EdgeInsets.symmetric(horizontal: 16, vertical: 6),
          leading: CircleAvatar(backgroundColor: brandBlue.withValues(alpha: .1), child: Icon(punchIcon(type), color: brandBlue)),
          title: Text(punchLabel(type), style: const TextStyle(fontWeight: FontWeight.w600, color: ink)),
          subtitle: Text(
              '${at == null ? '' : friendlyDate(at)}\n${item['geofence_name'] ?? ''}'
              '${item['photo'] is Map && (item['photo'] as Map)['status'] == 'ok' ? ' · con foto' : ''}',
              style: const TextStyle(height: 1.35)),
          isThreeLine: true,
          trailing: Tooltip(
            message: synced ? 'Registrada también en BioStar X' : 'Registrada; se enviará a BioStar X',
            child: Icon(synced ? Icons.cloud_done_outlined : Icons.cloud_upload_outlined, color: synced ? muted : warnAmber),
          ),
        );
  }
}
