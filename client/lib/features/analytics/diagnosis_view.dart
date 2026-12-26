import 'package:flutter/material.dart';
import '../../core/data.dart';
import '../../ui/design.dart';

/// A report keeps its own period and evidence, including when viewing history.
class DiagnosisView extends StatelessWidget {
  final Json report;
  const DiagnosisView(this.report, {super.key});

  @override
  Widget build(BuildContext context) => Column(
    crossAxisAlignment: CrossAxisAlignment.start,
    children: [
      note(
        '版本 ${report['version']} · ${report['source'] == 'agent-v1' ? '联网 AI 建议' : '本地规则建议'}',
      ),
      note('${report['start']} — ${report['end']} · ${report['created_at']}'),
      note(
        report['confidence'] == null
            ? '置信度未评估'
            : '置信度 ${display(report.n('confidence') * 100)}%（生成方估计）',
      ),
      for (final observation in report['observations'] as List)
        Text('• $observation'),
      const SizedBox(height: 10),
      for (final advice in report.rows('advice_details'))
        if (advice.rows('evidence_refs').isEmpty)
          note(advice.s('text'))
        else
          ExpansionTile(
            tilePadding: EdgeInsets.zero,
            title: Text(advice.s('text'), style: const TextStyle(fontSize: 14)),
            subtitle: const Text('展开查看依据', style: TextStyle(fontSize: 12)),
            children: [
              for (final ref in advice.rows('evidence_refs'))
                Align(
                  alignment: Alignment.centerLeft,
                  child: Text(
                    '${ref['period']} · ${metricLabels[ref['metric']] ?? ref['metric']}：${display(ref['value'], _integerMetrics.contains(ref['metric']) ? 0 : 1)}',
                  ),
                ),
              const SizedBox(height: 8),
            ],
          ),
      ExpansionTile(
        tilePadding: EdgeInsets.zero,
        title: const Text('生成信息', style: TextStyle(fontSize: 12)),
        children: [
          Align(
            alignment: Alignment.centerLeft,
            child: SelectableText(
              '模型：${report['model_name']}\n提示词版本：${report['prompt_version']}\n输入快照指纹：${report['input_hash']}',
            ),
          ),
        ],
      ),
      note('以上为估算与生活方式建议，不替代专业医疗意见。'),
    ],
  );
}

const _integerMetrics = {
  'target_days',
  'logged_days',
  'completed_target_days',
  'workout_count',
  'water_ml',
  'water_target_ml',
};

const metricLabels = {
  'intake_kcal': '摄入 kcal',
  'expenditure_kcal': '总消耗 kcal',
  'net_kcal': '净差 kcal',
  'bmr_kcal': '基础代谢 kcal',
  'activity_kcal': '活动消耗 kcal',
  'workout_count': '运动次数',
  'training_volume': '力量容量 kg',
  'water_ml': '饮水 ml',
  'water_target_ml': '饮水目标 ml',
  'protein_g': '蛋白质 g',
  'protein_target_g': '蛋白质目标 g',
  'target_days': '有目标天数',
  'logged_days': '有记录天数',
  'completed_target_days': '已结束且有目标天数',
  'completed_mean_net_kcal': '已结束日期平均净差 kcal',
};
