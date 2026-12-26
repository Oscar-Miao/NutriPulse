import 'dart:convert';
import 'package:flutter/material.dart';
import '../../core/api.dart';
import '../../core/app_scope.dart';
import '../../core/data.dart';
import '../../ui/design.dart';
import '../../ui/forms.dart';
import 'measurement_review.dart';

class MeasurementsPage extends StatefulWidget {
  const MeasurementsPage({super.key});
  @override
  State<MeasurementsPage> createState() => _MeasurementsPageState();
}

class _MeasurementsPageState extends State<MeasurementsPage> {
  final form = GlobalKey<FormState>();
  final fields = {
    for (final key in ['weight_kg', 'body_fat_pct', 'waist_cm'])
      key: TextEditingController(),
  };
  DateTime measuredAt = DateTime.now();
  PendingWrite? pending;
  List<Json> history = [];
  int total = 0;
  bool started = false, initialized = false, saving = false, loading = false;
  String? error,
      historyError,
      historyVersion,
      historySnapshot,
      nextCursor,
      historyServer;
  bool historyStale = false;
  bool canDiscard = false;

  @override
  void didChangeDependencies() {
    super.didChangeDependencies();
    if (!started) {
      started = true;
      initialize();
    }
  }

  @override
  void dispose() {
    for (final field in fields.values) {
      field.dispose();
    }
    super.dispose();
  }

  Future<void> initialize() async {
    final app = AppScope.of(context);
    setState(() {
      loading = true;
      error = null;
    });
    try {
      final raw = await app.device.read('pending_measurement');
      if (!mounted) return;
      if (raw != null) {
        final decoded = jsonDecode(raw);
        if (decoded is! Map<String, dynamic> ||
            decoded['path'] != '/measurements' ||
            decoded['key'] is! String ||
            !RegExp(r'^[A-Za-z0-9._:-]{1,128}$').hasMatch(decoded['key']) ||
            decoded['server_url'] is! String ||
            decoded['payload'] is! Map<String, dynamic>) {
          throw ApiException('待处理测量内容无效，请先检查本机数据', code: 'INVALID_RESPONSE');
        }
        final saved = PendingWrite.fromJson(decoded);
        final body = saved.payload;
        final time = body['measured_at'] is String
            ? DateTime.tryParse(body['measured_at'])
            : null;
        if (time == null ||
            !RegExp(r'(Z|[+-]\d{2}:\d{2})$').hasMatch(body['measured_at']) ||
            body['version'] is! String ||
            body['weight_kg'] is! num ||
            body['review_fingerprint'] != null &&
                (body['review_fingerprint'] is! String ||
                    !RegExp(
                      r'^[0-9a-f]{64}$',
                    ).hasMatch(body['review_fingerprint'])) ||
            [
              'body_fat_pct',
              'waist_cm',
            ].any((key) => body[key] != null && body[key] is! num)) {
          throw ApiException('待处理测量内容无效，请先检查本机数据', code: 'INVALID_RESPONSE');
        }
        pending = saved;
        measuredAt = time.toLocal();
        for (final entry in fields.entries) {
          entry.value.text = body[entry.key]?.toString() ?? '';
        }
      }
      setState(() => initialized = true);
      await loadHistory();
    } on Exception catch (failure) {
      if (mounted) {
        setState(() {
          error = failure.toString();
          canDiscard = true;
        });
      }
    } finally {
      if (mounted) setState(() => loading = false);
    }
  }

