import 'dart:convert';
import 'package:flutter/material.dart';
import '../../core/api.dart';
import '../../core/app_scope.dart';
import '../../core/data.dart';
import '../../ui/design.dart';

const _sourceNames = {
  'initial_state': '创建时的初始值',
  'manual': '用户填写',
  'device': '设备导入',
  'calculated': '计算生成',
  'runtime': '连接运行状态',
  'legacy_unknown': '历史来源未记录',
  'not_recorded': '尚无记录',
  'system_reset': '清除个人资料后的初始值',
};
const _reviewNames = {
  'not_set': '未填写',
  'unverified': '未复核',
  'user_reviewed': '用户已复核',
  'calculated_unvalidated': '计算结果，未经独立验证',
};

// Validate only at the HTTP response boundary. The widgets below use this shape.
void validateFieldRecords(dynamic value) {
  if (value is! List || value.any((row) => row is! Map<String, dynamic>)) {
    throw ApiException('字段记录列表无效', code: 'INVALID_RESPONSE');
  }
  for (final row in value.cast<Json>()) {
    final meta = row['metadata'];
    if (['field', 'label', 'group'].any((key) => row[key] is! String) ||
        !row.containsKey('value') ||
        row['unit'] != null && row['unit'] is! String ||
        row['can_review'] is! bool ||
        meta is! Map<String, dynamic> ||
        meta['source'] is! String ||
        meta['verification'] is! String ||
        meta['version'] is! String ||
        !RegExp(r'^[0-9a-f]{64}$').hasMatch(meta['version']) ||
        [
          'source_ref',
          'effective_at',
          'updated_at',
          'reviewed_at',
          'time_issue',
        ].any(
          (key) =>
              !meta.containsKey(key) ||
              meta[key] != null && meta[key] is! String,
        )) {
      throw ApiException('字段来源或版本无效', code: 'INVALID_RESPONSE');
    }
  }
}

void _validateCurrent(Json data) {
  if (data['version'] is! String || !data.containsKey('calculation')) {
    throw ApiException('字段状态响应无效', code: 'INVALID_RESPONSE');
  }
  validateFieldRecords(data['items']);
  final calculation = data['calculation'];
  if (calculation != null) {
    if (calculation is! Map<String, dynamic> ||
        [
          'id',
          'effective_from',
          'created_at',
        ].any((key) => calculation[key] is! String) ||
        !calculation.containsKey('fields') ||
        calculation['inputs'] is! Map<String, dynamic>) {
      throw ApiException('计算依据响应无效', code: 'INVALID_RESPONSE');
    }
    if (calculation['fields'] != null) {
      validateFieldRecords(calculation['fields']);
    }
  }
}

String _valueText(Json row) {
  final value = row['value'];
  if (value == null) return '未填写 / 未记录';
  if (value is bool) return value ? '开启' : '关闭';
  final field = row.s('field');
  final names = switch (field) {
    'profile.occupation_activity' ||
    'occupation_activity' => occupationActivityNames,
    'goal.goal_type' || 'goal_type' => goalNames,
    'dining.preferred_scenario' => scenarioNames,
    _ => const <String, String>{},
  };
  const enums = {
    'sedentary': '久坐',
    'light': '轻度活动',
    'moderate': '中等活动',
    'high': '高活动',
    'very_high': '极高活动',
    'beginner': '初学',
    'intermediate': '进阶',
    'advanced': '高阶',
    'recovery': '恢复期',
    'male': '男性',
    'female': '女性',
    'mifflin': 'Mifflin 公式',
    'manual': '手工值',
    'activity': '活动系数估算',
    'trend': '观测趋势校准',
    'unknown': '尚未确认',
    'eligible': '已确认适用',
    'not_eligible': '不适用',
  };
  final text = value is List || value is Map
      ? const JsonEncoder.withIndent('  ').convert(value)
      : names[value] ?? enums[value] ?? value.toString();
  return '$text${row['unit'] == null ? '' : ' ${row['unit']}'}';
}

Widget _fieldCard(Json row, {Widget? actions}) {
  final meta = row.obj('metadata');
  return Panel(
    child: Column(
      crossAxisAlignment: CrossAxisAlignment.stretch,
      children: [
        Text(
          row.s('label'),
          style: const TextStyle(fontWeight: FontWeight.w700),
        ),
        SelectableText(_valueText(row)),
        note('来源：${_sourceNames[meta['source']] ?? meta['source']}'),
        note(
          '状态：${_reviewNames[meta['verification']] ?? meta['verification']}',
        ),
        note('生效：${meta['effective_at'] ?? '未记录，不能推定'}'),
        note('更新：${meta['updated_at'] ?? '未记录'}'),
        if (meta['reviewed_at'] != null) note('复核：${meta['reviewed_at']}'),
        if (meta['time_issue'] != null)
          note(meta.s('time_issue'), color: P.red),
        ExpansionTile(
          tilePadding: EdgeInsets.zero,
          title: const Text('查看版本与来源标识'),
          children: [
            if (meta['source_ref'] != null)
              SelectableText('来源标识：${meta['source_ref']}'),
            SelectableText('字段版本：${meta['version']}'),
          ],
        ),
        ?actions,
      ],
    ),
  );
}

