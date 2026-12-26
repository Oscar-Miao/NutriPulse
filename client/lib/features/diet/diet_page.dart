import 'dart:convert';
import 'package:flutter/material.dart';
import '../../core/api.dart';
import '../../core/app_scope.dart';
import '../../core/data.dart';
import '../../ui/design.dart';
import '../../ui/forms.dart';
import '../../ui/snapshot_data.dart';
import 'meal_editor.dart';
import 'scan_page.dart';
import 'photo_draft_panel.dart';
import 'checkin_panel.dart';
import 'decision_card_panel.dart';
import '../profile/measurements_page.dart';

class DietPage extends StatefulWidget {
  const DietPage({super.key});
  @override
  State<DietPage> createState() => _DietPageState();
}

class _DietPageState extends State<DietPage> {
  DateTime date = userToday();
  String lastToday = today();
  int dateRevision = 0;
  @override
  Widget build(BuildContext context) {
    final app = AppScope.of(context);
    if (dayString(date) == lastToday) date = userToday();
    lastToday = today();
    final day = dayString(date);
    return SnapshotData<Json>(
      page: 'diet',
      identity: day,
      decode: object,
      revision: app.revision + dateRevision,
      load: () => app.api.get('/nutrition/days/$day'),
      errorBuilder: (error) => PageBody(
        children: [
          title('饮食日记', subtitle: '$day · 云端服务未连接'),
          Panel(
            child: Column(
              children: [
                Text(error.toString()),
                const SizedBox(height: 12),
                action('重新连接', app.refresh),
              ],
            ),
          ),
          const PendingBanner('meal'),
          const PendingBanner('water'),
          PhotoDraftPanel(date: day),
          banner(
            '先记录一餐',
            '连接失败时保留原请求，可稍后重试',
            Icons.edit_outlined,
            () => mealSheet(context, day, 'lunch'),
          ),
          banner(
            '拍照识餐',
            '联网 Agent 需要云端服务在线',
            Icons.camera_alt_outlined,
            () => chooseScan(context, day),
          ),
          const ArticleFeed(),
        ],
      ),
      builder: (data, readOnly) {
        final summary = data.obj('summary'),
            energy = summary.obj('energy'),
            target = summary.obj('target'),
            macros = summary.obj('macros');
        final hasTarget = summary['has_target'] == true;
        final intakeKcal = energy.n('intake_kcal');
        final targetKcal = target.n('kcal');
        final remainingKcal = energy.n('remaining_kcal');
        final activityKcal = energy.n('activity_kcal');
        final proteinG = macros.n('protein_g');
        final targetProtein = target.n('protein_g');
        final carbG = macros.n('carb_g');
        final fatG = macros.n('fat_g');
        final waterMl = summary.n('water_ml');
        final targetWater = target.n('water_ml');
        const weekdays = ['星期一', '星期二', '星期三', '星期四', '星期五', '星期六', '星期日'];
        final dateEyebrow =
            '${date.month}月${date.day}日 ${weekdays[date.weekday - 1]}';

        return PageBody(
          readOnly: readOnly,
          refresh: () async => app.refresh(),
          children: [
            title(
              '摘要',
              subtitle: dateEyebrow,
              trailing: Row(
                mainAxisSize: MainAxisSize.min,
                children: [
                  pill(
                    '${date.month}月${date.day}日',
                    onTap: () async {
                      final selected = await showDatePicker(
                        context: context,
                        initialDate: date,
                        firstDate: DateTime(2020),
                        lastDate: userToday().add(const Duration(days: 90)),
                      );
                      if (selected != null && mounted) {
                        setState(() {
                          date = selected;
                          dateRevision++;
                        });
                      }
                    },
                  ),
                  const SizedBox(width: 8),
                  InkWell(
                    borderRadius: BorderRadius.circular(18),
                    onTap: () => app.navigate(4),
                    child: Container(
                      width: 34,
                      height: 34,
                      decoration: const BoxDecoration(
                        color: Color(0xFFE5E5EA),
                        shape: BoxShape.circle,
                      ),
                      child: const Icon(
                        Icons.person_rounded,
                        size: 18,
                        color: P.ink,
                      ),
                    ),
                  ),
                ],
              ),
            ),
            const PendingBanner('meal'),
            const PendingBanner('water'),
            DecisionCardPanel(date: day),
            section(
              '置顶',
              trailing: TextButton(
                onPressed: () => mealSheet(context, day, 'lunch'),
                style: TextButton.styleFrom(
                  padding: const EdgeInsets.symmetric(horizontal: 6),
                  minimumSize: Size.zero,
                  tapTargetSize: MaterialTapTargetSize.shrinkWrap,
                ),
                child: const Text('记一餐'),
              ),
            ),
            // Proposal 3: Apple Health 2x2 Bento Summary Grid (pixel-aligned equal heights)
            IntrinsicHeight(
              child: Row(
                crossAxisAlignment: CrossAxisAlignment.stretch,
                children: [
                  Expanded(
                    child: BentoMetricCard(
                      icon: Icons.eco_rounded,
                      tint: remainingKcal < 0 ? P.red : P.green,
                      label: '剩余热量',
                      value: hasTarget ? display(energy['remaining_kcal']) : '--',
                      unit: '千卡',
                      footer: hasTarget
                          ? '已摄 ${display(intakeKcal)} / ${display(targetKcal)}'
                          : '待设定阶段目标',
                      progress: hasTarget && targetKcal > 0
                          ? (intakeKcal / targetKcal).clamp(0, 1)
                          : 0,
                      onTap: () => app.navigate(3),
                    ),
                  ),
                  const SizedBox(width: 10),
                  Expanded(
                    child: BentoMetricCard(
                      icon: Icons.local_fire_department_rounded,
                      tint: P.red,
                      label: '活动能量',
                      value: display(activityKcal),
                      unit: '千卡',
                      footer: hasTarget
                          ? '额外调整 +${display(energy['activity_adjustment_kcal'])}'
                          : '点击查看训练',
                      sparkBars: [
                        180,
                        240,
                        160,
                        290,
                        210,
                        150,
                        activityKcal > 0 ? activityKcal : 40,
                      ],
                      onTap: () => app.navigate(1),
                    ),
                  ),
                ],
              ),
            ),
            const SizedBox(height: 10),
            IntrinsicHeight(
              child: Row(
                crossAxisAlignment: CrossAxisAlignment.stretch,
                children: [
                  Expanded(
                    child: BentoMetricCard(
                      icon: Icons.restaurant_rounded,
                      tint: P.cyan,
                      label: '蛋白质',
                      value: display(proteinG),
                      unit: targetProtein > 0
                          ? '/ ${display(targetProtein)}克'
                          : '克',
                      footer:
                          '碳水 ${display(carbG)}g · 脂肪 ${display(fatG)}g',
                      progress: targetProtein > 0
                          ? (proteinG / targetProtein).clamp(0, 1)
                          : 0,
                      onTap: () => app.navigate(2),
                    ),
                  ),
                  const SizedBox(width: 10),
                  Expanded(
                    child: BentoMetricCard(
                      icon: Icons.water_drop_rounded,
                      tint: P.blue,
                      label: '今日饮水',
                      value: display(waterMl),
                      unit: 'ml',
                      footer: targetWater > 0
                          ? '目标 ${display(targetWater)} ml'
                          : '点此快速补水',
                      progress: targetWater > 0
                          ? (waterMl / targetWater).clamp(0, 1)
                          : 0,
                      onTap: () => runTask(context, () async {
                        await persistAndSend(
                          app,
                          'water',
                          PendingWrite('/water-logs', {
                            'local_date': day,
                            'amount_ml': 250,
                          }),
                        );
                      }),
                    ),
                  ),
                ],
              ),
            ),
            const SizedBox(height: 10),
            Panel(
              padding: const EdgeInsets.symmetric(horizontal: 14, vertical: 12),
              child: Row(
                children: [
                  _macroColumn('碳水', macros['carb_g'], target['carb_g'], P.carb),
                  Container(width: 0.5, height: 42, color: P.line),
                  _macroColumn(
                    '蛋白质',
                    macros['protein_g'],
                    target['protein_g'],
                    P.cyan,
                  ),
                  Container(width: 0.5, height: 42, color: P.line),
                  _macroColumn('脂肪', macros['fat_g'], target['fat_g'], P.yellow),
                ],
              ),
            ),
            if (summary.n('incomplete_macro_items') > 0)
              note(
                '${summary['incomplete_macro_items']} 项食物的宏量未完整填写，占比仅统计已知值',
                color: P.red,
              ),
            if (!hasTarget)
              note('该日期暂无营养目标：请在「浏览」中完善身体档案并选择阶段目标。'),
            CheckinPanel(date: day),
            banner(
              '拍照识餐',
              'AI 识别食物与克数，核对后入账',
              Icons.camera_alt_outlined,
              () => chooseScan(context, day),
              color: P.green,
            ),
            banner(
              '体重与身体测量',
              '快速记录今日体重、体脂与腰围，查看历史趋势',
              Icons.monitor_weight_outlined,
              () => Navigator.push(
                context,
                MaterialPageRoute(builder: (_) => const MeasurementsPage()),
              ),
              color: P.blue,
            ),
            PhotoDraftPanel(date: day),
            section(
              '今日饮食',
              trailing: Text(
                '${data.rows('meals').length} 条记录',
                style: const TextStyle(color: P.secondary, fontSize: 12.5),
              ),
            ),
            for (final meal in mealNames.entries)
              mealCard(
                context,
                meal.key,
                meal.value,
                data
                    .rows('meals')
                    .where((m) => m['meal_type'] == meal.key)
                    .toList(),
                day,
              ),
            Panel(
              child: Column(
                crossAxisAlignment: CrossAxisAlignment.start,
                children: [
                  section(
                    '饮水进度',
                    trailing: const Icon(
                      Icons.water_drop_outlined,
                      color: P.cyan,
                    ),
                  ),
                  Row(
                    mainAxisAlignment: MainAxisAlignment.spaceBetween,
                    children: [
                      metric('今日饮水 ml', summary['water_ml'], color: P.cyan),
                      metric('目标 ml', target['water_ml']),
                    ],
                  ),
                  const SizedBox(height: 12),
                  LinearProgressIndicator(
                    value: target.n('water_ml') > 0
                        ? (summary.n('water_ml') / target.n('water_ml')).clamp(
                            0,
                            1,
                          )
                        : 0,
                    color: P.cyan,
                    backgroundColor: const Color(0xFFE6F9FA),
                    minHeight: 7,
                    borderRadius: BorderRadius.circular(5),
                  ),
                  const SizedBox(height: 10),
                  Wrap(
                    spacing: 6,
                    children: [
                      for (final ml in [200, 300, 500])
                        pill(
                          '+$ml ml',
                          color: P.cyan,
                          onTap: () => runTask(context, () async {
                            await persistAndSend(
                              app,
                              'water',
                              PendingWrite('/water-logs', {
                                'local_date': day,
                                'amount_ml': ml,
                              }),
                            );
                          }),
                        ),
                      pill(
                        '修正总量',
                        onTap: () {
                          var version = summary['water_version'];
                          editSheet(
                            context,
                            '修正 $day 饮水',
                            [
                              Field(
                                'total_ml',
                                '当日总量 ml',
                                value: summary['water_ml'],
                                numeric: true,
                                integer: true,
                                required: true,
                                min: 0,
                                max: 10000,
                              ),
                            ],
                            (body) async {
                              await app.api.put('/water-logs/days/$day', {
                                ...body,
                                'version': version,
                              });
                              app.refresh();
                            },
                            reload: () async {
                              final latest = await app.api.get(
                                '/water-logs/days/$day',
                              );
                              version = latest['version'];
                              app.refresh();
                              return {'total_ml': latest['total_ml']};
                            },
                          );
                        },
                      ),
                    ],
                  ),
                ],
              ),
            ),
            Panel(
              child: Row(
                children: [
                  const Icon(
                    Icons.directions_walk_rounded,
                    size: 31,
                    color: P.green,
                  ),
                  const SizedBox(width: 13),
                  Expanded(
                    child: Column(
                      crossAxisAlignment: CrossAxisAlignment.start,
                      children: [
                        Text(
                          '${summary['steps_source'] == null ? '--' : display(summary['steps'])} 步',
                          style: const TextStyle(
                            fontSize: 20,
                            fontWeight: FontWeight.w700,
                          ),
                        ),
                        note(
                          summary['steps_source'] == null
                              ? '连接运动设备后同步步数'
                              : '${summary['steps_source']} · 同步 ${summary['steps_synced_at']}',
                        ),
                      ],
                    ),
                  ),
                ],
              ),
            ),
            const ArticleFeed(),
          ],
        );
      },
    );
  }