  Future<void> loadHistory({bool more = false}) async {
    final app = AppScope.of(context), api = AppScope.of(context).api;
    final generation = app.snapshotGeneration, server = api.baseUrl;
    setState(() {
      loading = true;
      historyError = null;
    });
    try {
      if (more && historyServer != server) {
        throw ApiException('云端服务已变化，请重新读取历史后再翻页', code: 'VERSION_CONFLICT');
      }
      final cursor = more ? nextCursor : null;
      final response = await api.get(
        '/measurements?limit=20${cursor == null ? '' : '&cursor=${Uri.encodeQueryComponent(cursor)}'}',
      );
      if (!mounted) return;
      if (server != api.baseUrl ||
          generation != app.snapshotGeneration ||
          app.deleting) {
        setState(() {
          history = [];
          total = 0;
          nextCursor = historyVersion = historySnapshot = historyServer = null;
        });
        throw ApiException('云端服务或隐私清理状态已变化，请重新读取历史');
      }
      if (response['items'] is! List ||
          response['total'] is! int ||
          response['total'] < 0 ||
          response['limit'] != 20 ||
          response['version'] is! String ||
          response['history_version'] is! String ||
          !response.containsKey('next_cursor') ||
          response['next_cursor'] != null &&
              (response['next_cursor'] is! String ||
                  !RegExp(
                    r'^[A-Za-z0-9_-]{1,512}$',
                  ).hasMatch(response['next_cursor']))) {
        throw ApiException('测量历史响应无效', code: 'INVALID_RESPONSE');
      }
      final rows = response.rows('items');
      final loaded = (more ? history.length : 0) + rows.length;
      final ids = rows.map((row) => row['id']).toSet();
      if (rows.length > 20 ||
          loaded > response['total'] ||
          ids.length != rows.length ||
          response['next_cursor'] == null && loaded != response['total'] ||
          response['next_cursor'] != null &&
              (rows.isEmpty ||
                  loaded >= response['total'] ||
                  response['next_cursor'] == cursor) ||
          more &&
              (response['history_version'] != historySnapshot ||
                  history.any((row) => ids.contains(row['id'])))) {
        throw ApiException('测量历史分页内容不一致，请重新读取', code: 'INVALID_RESPONSE');
      }
      if (rows.any(
        (row) =>
            row['id'] is! String ||
            row['measured_at'] is! String ||
            !['known', 'unknown'].contains(row['time_status']) ||
            ![
              'current',
              'superseded',
              'source_changed',
            ].contains(row['revision_status']) ||
            row['source_revision'] is! int ||
            row['source_revision'] < 0 ||
            [
              'replaces_measurement_id',
              'superseded_by',
            ].any((key) => row[key] != null && row[key] is! String) ||
            row['weight_kg'] is! num ||
            [
              'body_fat_pct',
              'waist_cm',
            ].any((key) => row[key] != null && row[key] is! num),
      )) {
        throw ApiException('测量历史存在无效字段', code: 'INVALID_RESPONSE');
      }
      for (final row in rows) {
        if (row['measurement_review'] != null) {
          validateMeasurementReview(row['measurement_review']);
        }
      }
      setState(() {
        history = more ? [...history, ...rows] : rows;
        total = response['total'] as int;
        historyVersion = response['version'] as String;
        historySnapshot = response['history_version'] as String;
        nextCursor = response['next_cursor'] as String?;
        historyServer = server;
        historyStale = false;
      });
    } on Exception catch (failure) {
      if (mounted) {
        setState(() {
          historyError = failure.toString();
          if (more &&
              failure is ApiException &&
              ['VERSION_CONFLICT', 'INVALID_RESPONSE'].contains(failure.code)) {
            historyStale = true;
          }
        });
      }
    } finally {
      if (mounted) setState(() => loading = false);
    }
  }

  Future<void> chooseTime() async {
    final day = await showDatePicker(
      context: context,
      initialDate: measuredAt,
      firstDate: DateTime(1900),
      lastDate: DateTime.now(),
    );
    if (day == null || !mounted) return;
    final time = await showTimePicker(
      context: context,
      initialTime: TimeOfDay.fromDateTime(measuredAt),
    );
    if (time != null && mounted) {
      setState(
        () => measuredAt = DateTime(
          day.year,
          day.month,
          day.day,
          time.hour,
          time.minute,
        ),
      );
    }
  }

