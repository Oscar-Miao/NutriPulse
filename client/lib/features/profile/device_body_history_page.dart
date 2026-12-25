import 'package:flutter/material.dart';
import '../../core/api.dart';
import '../../core/app_scope.dart';
import '../../core/data.dart';
import '../../ui/design.dart';

class DeviceBodyHistoryPage extends StatefulWidget {
  final String connectionId;
  const DeviceBodyHistoryPage({super.key, required this.connectionId});
  @override
  State<DeviceBodyHistoryPage> createState() => _DeviceBodyHistoryPageState();
}

class _DeviceBodyHistoryPageState extends State<DeviceBodyHistoryPage> {
  final rows = <Json>[];
  bool started = false, busy = false, stale = false;
  int total = 0;
  String? error, version, nextCursor, server;
  String notice = '';
  @override
  void didChangeDependencies() {
    super.didChangeDependencies();
    if (!started) {
      started = true;
      load();
    }
  }

  Future<void> load({bool more = false}) async {
    final app = AppScope.of(context), api = AppScope.of(context).api;
    final origin = api.baseUrl, generation = app.snapshotGeneration;
    setState(() {
      busy = true;
      error = null;
    });
    try {
      if (!RegExp(r'^[0-9a-f]{32}$').hasMatch(widget.connectionId)) {
        throw ApiException('设备连接标识无效', code: 'INVALID_RESPONSE');
      }
      if (more && server != origin) {
        throw ApiException('云端服务已变化，请重新读取', code: 'VERSION_CONFLICT');
      }
      final cursor = more ? nextCursor : null;
      final data = await api.get(
        '/devices/${widget.connectionId}/body-history?limit=20${cursor == null ? '' : '&cursor=${Uri.encodeQueryComponent(cursor)}'}',
      );
      if (!mounted) return;
      if (api.baseUrl != origin ||
          app.snapshotGeneration != generation ||
          app.deleting) {
        rows.clear();
        nextCursor = version = server = null;
        total = 0;
        throw ApiException('云端服务或隐私清理状态已变化，请重新读取', code: 'VERSION_CONFLICT');
      }
      if (data['items'] is! List ||
          data['total'] is! int ||
          data['total'] < 0 ||
          data['limit'] != 20 ||
          data['version'] is! String ||
          data['notice'] is! String ||
          !data.containsKey('next_cursor') ||
          data['next_cursor'] != null &&
              (data['next_cursor'] is! String ||
                  !RegExp(
                    r'^[A-Za-z0-9_-]{1,512}$',
                  ).hasMatch(data['next_cursor']))) {
        throw ApiException('身体样本历史响应无效', code: 'INVALID_RESPONSE');
      }
      final items = data.rows('items');
      final ids = items.map((row) => row['id']).toSet();
      final loaded = (more ? rows.length : 0) + items.length;
      if (items.length > 20 ||
          loaded > data['total'] ||
          ids.length != items.length ||
          data['next_cursor'] == null && loaded != data['total'] ||
          data['next_cursor'] != null &&
              (items.isEmpty ||
                  loaded >= data['total'] ||
                  data['next_cursor'] == cursor) ||
          more &&
              (data['version'] != version ||
                  rows.any((row) => ids.contains(row['id'])))) {
        throw ApiException('身体样本历史分页不一致，请重新读取', code: 'INVALID_RESPONSE');
      }
      for (final row in items) {
        if (row['id'] is! String ||
            row['revision'] is! int ||
            row['revision'] < 0 ||
            row['snapshot'] is! Json ||
            row['excluded_from_current'] is! bool ||
            !['known', 'unknown'].contains(row['time_status']) ||
            !['migration_baseline', 'received'].contains(row['capture_kind']) ||
            row['capture_kind'] == 'received' &&
                row['received_at'] is! String) {
          throw ApiException('身体样本历史记录无效', code: 'INVALID_RESPONSE');
        }
        final item = row.obj('snapshot'), source = item['source_metadata'];
        if (!['body_weight', 'body_fat'].contains(item['sample_type']) ||
            item['value'] is! num ||
            !(item['value'] as num).isFinite ||
            item['start_at'] is! String ||
            item['external_id'] is! String ||
            source != null && source is! Json) {
          throw ApiException('身体样本数值或来源无效', code: 'INVALID_RESPONSE');
        }
        if (source != null) {
          for (final key in ['app_id', 'record_id', 'last_modified_at']) {
            if (source[key] != null && source[key] is! String) {
              throw ApiException('来源字段无效', code: 'INVALID_RESPONSE');
            }
          }
          if (source['client_record_version'] != null &&
                  source['client_record_version'] is! int ||
              source['device'] != null && source['device'] is! Json) {
            throw ApiException('来源版本或设备信息无效', code: 'INVALID_RESPONSE');
          }
          if (source['device'] != null) {
            for (final key in ['manufacturer', 'model']) {
              if (source['device'][key] != null &&
                  source['device'][key] is! String) {
                throw ApiException('来源设备名称无效', code: 'INVALID_RESPONSE');
              }
            }
          }
        }
      }
      setState(() {
        if (!more) rows.clear();
        rows.addAll(items);
        total = data['total'] as int;
        version = data['version'] as String;
        nextCursor = data['next_cursor'] as String?;
        server = origin;
        notice = data.s('notice');
        stale = false;
      });
    } on Exception catch (failure) {
      if (mounted) {
        setState(() {
          error = failure.toString();
          if (more &&
              failure is ApiException &&
              ['VERSION_CONFLICT', 'INVALID_RESPONSE'].contains(failure.code)) {
            stale = true;
          }
        });
      }
    } finally {
      if (mounted) setState(() => busy = false);
    }
  }