  Widget _macroColumn(
    String label,
    dynamic value,
    dynamic target,
    Color color,
  ) {
    final remaining = value is num && target is num ? target - value : null;
    final percentage = value is num && target is num && target > 0
        ? value * 100 / target
        : null;
    return Expanded(
      child: Column(
        children: [
          Row(
            mainAxisAlignment: MainAxisAlignment.center,
            children: [
              Text(
                label,
                style: TextStyle(
                  color: color,
                  fontWeight: FontWeight.w600,
                  fontSize: 12,
                ),
              ),
              const SizedBox(width: 4),
              Text(
                '${display(percentage)}%',
                style: TextStyle(
                  fontSize: 11,
                  fontWeight: FontWeight.w600,
                  color: percentage != null && percentage > 100
                      ? P.red
                      : P.secondary,
                  fontFeatures: const [FontFeature.tabularFigures()],
                ),
              ),
            ],
          ),
          const SizedBox(height: 3),
          Text(
            '${display(value, 1)} / ${display(target)}g',
            style: const TextStyle(
              fontSize: 11.5,
              fontWeight: FontWeight.w600,
              color: P.ink,
              fontFeatures: [FontFeature.tabularFigures()],
            ),
          ),
          Text(
            '剩余 ${display(remaining, 1)}g',
            style: TextStyle(
              fontSize: 11,
              color: remaining != null && remaining < 0 ? P.red : P.secondary,
              fontFeatures: const [FontFeature.tabularFigures()],
            ),
          ),
        ],
      ),
    );
  }