  Future<void> save() async {
    if (!form.currentState!.validate()) return;
    if (pending == null && measuredAt.isAfter(DateTime.now())) {
      setState(() => error = '测量时间不能在未来');
      return;
    }
    final app = AppScope.of(context);
    setState(() {
      saving = true;
      error = null;
    });
    try {
      if (pending == null) {
        final body = <String, dynamic>{
          'version': historyVersion,
          'measured_at': measuredAt.toUtc().toIso8601String(),
          for (final entry in fields.entries)
            entry.key: entry.value.text.trim().isEmpty
                ? null
                : double.parse(entry.value.text),
        };
        final preview = await app.api.post('/measurements/preview', body);
        validateMeasurementPreview(preview, body);
        if (!mounted) return;
        if (preview.obj('review')['requires_review'] == true) {
          setState(() => saving = false);
          if (!await confirmMeasurementReview(context, preview.obj('review'))) {
            return;
          }
          if (!mounted) return;
          setState(() => saving = true);
        }
        if (!mounted) return;
        pending = PendingWrite('/measurements', {
          ...body,
          'review_fingerprint': preview['input_fingerprint'],
        }, serverUrl: app.api.baseUrl);
      }
      await persistAndSend(app, 'measurement', pending!);
      if (!mounted) return;
      setState(() {
        pending = null;
        measuredAt = DateTime.now();
        for (final field in fields.values) {
          field.clear();
        }
      });
      message(context, '测量已保存，历史记录保留');
      await loadHistory();
    } on Exception catch (failure) {
      if (mounted) setState(() => error = failure.toString());
    } finally {
      if (mounted) setState(() => saving = false);
    }
  }

  Future<void> abandon() async {
    if (!await confirm(
      context,
      '放弃本次测量重试？',
      '云端服务可能已经保存。这里只清除本机待重试内容，请先核对下方历史，再决定是否重新保存。',
      label: '放弃重试',
    )) {
      return;
    }
    if (!mounted) return;
    final app = AppScope.of(context);
    setState(() => saving = true);
    try {
      await app.device.write('pending_measurement', null);
      if (mounted) {
        setState(() {
          pending = null;
          error = null;
          canDiscard = false;
        });
      }
      if (mounted && !initialized) await initialize();
    } on Exception catch (failure) {
      if (mounted) setState(() => error = failure.toString());
    } finally {
      if (mounted) setState(() => saving = false);
    }
  }

  Widget numberField(
    String key,
    String label,
    double min,
    double max, {
    bool required = false,
  }) => Padding(
    padding: const EdgeInsets.only(top: 12),
    child: TextFormField(
      key: ValueKey(key),
      controller: fields[key],
      readOnly: saving || pending != null,
      keyboardType: const TextInputType.numberWithOptions(decimal: true),
      decoration: InputDecoration(labelText: label),
      validator: (raw) {
        if (raw!.trim().isEmpty) return required ? '请填写$label' : null;
        final value = double.tryParse(raw);
        return value == null || !value.isFinite || value < min || value > max
            ? '范围：$min–$max'
            : null;
      },
    ),
  );