class ProvenancePage extends StatefulWidget {
  const ProvenancePage({super.key});
  @override
  State<ProvenancePage> createState() => _ProvenancePageState();
}

class _ProvenancePageState extends State<ProvenancePage> {
  Json? state;
  bool started = false, busy = false, stale = false, snapshot = false;
  bool confirming = false, submitting = false;
  String group = '基础档案';
  String? error;

  @override
  void didChangeDependencies() {
    super.didChangeDependencies();
    if (!started) {
      started = true;
      load();
    }
  }

  Future<void> load() async {
    final app = AppScope.of(context);
    setState(() {
      busy = true;
      error = null;
      stale = true;
    });
    try {
      final data = await app.api.get('/profile/fields');
      _validateCurrent(data);
      if (mounted) {
        setState(() {
          state = data;
          stale = false;
        });
      }
    } on Exception catch (failure) {
      if (mounted) setState(() => error = failure.toString());
    } finally {
      if (mounted) setState(() => busy = false);
    }
  }

  Future<void> review(Json row) async {
    final app = AppScope.of(context);
    final reviewed = row.obj('metadata')['verification'] == 'user_reviewed';
    // Freeze exactly the displayed owner/value version before confirmation.
    final body = <String, dynamic>{
      'version': state!['version'],
      'field': row['field'],
      'field_version': row.obj('metadata')['version'],
      'action': reviewed ? 'unreview' : 'review',
    };
    setState(() {
      busy = true;
      error = null;
      confirming = true;
    });
    try {
      final approved = await confirm(
        context,
        reviewed ? '撤销用户复核' : '复核此字段',
        '${row['label']}：${_valueText(row)}\n仅记录你已核对当前值和来源，不修改数值、历史目标或认定医学准确性。',
      );
      if (!approved || !mounted) return;
      setState(() {
        confirming = false;
        submitting = true;
      });
      final data = await app.api.post('/profile/fields/review', body);
      _validateCurrent(data);
      app.refresh();
      if (mounted) {
        setState(() {
          state = data;
          stale = false;
        });
      }
    } on Exception catch (failure) {
      if (mounted) {
        setState(() {
          error = failure.toString();
          stale = true;
        });
        ScaffoldMessenger.of(
          context,
        ).showSnackBar(SnackBar(content: Text(failure.toString())));
      }
    } finally {
      if (mounted) {
        setState(() {
          busy = false;
          submitting = false;
          confirming = false;
        });
      }
    }
  }

  @override
  Widget build(BuildContext context) {
    final rows = state?.rows('items') ?? <Json>[];
    final groups = rows.map((row) => row.s('group')).toSet();
    final calculation = state?.obj('calculation') ?? <String, dynamic>{};
    return PopScope(
      canPop: !submitting,
      child: Scaffold(
        appBar: AppBar(title: const Text('字段来源与复核')),
        body: ListView(
          padding: const EdgeInsets.fromLTRB(20, 12, 20, 80),
          children: [
            if (busy && !confirming) const LinearProgressIndicator(),
            if (error != null) note(error!, color: P.red),
            TextButton(
              onPressed: busy ? null : load,
              child: const Text('重新读取字段状态'),
            ),
            note('用户复核表示你已核对记录，不是医疗认证。修改字段值后需重新复核；复核不改变现有计算结果。'),
            Wrap(
              spacing: 8,
              children: [
                ChoiceChip(
                  label: const Text('当前字段'),
                  selected: !snapshot,
                  onSelected: (_) => setState(() => snapshot = false),
                ),
                ChoiceChip(
                  label: const Text('当前目标的历史依据'),
                  selected: snapshot,
                  onSelected: (_) => setState(() => snapshot = true),
                ),
              ],
            ),
            const SizedBox(height: 12),
            if (snapshot) ...[
              note('这里展示创建该目标时冻结的值与来源；之后的编辑和复核不会覆盖这些依据。'),
              if (calculation.isEmpty)
                note('尚无可展示的目标快照。')
              else ...[
                note(
                  '目标生效：${calculation['effective_from']}\n创建：${calculation['created_at']}',
                ),
                if (calculation['fields'] == null)
                  note('此历史目标未记录逐字段来源，不能使用当前档案替代。'),
                for (final row in calculation.rows('fields')) _fieldCard(row),
              ],
            ] else ...[
              if (groups.isNotEmpty)
                DropdownButtonFormField<String>(
                  initialValue: group,
                  decoration: const InputDecoration(labelText: '字段分组'),
                  isExpanded: true,
                  items: [
                    for (final name in groups)
                      DropdownMenuItem(value: name, child: Text(name)),
                  ],
                  onChanged: (value) {
                    if (value != null) setState(() => group = value);
                  },
                ),
              const SizedBox(height: 12),
              for (final row in rows.where((row) => row['group'] == group))
                _fieldCard(
                  row,
                  actions: Wrap(
                    spacing: 8,
                    children: [
                      if (row['can_review'] == true)
                        TextButton(
                          onPressed: busy || stale ? null : () => review(row),
                          child: Text(
                            row.obj('metadata')['verification'] ==
                                    'user_reviewed'
                                ? '撤销用户复核'
                                : '复核此字段',
                          ),
                        ),
                      TextButton(
                        onPressed: busy
                            ? null
                            : () => Navigator.push(
                                context,
                                MaterialPageRoute(
                                  builder: (_) => FieldHistoryPage(
                                    field: row.s('field'),
                                    label: row.s('label'),
                                  ),
                                ),
                              ),
                        child: const Text('字段历史'),
                      ),
                    ],
                  ),
                ),
            ],
          ],
        ),
      ),
    );
  }
}