  Widget mealCard(
    BuildContext context,
    String key,
    String label,
    List<Json> meals,
    String day,
  ) {
    final app = AppScope.of(context);
    final eaten = meals
        .where((m) => m['status'] == 'CONSUMED')
        .expand((m) => m.rows('items'))
        .fold<double>(0, (sum, i) => sum + i.n('kcal'));
    final planned = meals
        .where((m) => m['status'] == 'PLANNED')
        .expand((m) => m.rows('items'))
        .fold<double>(0, (sum, i) => sum + i.n('kcal'));
    return Panel(
      child: Column(
        crossAxisAlignment: CrossAxisAlignment.start,
        children: [
          Row(
            children: [
              Container(
                padding: const EdgeInsets.all(9),
                decoration: BoxDecoration(
                  color: P.softGreen,
                  borderRadius: BorderRadius.circular(12),
                ),
                child: Icon(
                  key == 'breakfast'
                      ? Icons.wb_sunny_outlined
                      : key == 'dinner'
                      ? Icons.nightlight_outlined
                      : Icons.rice_bowl_outlined,
                  color: P.deepGreen,
                  size: 21,
                ),
              ),
              const SizedBox(width: 10),
              Expanded(
                child: Text(
                  label,
                  style: const TextStyle(
                    fontWeight: FontWeight.w700,
                    fontSize: 16,
                  ),
                ),
              ),
              Text(
                eaten == 0 && planned > 0
                    ? '计划 ${display(planned)} kcal'
                    : planned > 0
                    ? '${display(eaten)} +${display(planned)} kcal'
                    : '${display(eaten)} kcal',
                style: TextStyle(
                  fontSize: 12,
                  color: eaten == 0 && planned > 0 ? P.blue : P.muted,
                  fontWeight: eaten == 0 && planned > 0
                      ? FontWeight.w600
                      : FontWeight.normal,
                ),
              ),
              IconButton(
                tooltip: '添加$label',
                onPressed: () => mealSheet(context, day, key),
                icon: const Icon(Icons.add_circle_outline, color: P.green),
              ),
            ],
          ),
          if (meals.isEmpty) note('还没有记录，点击 + 添加'),
          for (final meal in meals)
            Padding(
              padding: const EdgeInsets.only(top: 10),
              child: Column(
                crossAxisAlignment: CrossAxisAlignment.start,
                children: [
                  const Divider(color: P.line),
                  for (final item in meal.rows('items'))
                    Row(
                      children: [
                        Expanded(
                          child: Text(
                            '${item['display_name']} · ${display(item['amount'], 1)}${item['unit']}',
                            style: const TextStyle(fontSize: 13),
                          ),
                        ),
                        Text(
                          '${display(item['kcal'])} kcal',
                          style: const TextStyle(fontSize: 12, color: P.muted),
                        ),
                      ],
                    ),
                  const SizedBox(height: 8),
                  Wrap(
                    spacing: 6,
                    runSpacing: 6,
                    children: [
                      pill(
                        meal['status'] == 'PLANNED' ? '计划 · 尚未计入摄入' : '已吃过',
                        color: meal['status'] == 'PLANNED'
                            ? P.blue
                            : P.deepGreen,
                      ),
                      if (meal['status'] == 'PLANNED')
                        pill(
                          '确认吃过',
                          onTap: () => runTask(context, () async {
                            await app.api.patch('/meals/${meal['id']}', {
                              'status': 'CONSUMED',
                              'version': meal['version'],
                            });
                            app.refresh();
                          }, onConflict: app.refresh),
                        ),
                      pill(
                        '编辑',
                        onTap: () =>
                            mealSheet(context, day, key, original: meal),
                      ),
                      pill(
                        '删除',
                        color: P.red,
                        onTap: () => runTask(context, () async {
                          if (!await confirm(
                            context,
                            '删除餐食记录？',
                            '删除后可在 5 秒内撤销。',
                          )) {
                            return;
                          }
                          final removed = await app.api.delete(
                            '/meals/${meal['id']}',
                            {'version': meal['version']},
                          );
                          app.refresh();
                          if (!context.mounted) return;
                          ScaffoldMessenger.of(context).showSnackBar(
                            SnackBar(
                              duration: const Duration(seconds: 5),
                              content: const Text('餐食已删除'),
                              action: SnackBarAction(
                                label: '撤销',
                                onPressed: () => runTask(context, () async {
                                  await app.api.post(
                                    '/meals/${meal['id']}/restore',
                                    {'version': removed['version']},
                                  );
                                  app.refresh();
                                }, onConflict: app.refresh),
                              ),
                            ),
                          );
                        }, onConflict: app.refresh),
                      ),
                    ],
                  ),
                ],
              ),
            ),
        ],
      ),
    );
  }
}