  @override
  Widget build(BuildContext context) => PopScope(
    canPop: !saving,
    child: Scaffold(
      appBar: AppBar(title: const Text('身体测量与历史')),
      body: Form(
        key: form,
        child: SingleChildScrollView(
          padding: const EdgeInsets.fromLTRB(20, 12, 20, 96),
          child: Column(
            crossAxisAlignment: CrossAxisAlignment.stretch,
            children: [
              if (saving || loading) const LinearProgressIndicator(),
              if (error != null) note(error!, color: P.red),
              if (!initialized && !loading && !saving)
                action('重新读取本机待处理测量', initialize),
              if (!initialized && canDiscard && !loading && !saving)
                action('清除本机待处理测量', abandon),
              if (initialized)
                Panel(
                  child: Column(
                    crossAxisAlignment: CrossAxisAlignment.stretch,
                    children: [
                      section('新增测量 / 补录历史'),
                      note('按实际测量时间保存新记录，不覆盖原测量。历史补录可能不会改变当前最新体重。'),
                      OutlinedButton.icon(
                        onPressed: saving || pending != null
                            ? null
                            : chooseTime,
                        icon: const Icon(Icons.schedule),
                        label: Text(
                          '测量时间 ${dayString(measuredAt)} ${TimeOfDay.fromDateTime(measuredAt).format(context)}',
                        ),
                      ),
                      note('以上为手机本地时间，提交时保留时区；来源为手工记录。'),
                      numberField(
                        'weight_kg',
                        '体重 kg',
                        25,
                        350,
                        required: true,
                      ),
                      numberField('body_fat_pct', '体脂率 %（可留空）', 0, 100),
                      numberField('waist_cm', '腰围 cm（可留空）', 1, 300),
                      note('保存先只读比较相邻测量；触发提示时须核对并明确保存原值。录入比较不是医学异常判定。'),
                      if (pending != null) ...[
                        note('原服务端 ${pending!.serverUrl}'),
                        note('本次请求内容已锁定；重试沿用原时间、数值和请求键。'),
                        TextButton(
                          onPressed: saving ? null : abandon,
                          child: const Text('放弃本次重试，继续编辑'),
                        ),
                      ],
                      action(
                        saving
                            ? '正在保存…'
                            : pending == null
                            ? '保存测量'
                            : '使用原内容重试',
                        saving || pending == null && historyVersion == null
                            ? null
                            : save,
                      ),
                    ],
                  ),
                ),
              section(
                '测量历史',
                trailing: TextButton(
                  onPressed: loading || saving ? null : () => loadHistory(),
                  child: const Text('重新读取'),
                ),
              ),
              if (historyError != null) note(historyError!, color: P.red),
              if (history.isEmpty && !loading && historyError == null)
                note('尚无测量记录'),
              for (final row in history)
                Panel(
                  child: Column(
                    crossAxisAlignment: CrossAxisAlignment.start,
                    children: [
                      Text(
                        '体重 ${row['weight_kg']} kg',
                        style: const TextStyle(fontWeight: FontWeight.w700),
                      ),
                      note(
                        '体脂 ${row['body_fat_pct'] ?? '未记录'} % · 腰围 ${row['waist_cm'] ?? '未记录'} cm',
                      ),
                      note('测量时间 ${row['measured_at']}'),
                      if (row['revision_status'] == 'superseded')
                        note('已被后续来源修订替代；保留原值，不参与当前估算和趋势。', color: P.red),
                      if (row['revision_status'] == 'source_changed')
                        note(
                          '来源已更新或缺失，当前值无法核实；原值仅供历史查看，不参与当前估算和趋势。',
                          color: P.red,
                        ),
                      if (row['device_sample_id'] != null)
                        note('来源修订 ${row['source_revision']} · 同一条设备测量'),
                      if (row['replaces_measurement_id'] != null)
                        note('替代同一来源样本的上一修订，原值仍在历史中保留。'),
                      if (row['time_status'] == 'unknown')
                        note('测量时间未核实，保留原文；不参与自动估算。', color: P.red),
                      note(
                        '来源 ${measurementSourceNames[row['source_type']] ?? row['source_type']} · 录入 ${row['created_at'] ?? '未记录'}',
                      ),
                      if (row['measurement_review'] != null)
                        MeasurementReview(data: row.obj('measurement_review'))
                      else if (row['revision_status'] == 'current')
                        note('此记录未提供录入比较信息，请在线重新读取。'),
                    ],
                  ),
                ),
              if (nextCursor != null)
                TextButton(
                  onPressed: loading || saving || historyStale
                      ? null
                      : () => loadHistory(more: true),
                  child: Text('加载更多（${history.length}/$total）'),
                ),
            ],
          ),
        ),
      ),
    ),
  );
}