  @override
  Widget build(BuildContext context) => Scaffold(
    appBar: AppBar(title: const Text('身体样本来源与历史')),
    body: PageBody(
      children: [
        note('按接收版本查看体重和体脂的原始值、测量时刻及来源。'),
        if (notice.isNotEmpty) note(notice),
        action('重新读取', busy ? null : () => load()),
        if (error != null) note(error!, color: P.red),
        if (busy) const LinearProgressIndicator(),
        if (!busy && error == null && rows.isEmpty) note('尚无身体样本历史'),
        for (final row in rows) sampleCard(row),
        if (nextCursor != null)
          TextButton(
            onPressed: busy || stale ? null : () => load(more: true),
            child: Text('加载更多（${rows.length}/$total）'),
          ),
      ],
    ),
  );

  Widget sampleCard(Json row) {
    final item = row.obj('snapshot'),
        source = item.obj('source_metadata'),
        device = source.obj('device');
    final deviceName = [
      device['manufacturer'],
      device['model'],
    ].whereType<String>().where((part) => part.isNotEmpty).join(' ');
    return Panel(
      child: Column(
        crossAxisAlignment: CrossAxisAlignment.start,
        children: [
          section(
            '${item['sample_type'] == 'body_weight' ? '体重' : '体脂率'} ${item['value']} ${item['sample_type'] == 'body_weight' ? 'kg' : '%'}',
          ),
          note('测量时刻 ${item['start_at']}'),
          if (row['excluded_from_current'] == true)
            note('最近完整读取未见此来源记录；原值保留，暂不参与当前计算。', color: P.red),
          if (row['time_status'] == 'unknown')
            note('测量时刻未核实，保留原文。', color: P.red),
          note('同步标识 ${item['external_id']} · 接收版本 ${row['revision']}'),
          note(
            row['capture_kind'] == 'migration_baseline'
                ? '迁移基线：更早的版本和接收时间未记录'
                : '接收时刻 ${row['received_at']}',
          ),
          note('来源应用 ${source['app_id'] ?? '未记录'}'),
          note('设备 ${deviceName.isEmpty ? '未记录' : deviceName}'),
          note('来源记录 ${source['record_id'] ?? '未记录'}'),
          note(
            '来源修改时刻 ${source['last_modified_at'] ?? '未记录'} · 来源版本 ${source['client_record_version'] ?? '未记录'}',
          ),
        ],
      ),
    );
  }
}