class ArticleFeed extends StatefulWidget {
  const ArticleFeed({super.key});
  @override
  State<ArticleFeed> createState() => _ArticleFeedState();
}

class _ArticleFeedState extends State<ArticleFeed> {
  @override
  Widget build(BuildContext context) {
    final app = AppScope.of(context);
    return RemoteData<Json>(
      key: ValueKey(app.api.baseUrl),
      revision: app.revision,
      errorBuilder: (_) => const SizedBox.shrink(),
      load: () async {
        try {
          final result = await app.api.get('/articles');
          await app.device.write(
            'articles:${app.api.baseUrl}',
            jsonEncode({
              'items': result['items'],
              'saved_at': DateTime.now().toIso8601String(),
            }),
          );
          return result;
        } on ApiException {
          final cached = await app.device.read('articles:${app.api.baseUrl}');
          if (cached == null) rethrow;
          return object(jsonDecode(cached));
        }
      },
      builder: (data) {
        final items = data
            .rows('items')
            .where(
              (item) =>
                  item['expires_at'] == null ||
                  DateTime.parse(item.s('expires_at')).isAfter(DateTime.now()),
            )
            .toList();
        if (items.isEmpty) return const SizedBox.shrink();
        return Column(
          crossAxisAlignment: CrossAxisAlignment.start,
          children: [
            section('每日健康资讯'),
            if (data['saved_at'] != null) note('离线缓存 · ${data['saved_at']}'),
            SizedBox(
              height: 226,
              child: PageView(
                children: items
                    .map(
                      (item) => Padding(
                        padding: const EdgeInsets.only(right: 4),
                        child: Panel(
                          padding: EdgeInsets.zero,
                          child: InkWell(
                            onTap: () => runTask(
                              context,
                              () => app.device.openUrl(item.s('source_url')),
                            ),
                            child: Column(
                              crossAxisAlignment: CrossAxisAlignment.start,
                              children: [
                                ClipRRect(
                                  borderRadius: const BorderRadius.vertical(
                                    top: Radius.circular(16),
                                  ),
                                  child: item.s('cover_url').isEmpty
                                      ? Container(
                                          height: 125,
                                          color: P.softGreen,
                                          alignment: Alignment.center,
                                          child: const Icon(
                                            Icons.eco,
                                            size: 45,
                                            color: P.green,
                                          ),
                                        )
                                      : Image.network(
                                          item.s('cover_url'),
                                          height: 125,
                                          width: double.infinity,
                                          fit: BoxFit.cover,
                                          errorBuilder: (_, error, stack) =>
                                              Container(
                                                height: 125,
                                                color: P.softGreen,
                                                child: const Center(
                                                  child: Icon(
                                                    Icons.eco,
                                                    color: P.green,
                                                  ),
                                                ),
                                              ),
                                        ),
                                ),
                                Padding(
                                  padding: const EdgeInsets.fromLTRB(
                                    14,
                                    10,
                                    14,
                                    0,
                                  ),
                                  child: Text(
                                    item.s('title'),
                                    maxLines: 2,
                                    overflow: TextOverflow.ellipsis,
                                    style: const TextStyle(
                                      fontWeight: FontWeight.w700,
                                    ),
                                  ),
                                ),
                                Padding(
                                  padding: const EdgeInsets.symmetric(
                                    horizontal: 14,
                                  ),
                                  child: note(item.s('source')),
                                ),
                              ],
                            ),
                          ),
                        ),
                      ),
                    )
                    .toList(),
              ),
            ),
            note('左右滑动查看资讯，点击阅读原文'),
          ],
        );
      },
    );
  }
}
