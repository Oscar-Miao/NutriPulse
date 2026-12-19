import 'package:flutter/material.dart';
import '../../core/data.dart';
import '../../ui/design.dart';

/// Edits a draft; the containing form validates it before an API preview.
class WeightedPreferencesEditor extends StatelessWidget {
  final Json categories;
  final List<Json> rows;
  final List<String> identities;
  final bool busy;
  final VoidCallback changed;
  const WeightedPreferencesEditor({
    super.key,
    required this.categories,
    required this.rows,
    required this.identities,
    required this.busy,
    required this.changed,
  });

  @override
  Widget build(BuildContext context) => Panel(
    child: Column(
      crossAxisAlignment: CrossAxisAlignment.stretch,
      children: [
        section('加权偏好（只排序）'),
        note('可添加多个菜系、辣度、场景或食材。正权重更偏好，负权重少推荐，0 为中立。食材喜恶由类别指定，强度为 0–1。'),
        note('软偏好不会放宽过敏、忌口、预算和烹饪时长限制；菜谱没有相关标签时不猜测。跨场景比较请将默认场景设为“按偏好跨场景”。'),
        for (var index = 0; index < rows.length; index++) ...[
          const Divider(),
          Row(
            children: [
              Expanded(child: Text('偏好 ${index + 1}')),
              IconButton(
                tooltip: '移除此条偏好',
                onPressed: busy
                    ? null
                    : () {
                        rows.removeAt(index);
                        identities.removeAt(index);
                        changed();
                      },
                icon: const Icon(Icons.close),
              ),
            ],
          ),
          if (rows[index]['category'] != null &&
              !categories.containsKey(rows[index]['category']))
            note('原类别 ${rows[index]['category']} 未支持，请明确改选或移除', color: P.red),
          DropdownButtonFormField<String>(
            key: ValueKey(
              '${identities[index]}-category-${rows[index]['category']}',
            ),
            initialValue: categories.containsKey(rows[index]['category'])
                ? rows[index]['category'] as String
                : null,
            isExpanded: true,
            decoration: const InputDecoration(labelText: '偏好类别'),
            items: [
              for (final entry in categories.entries)
                DropdownMenuItem(
                  value: entry.key,
                  child: Text(object(entry.value).s('label')),
                ),
            ],
            validator: (value) => value == null ? '请选择支持的偏好类别' : null,
            onChanged: busy
                ? null
                : (value) {
                    rows[index]['category'] = value;
                    rows[index]['value_code'] = null;
                    changed();
                  },
          ),
          const SizedBox(height: 10),
          if (rows[index]['value_code'] != null &&
              !object(
                categories[rows[index]['category']],
              ).obj('values').containsKey(rows[index]['value_code']))
            note('原标签 ${rows[index]['value_code']} 未支持，请明确改选', color: P.red),
          DropdownButtonFormField<String>(
            key: ValueKey(
              '${identities[index]}-value-${rows[index]['category']}-${rows[index]['value_code']}',
            ),
            initialValue:
                object(
                  categories[rows[index]['category']],
                ).obj('values').containsKey(rows[index]['value_code'])
                ? rows[index]['value_code'] as String
                : null,
            isExpanded: true,
            decoration: const InputDecoration(labelText: '偏好标签'),
            items: [
              for (final entry in object(
                categories[rows[index]['category']],
              ).obj('values').entries)
                DropdownMenuItem(
                  value: entry.key,
                  child: Text(entry.value as String),
                ),
            ],
            validator: (value) => value == null ? '请选择支持的偏好标签' : null,
            onChanged: busy || !categories.containsKey(rows[index]['category'])
                ? null
                : (value) {
                    rows[index]['value_code'] = value;
                    changed();
                  },
          ),
          const SizedBox(height: 10),
          TextFormField(
            key: ValueKey('${identities[index]}-weight'),
            initialValue: rows[index]['weight']?.toString() ?? '',
            enabled: !busy,
            keyboardType: const TextInputType.numberWithOptions(
              decimal: true,
              signed: true,
            ),
            decoration: const InputDecoration(labelText: '优先权重（-1 至 1）'),
            validator: (value) {
              final parsed = double.tryParse(value!.trim());
              if (parsed == null ||
                  !parsed.isFinite ||
                  parsed < -1 ||
                  parsed > 1) {
                return '请输入 -1 至 1 的有限数值';
              }
              if ([
                    'like_food',
                    'dislike_food',
                  ].contains(rows[index]['category']) &&
                  parsed < 0) {
                return '食材喜恶强度须为 0–1';
              }
              return null;
            },
            onChanged: (value) => rows[index]['weight'] = value,
          ),
        ],
        TextButton.icon(
          onPressed: busy
              ? null
              : () {
                  rows.add({
                    'category': null,
                    'value_code': null,
                    'weight': '',
                  });
                  identities.add(operationKey());
                  changed();
                },
          icon: const Icon(Icons.add),
          label: const Text('添加加权偏好'),
        ),
      ],
    ),
  );
}
