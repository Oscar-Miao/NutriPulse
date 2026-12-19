import 'package:flutter/material.dart';
import '../../core/api.dart';
import '../../core/data.dart';
import '../../ui/design.dart';

bool _strings(dynamic value) =>
    value is List && value.every((item) => item is String);

void validateTrainingContext(dynamic raw) {
  if (raw is! Map<String, dynamic> ||
      raw['version'] is! String ||
      raw['notice'] is! String ||
      raw['goal_label'] != null && raw['goal_label'] is! String ||
      !_strings(raw['notes']) ||
      raw['values'] is! Map<String, dynamic>) {
    throw ApiException('训练配置上下文响应无效', code: 'INVALID_RESPONSE');
  }
  final values = object(raw['values']);
  if (values['equipment_confirmed'] is! bool ||
      values['days_per_week'] is! int ||
      values['session_minutes'] is! int ||
      [
        'equipment',
        'liked_exercises',
        'avoided_exercises',
      ].any((key) => !_strings(values[key]))) {
    throw ApiException('训练配置快照字段无效', code: 'INVALID_RESPONSE');
  }
}

void validateTrainingPlan(Json plan) {
  final match = plan['profile_match'];
  if (match != null &&
      (match is! Map<String, dynamic> ||
          match['matches'] is! bool ||
          match['training_version'] is! String ||
          match['notice'] is! String ||
          [
            'reasons',
            'notes',
            'liked_matches',
            'avoided_matches',
          ].any((key) => !_strings(match[key])) ||
          match['required_equipment'] != null &&
              !_strings(match['required_equipment']))) {
    throw ApiException('计划配置匹配响应无效', code: 'INVALID_RESPONSE');
  }
}

void validateActiveTraining(Json plan) {
  if (plan['training_snapshot'] != null) {
    validateTrainingContext(plan['training_snapshot']);
  }
  if (plan['training_snapshot_cleared_at'] != null &&
      plan['training_snapshot_cleared_at'] is! String) {
    throw ApiException('训练快照清除状态无效', code: 'INVALID_RESPONSE');
  }
  if (plan['current_training_context'] != null) {
    validateTrainingContext(plan['current_training_context']);
  }
  for (final session in plan.rows('week_sessions')) {
    if (session['training_context'] != null) {
      validateTrainingContext(session['training_context']);
    }
    final suggestions = session['replacement_suggestions'];
    if (suggestions != null &&
        (suggestions is! List ||
            suggestions.any(
              (row) =>
                  row is! Map<String, dynamic> ||
                  row['from'] is! String ||
                  row['replacement_name'] is! String ||
                  row['source'] is! String ||
                  row['liked'] is! bool,
            ))) {
      throw ApiException('官方替代提示响应无效', code: 'INVALID_RESPONSE');
    }
  }
}

class TrainingSnapshot extends StatelessWidget {
  final Json plan;
  const TrainingSnapshot({super.key, required this.plan});
  @override
  Widget build(BuildContext context) {
    final snapshot = plan.obj('training_snapshot'),
        values = snapshot.obj('values');
    return ExpansionTile(
      tilePadding: EdgeInsets.zero,
      title: const Text('启用时的训练配置'),
      children: [
        if (snapshot.isEmpty)
          note(
            plan['training_snapshot_cleared_at'] == null
                ? '此历史计划未记录训练偏好快照，不能使用当前值补齐。'
                : '训练偏好与伤痛快照已随档案清空删除。时间：${plan['training_snapshot_cleared_at']}',
          )
        else
          Column(
            crossAxisAlignment: CrossAxisAlignment.stretch,
            children: [
              note(snapshot.s('notice')),
              note(
                '当时目标：${snapshot['goal_label'] ?? '未设置'}；每周 ${values['days_per_week']} 天，每次 ${values['session_minutes']} 分钟。',
              ),
              note(
                values['equipment_confirmed'] == true
                    ? '当时已确认器械：${(values['equipment'] as List).isEmpty ? '无器械' : (values['equipment'] as List).join('、')}'
                    : '当时器械可用性未确认。',
              ),
              note('喜欢动作：${(values['liked_exercises'] as List).join('、')}'),
              note('排斥动作：${(values['avoided_exercises'] as List).join('、')}'),
              for (final text in snapshot['notes'] as List)
                note('当时自填提醒：$text', color: P.red),
              SelectableText('当时训练版本：${snapshot['version']}'),
              note('这是启用时的冻结记录。当前动作提醒使用最新配置，之后编辑不会回写此快照。'),
            ],
          ),
      ],
    );
  }
}
