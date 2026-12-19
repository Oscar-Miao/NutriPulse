import 'package:flutter/material.dart';
import '../../core/api.dart';
import '../../core/data.dart';
import '../../ui/design.dart';

const _components = {
  'macro': '营养缺口',
  'calorie': '热量',
  'preference': '偏好',
  'stage': '阶段',
  'scenario': '场景',
  'diversity': '多样性',
  'feedback': '反馈',
};
const _categories = {
  'like_food': '喜欢食材',
  'dislike_food': '不喜欢食材',
  'cuisine': '菜系',
  'spice': '辣度',
  'flavor': '口味',
  'scenario': '场景',
};

void validateRecommendationEvidence(List<Json> items) {
  for (final item in items) {
    for (final key in ['ranking_version', 'scenario_mode']) {
      if (item[key] != null && item[key] is! String) {
        throw ApiException('推荐排序版本无效', code: 'INVALID_RESPONSE');
      }
    }
    for (final key in ['score_components', 'scoring_weights']) {
      if (item[key] != null &&
          (item[key] is! Map<String, dynamic> ||
              _components.keys.any(
                (name) =>
                    item.obj(key)[name] is! num ||
                    !(item.obj(key)[name] as num).isFinite,
              ))) {
        throw ApiException('推荐分项依据无效', code: 'INVALID_RESPONSE');
      }
    }
    final features = item['recipe_features'];
    if (features != null &&
        (features is! Map<String, dynamic> ||
            [
              'cuisine_label',
              'spice_label',
              'scenario_label',
              'preference_metadata_source',
            ].any(
              (key) => features[key] != null && features[key] is! String,
            ))) {
      throw ApiException('推荐标签快照无效', code: 'INVALID_RESPONSE');
    }
    final rows = item['preference_evidence'];
    if (rows != null &&
        (rows is! List ||
            rows.any(
              (row) =>
                  row is! Map<String, dynamic> ||
                  [
                    'category',
                    'value_code',
                    'label',
                    'component',
                  ].any((key) => row[key] is! String) ||
                  row['matched'] != null && row['matched'] is! bool ||
                  ['weight', 'contribution'].any(
                    (key) => row[key] is! num || !(row[key] as num).isFinite,
                  ),
            ))) {
      throw ApiException('推荐偏好匹配依据无效', code: 'INVALID_RESPONSE');
    }
  }
}

class RecommendationEvidence extends StatelessWidget {
  final Json item;
  const RecommendationEvidence({super.key, required this.item});
  @override
  Widget build(BuildContext context) {
    final features = item.obj('recipe_features'),
        components = item.obj('score_components'),
        weights = item.obj('scoring_weights');
    return ExpansionTile(
      tilePadding: EdgeInsets.zero,
      title: const Text('匹配分与偏好依据'),
      children: [
        Column(
          crossAxisAlignment: CrossAxisAlignment.stretch,
          children: [
            if (item['recipe_features'] == null)
              note('此历史推荐未记录菜系和辣度快照，不能用当前目录补齐。')
            else ...[
              note(
                '菜系：${features['cuisine_label'] ?? '未记录'} · 辣度：${features['spice_label'] ?? '未记录'}',
              ),
              note('场景：${features['scenario_label'] ?? '未记录'}'),
              note(
                '标签来源：${features['preference_metadata_source'] ?? '未记录'}；Demo 标签不代表真实餐厅做法。',
              ),
            ],
            if (item['preference_evidence'] == null)
              note('此历史推荐未记录逐项偏好匹配。')
            else if (item.rows('preference_evidence').isEmpty)
              note('当时没有设置加权偏好，偏好分采用中立值。')
            else ...[
              note('下面是生成该推荐时保存的匹配结果；后续修改偏好不会改写这些依据。'),
              for (final row in item.rows('preference_evidence'))
                ListTile(
                  contentPadding: EdgeInsets.zero,
                  title: Text(
                    '${_categories[row['category']] ?? row['category']} · ${row['label']}',
                  ),
                  subtitle: Text(
                    '权重 ${row['weight']} · ${row['matched'] == null
                        ? '标签未记录/未支持，未计分'
                        : row['matched'] == true
                        ? '已匹配'
                        : '未匹配'}\n'
                    '${_components[row['component']] ?? row['component']}原始贡献：${(row['contribution'] as num) > 0 ? '+' : ''}${row['contribution']} 分',
                  ),
                ),
            ],
            if (item['scenario_mode'] != null && item['scenario_mode'] != 'any')
              note('本次指定单一场景，场景优先权重未用于跨场景比较。'),
            if (components.isEmpty)
              note('此历史推荐未记录分项分数。')
            else ...[
              note('分项为 0–100 分；偏好加减后限制在此范围，再按配置权重合成。显式负反馈另按服务器规则降低展示优先级。'),
              for (final entry in _components.entries)
                note(
                  '${entry.value}：${components[entry.key]}${weights.isEmpty ? '（权重未记录）' : ' × ${(weights[entry.key] as num) * 100}%'}',
                ),
            ],
            SelectableText('排序版本：${item['ranking_version'] ?? '未记录'}'),
          ],
        ),
      ],
    );
  }
}
