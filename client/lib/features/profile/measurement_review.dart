import 'package:flutter/material.dart';
import '../../core/api.dart';
import '../../core/data.dart';
import '../../ui/design.dart';

void validateMeasurementReview(dynamic value) {
  if (value is! Map<String, dynamic> ||
      value['notice'] is! String ||
      value['rule_version'] is! String ||
      value['requires_review'] is! bool ||
      value['fields'] is! List) {
    throw ApiException('测量比较响应无效', code: 'INVALID_RESPONSE');
  }
  for (final field in value['fields']) {
    if (field is! Map<String, dynamic> ||
        field['label'] is! String ||
        field['unit'] is! String ||
        ![
          'not_recorded',
          'time_unknown',
          'no_comparable_neighbor',
          'compared',
        ].contains(field['status']) ||
        field['comparisons'] is! List) {
      throw ApiException('测量比较字段无效', code: 'INVALID_RESPONSE');
    }
    if ((field['status'] == 'compared') !=
        (field['comparisons'] as List).isNotEmpty) {
      throw ApiException('测量比较状态与明细不一致', code: 'INVALID_RESPONSE');
    }
    for (final row in field['comparisons']) {
      if (row is! Map<String, dynamic> ||
          row['measurement_id'] is! String ||
          row['source_type'] is! String ||
          row['measured_at'] is! String ||
          DateTime.tryParse(row['measured_at']) == null ||
          row['value'] is! num ||
          !(row['value'] as num).isFinite ||
          row['delta'] is! num ||
          !(row['delta'] as num).isFinite ||
          row['requires_review'] is! bool ||
          !['before', 'after', 'same_instant'].contains(row['direction'])) {
        throw ApiException('相邻测量比较无效', code: 'INVALID_RESPONSE');
      }
    }
  }
  final flagged = (value['fields'] as List).any(
    (field) => (field['comparisons'] as List).any(
      (row) => row['requires_review'] == true,
    ),
  );
  if (flagged != value['requires_review']) {
    throw ApiException('测量复核状态与比较依据不一致', code: 'INVALID_RESPONSE');
  }
}

void validateMeasurementPreview(Json response, Json submitted) {
  validateMeasurementReview(response['review']);
  final candidate = response['candidate'];
  if (candidate is! Map<String, dynamic> ||
      response['version'] != submitted['version'] ||
      response['input_fingerprint'] is! String ||
      !RegExp(r'^[0-9a-f]{64}$').hasMatch(response['input_fingerprint']) ||
      candidate['measured_at'] is! String ||
      !RegExp(r'(Z|[+-]\d{2}:\d{2})$').hasMatch(candidate['measured_at']) ||
      DateTime.tryParse(candidate['measured_at']) !=
          DateTime.tryParse(submitted['measured_at']) ||
      [
        'weight_kg',
        'body_fat_pct',
        'waist_cm',
      ].any((key) => candidate[key] != submitted[key])) {
    throw ApiException('测量预览与输入不一致，未保存', code: 'INVALID_RESPONSE');
  }
}

class MeasurementReview extends StatelessWidget {
  final Json data;
  final bool expanded;
  const MeasurementReview({
    super.key,
    required this.data,
    this.expanded = false,
  });

  @override
  Widget build(BuildContext context) {
    final flagged = data['requires_review'] as bool;
    final content = Column(
      crossAxisAlignment: CrossAxisAlignment.stretch,
      children: [
        note(data.s('notice')),
        for (final field in data.rows('fields')) ...[
          if (field['comparisons'].isEmpty)
            note(
              '${field['label']}：${{'not_recorded': '本次未记录', 'time_unknown': '原测量时间或独立来源时刻未知，未比较', 'no_comparable_neighbor': '前后 7 天无有效相邻值，无法比较'}[field['status']]}',
            ),
          for (final row in field.rows('comparisons'))
            Padding(
              padding: const EdgeInsets.only(top: 8),
              child: Column(
                crossAxisAlignment: CrossAxisAlignment.stretch,
                children: [
                  note(
                    '${field['label']}与${{'before': '前一', 'after': '后一', 'same_instant': '同刻'}[row['direction']]}测量相比：${row['delta']} ${field['unit'] == '%' ? '个百分点' : field['unit']}${row['requires_review'] == true ? ' · 请核对录入' : ''}',
                    color: row['requires_review'] == true ? P.red : P.muted,
                  ),
                  note(
                    '参照 ${row['value']} ${field['unit']} · ${row['measured_at']}\n来源 ${measurementSourceNames[row['source_type']] ?? row['source_type']} · 记录 ${row['measurement_id']}',
                  ),
                ],
              ),
            ),
        ],
        note('比较随保留的历史记录变化；不表示医学验证，也不替代“字段来源与复核”。规则 ${data['rule_version']}'),
      ],
    );
    return expanded
        ? content
        : ExpansionTile(
            tilePadding: EdgeInsets.zero,
            title: Text(
              flagged ? '测量变化提示：请核对' : '查看录入比较依据',
              style: TextStyle(color: flagged ? P.red : null),
            ),
            children: [content],
          );
  }
}

Future<bool> confirmMeasurementReview(
  BuildContext context,
  Json review,
) async =>
    await showDialog<bool>(
      context: context,
      builder: (context) => AlertDialog(
        title: const Text('请核对测量变化'),
        content: SingleChildScrollView(
          child: MeasurementReview(data: review, expanded: true),
        ),
        actions: [
          TextButton(
            onPressed: () => Navigator.pop(context, false),
            child: const Text('返回修改'),
          ),
          FilledButton(
            onPressed: () => Navigator.pop(context, true),
            child: const Text('已核对，保存原值'),
          ),
        ],
      ),
    ) ==
    true;