class FieldHistoryPage extends StatefulWidget {
  final String field, label;
  const FieldHistoryPage({super.key, required this.field, required this.label});
  @override
  State<FieldHistoryPage> createState() => _FieldHistoryPageState();
}

class _FieldHistoryPageState extends State<FieldHistoryPage> {
  List<Json> rows = [];
  String? version, error;
  int total = 0;
  bool started = false, busy = false, stale = false;

  @override
  void didChangeDependencies() {
    super.didChangeDependencies();
    if (!started) {
      started = true;
      load();
    }
  }

  Future<void> load({bool more = false}) async {
    final api = AppScope.of(context).api;
    setState(() {
      busy = true;
      error = null;
    });
    try {
      final offset = more ? rows.length : 0;
      final data = await api.get(
        '/profile/fields/history?field=${Uri.encodeQueryComponent(widget.field)}&limit=20&offset=$offset',
      );
      if (data['field'] != widget.field ||
          data['offset'] != offset ||
          data['total'] is! int ||
          data['total'] < 0 ||
          data['version'] is! String) {
        throw ApiException('字段历史响应无效', code: 'INVALID_RESPONSE');
      }
      validateFieldRecords(data['items']);
      if (data
          .rows('items')
          .any(
            (row) =>
                row['event_type'] is! String || row['recorded_at'] is! String,
          )) {
        throw ApiException('字段历史时间或操作无效', code: 'INVALID_RESPONSE');
      }
      if (more && version != data['version']) {
        throw ApiException(
          '字段历史已变化，请重新读取历史',
          code: 'VERSION_CONFLICT',
          status: 409,
        );
      }
      if (mounted) {
        setState(() {
          rows = more ? [...rows, ...data.rows('items')] : data.rows('items');
          total = data['total'] as int;
          version = data['version'] as String;
          stale = false;
        });
      }
    } on Exception catch (failure) {
      if (mounted) {
        setState(() {
          error = failure.toString();
          stale = true;
        });
      }
    } finally {
      if (mounted) setState(() => busy = false);
    }
  }

  @override
  Widget build(BuildContext context) => Scaffold(
    appBar: AppBar(title: Text('${widget.label} · 历史')),
    body: ListView(
      padding: const EdgeInsets.fromLTRB(20, 12, 20, 80),
      children: [
        if (busy) const LinearProgressIndicator(),
        if (error != null) note(error!, color: P.red),
        TextButton(
          onPressed: busy ? null : () => load(),
          child: const Text('重新读取历史'),
        ),
        note('仅展示已保留的字段事件。旧记录未记录的来源和时刻仍显示未知。'),
        if (!busy && rows.isEmpty && error == null) note('尚无字段历史。'),
        for (final row in rows) ...[
          note(
            '记录于 ${row['recorded_at']} · ${switch (row['event_type']) {
              'review' => '用户复核',
              'unreview' => '撤销复核',
              'initial_state' => '初始记录',
              'legacy_baseline' => '原有值，来源未记录',
              'reset_state' => '清除后重置',
              _ => '值已更新',
            }}',
          ),
          _fieldCard(row),
        ],
        if (rows.length < total)
          TextButton(
            onPressed: busy || stale ? null : () => load(more: true),
            child: Text('加载更多历史（${rows.length}/$total）'),
          ),
      ],
    ),
  );
}
