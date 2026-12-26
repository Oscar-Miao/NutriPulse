import 'dart:convert';
import 'dart:math';
import 'package:flutter/material.dart';
import '../../core/app_scope.dart';
import '../../core/data.dart';
import '../../ui/design.dart';
import '../../ui/forms.dart';
import 'chat_page.dart';
import 'recommendation_evidence.dart';

String _defaultMealForNow() {
  final h = userNow().hour;
  if (h < 10) return 'breakfast';
  if (h < 14) return 'lunch';
  if (h < 16) return 'snack';
  return 'dinner';
}

class EatPage extends StatefulWidget {
  const EatPage({super.key});
  @override
  State<EatPage> createState() => _EatPageState();
}

class _EatPageState extends State<EatPage> {
  static const _quickCravings = ['15分钟高蛋白', '雨天热汤面', '解馋不爆卡', '外卖少油'];

  late String meal = _defaultMealForNow();
  String scenario = 'self_cook';
  String pageDay = today();
  bool busy = false;
  bool scenarioTouched = false;
  int seenRevision = -1;
  int _featuredIndex = 0;
  String? _autoLoadedKey;
  Json? recommendations;
  String? error;
  final TextEditingController _cravingCtrl = TextEditingController();

  @override
  void dispose() {
    _cravingCtrl.dispose();
    super.dispose();
  }

  @override
  void didChangeDependencies() {
    super.didChangeDependencies();
    final revision = AppScope.of(context).revision;
    if (revision != seenRevision) {
      recommendations = null;
      error = null;
      _featuredIndex = 0;
      _autoLoadedKey = null;
      seenRevision = revision;
    }
  }

  Future<List<Json>> loadBudget(AppController app) async {
    final data = await Future.wait([
      app.api.get('/analytics/days?date=${today()}'),
      app.api.get('/profile'),
    ]);
    if (!scenarioTouched) {
      final preferred = data[1].obj('dining').s('preferred_scenario');
      if (scenarioNames.containsKey(preferred)) {
        scenario = preferred;
      }
    }
    return data;
  }

  Future<void> recommend({
    bool shuffle = false,
    String? avoid,
    bool showBlindBox = false,
  }) async {
    final app = AppScope.of(context);
    if (pageDay != today()) {
      setState(() {
        pageDay = today();
        recommendations = null;
      });
      app.refresh();
    }
    setState(() {
      busy = true;
      error = null;
    });
    try {
      final data = await app.api.post('/recommendations/meals', {
        'local_date': pageDay,
        'meal_type': meal,
        'scenario': scenario,
        'shuffle': shuffle,
        'avoid_recipe_id': ?avoid,
      });
      validateRecommendationEvidence(data.rows('items'));
      if (!mounted) return;
      setState(() {
        recommendations = data;
        _featuredIndex = 0;
      });
      final snapshot = object(
        jsonDecode(data.obj('session').s('context_snapshot_json')),
      );
      if (showBlindBox && shuffle && data.rows('items').isNotEmpty) {
        await showDialog(
          context: context,
          builder: (c) => BlindBoxDialog(
            snapshot.obj('blind_box'),
            data.rows('items').first.s('title'),
          ),
        );
      }
    } on Exception catch (e) {
      if (mounted) setState(() => error = e.toString());
    } finally {
      if (mounted) setState(() => busy = false);
    }
  }

  Future<void> _pickMeal(BuildContext context) async {
    final picked = await showModalBottomSheet<String>(
      context: context,
      useSafeArea: true,
      backgroundColor: P.surface,
      shape: const RoundedRectangleBorder(
        borderRadius: BorderRadius.vertical(top: Radius.circular(24)),
      ),
      builder: (c) => Padding(
        padding: const EdgeInsets.fromLTRB(16, 16, 16, 24),
        child: Column(
          mainAxisSize: MainAxisSize.min,
          crossAxisAlignment: CrossAxisAlignment.start,
          children: [
            const Padding(
              padding: EdgeInsets.symmetric(horizontal: 8, vertical: 6),
              child: Text(
                '选择餐次',
                style: TextStyle(fontSize: 17, fontWeight: FontWeight.w700),
              ),
            ),
            for (final entry in mealNames.entries)
              ListTile(
                shape: RoundedRectangleBorder(
                  borderRadius: BorderRadius.circular(12),
                ),
                title: Text(
                  entry.value,
                  style: TextStyle(
                    fontWeight: meal == entry.key
                        ? FontWeight.w700
                        : FontWeight.w500,
                    color: meal == entry.key ? P.blue : P.ink,
                  ),
                ),
                trailing: meal == entry.key
                    ? const Icon(Icons.check_rounded, color: P.blue)
                    : null,
                onTap: () => Navigator.pop(c, entry.key),
              ),
          ],
        ),
      ),
    );
    if (picked != null && picked != meal && mounted) {
      setState(() {
        meal = picked;
        recommendations = null;
        _featuredIndex = 0;
      });
      await recommend();
    }
  }

  void _scheduleAutoLoad(bool hasTarget, bool isActiveTab) {
    if (!isActiveTab || !hasTarget || busy || recommendations != null || error != null) {
      return;
    }
    final key = '$seenRevision|$pageDay|$meal|$scenario';
    if (_autoLoadedKey == key) return;
    _autoLoadedKey = key;
    WidgetsBinding.instance.addPostFrameCallback((_) {
      if (mounted &&
          AppScope.of(context).tab == 2 &&
          recommendations == null &&
          !busy &&
          error == null) {
        recommend();
      }
    });
  }

  Future<void> _openCravingChat(BuildContext context, [String? preset]) async {
    final text = (preset ?? _cravingCtrl.text).trim();
    if (preset == null && text.isNotEmpty) {
      _cravingCtrl.clear();
    }
    await runTask(
      context,
      () => openChat(context, initialPrompt: text.isEmpty ? null : text),
    );
  }

  @override
  Widget build(BuildContext context) {
    final app = AppScope.of(context);
    return RemoteData<List<Json>>(
      key: ValueKey('${app.api.baseUrl}|${today()}'),
      revision: app.revision,
      load: () => loadBudget(app),
      builder: (data) {
        final summary = data[0];
        final hasTarget = summary['has_target'] == true;
        final remaining = summary.obj('energy')['remaining_kcal'];
        final proteinNow = summary.obj('macros')['protein_g'];
        final proteinTarget = summary.obj('target')['protein_g'];
        _scheduleAutoLoad(hasTarget, app.tab == 2);

        final items = recommendations?.rows('items') ?? const <Json>[];
        final activeIdx = items.isEmpty
            ? 0
            : _featuredIndex.clamp(0, items.length - 1);
        final featured = items.isEmpty ? null : items[activeIdx];
        final mealLabel = mealNames[meal] ?? '本餐';

        return PageBody(
          refresh: () async {
            _autoLoadedKey = null;
            app.refresh();
          },
          children: [
            title(
              '吃什么',
              subtitle: hasTarget
                  ? '$mealLabel灵感 · 还可摄入 ${display(remaining)} 千卡 · 蛋白 ${display(proteinNow, 1)}/${display(proteinTarget)}g'
                  : '$mealLabel灵感 · 个性化餐食与 AI 顾问',
              trailing: hasTarget
                  ? pill(
                      '换一批',
                      color: P.blue,
                      onTap: busy
                          ? null
                          : () => recommend(
                              shuffle: true,
                              avoid: featured?.s('candidate_ref_id'),
                              showBlindBox: true,
                            ),
                    )
                  : null,
            ),
            // Zero-form horizontal meal & scenario pills (Candidate 1)
            SingleChildScrollView(
              scrollDirection: Axis.horizontal,
              child: Row(
                children: [
                  GestureDetector(
                    onTap: busy ? null : () => _pickMeal(context),
                    child: Container(
                      padding: const EdgeInsets.symmetric(
                        horizontal: 13,
                        vertical: 8,
                      ),
                      decoration: BoxDecoration(
                        color: P.surface,
                        borderRadius: BorderRadius.circular(20),
                        border: Border.all(color: P.line, width: 0.8),
                      ),
                      child: Row(
                        mainAxisSize: MainAxisSize.min,
                        children: [
                          Text(
                            mealLabel,
                            style: const TextStyle(
                              fontSize: 13,
                              fontWeight: FontWeight.w600,
                              color: P.ink,
                            ),
                          ),
                          const SizedBox(width: 2),
                          const Icon(
                            Icons.keyboard_arrow_down_rounded,
                            size: 16,
                            color: P.secondary,
                          ),
                        ],
                      ),
                    ),
                  ),
                  const SizedBox(width: 8),
                  for (final entry in scenarioNames.entries) ...[
                    GestureDetector(
                      onTap: busy
                          ? null
                          : () {
                              if (scenario == entry.key &&
                                  recommendations != null) {
                                return;
                              }
                              setState(() {
                                scenarioTouched = true;
                                scenario = entry.key;
                                recommendations = null;
                                _featuredIndex = 0;
                              });
                              if (hasTarget) recommend();
                            },
                      child: AnimatedContainer(
                        duration: const Duration(milliseconds: 160),
                        margin: const EdgeInsets.only(right: 8),
                        padding: const EdgeInsets.symmetric(
                          horizontal: 14,
                          vertical: 8,
                        ),
                        decoration: BoxDecoration(
                          color: scenario == entry.key ? P.ink : P.surface,
                          borderRadius: BorderRadius.circular(20),
                        ),
                        child: Text(
                          entry.value,
                          style: TextStyle(
                            fontSize: 13,
                            fontWeight: FontWeight.w600,
                            color: scenario == entry.key
                                ? Colors.white
                                : P.secondary,
                          ),
                        ),
                      ),
                    ),
                  ],
                ],
              ),
            ),
            const SizedBox(height: 14),
            if (busy && featured == null)
              Panel(
                padding: const EdgeInsets.symmetric(vertical: 34, horizontal: 16),
                child: Column(
                  children: [
                    const CircularProgressIndicator(color: P.blue, strokeWidth: 2.5),
                    const SizedBox(height: 12),
                    note('正在结合今日剩余预算与忌口挑选$mealLabel方案…'),
                  ],
                ),
              ),
            if (error != null)
              Panel(
                child: Column(
                  crossAxisAlignment: CrossAxisAlignment.start,
                  children: [
                    Text(
                      error!,
                      style: const TextStyle(color: P.red, fontSize: 13.5),
                    ),
                    const SizedBox(height: 10),
                    Wrap(
                      spacing: 8,
                      children: [
                        if (error!.contains('个人页') || error!.contains('适用范围'))
                          OutlinedButton(
                            onPressed: () => app.navigate(4),
                            child: const Text('前往「浏览」完善目标设置'),
                          ),
                        OutlinedButton(
                          onPressed: busy ? null : () => recommend(),
                          child: const Text('重试'),
                        ),
                      ],
                    ),
                  ],
                ),
              ),
            if (!hasTarget && error == null)
              Panel(
                child: Column(
                  crossAxisAlignment: CrossAxisAlignment.start,
                  children: [
                    const Row(
                      children: [
                        Icon(Icons.eco_rounded, size: 16, color: P.green),
                        SizedBox(width: 6),
                        Text(
                          '先设定你的营养目标',
                          style: TextStyle(
                            fontSize: 15,
                            fontWeight: FontWeight.w700,
                          ),
                        ),
                      ],
                    ),
                    const SizedBox(height: 6),
                    note('完成身体资料与阶段目标后，打开「吃什么」即可自动为你匹配当前餐次的安全方案。'),
                    const SizedBox(height: 10),
                    FilledButton(
                      onPressed: () => app.navigate(4),
                      child: const Text('前往「浏览」完善目标'),
                    ),
                  ],
                ),
              ),
            if (featured != null) ...[
              RecommendationCard(
                key: ValueKey('${featured['id']}|$activeIdx'),
                item: featured,
                day: pageDay,
                mealLabel: mealLabel,
                sourceNote:
                    recommendations!.obj('session')['constraint_version'] ==
                            'agent-v1'
                        ? 'AI 解释 · 规则安全排序'
                        : '安全首选',
                reload: () => recommend(),
                onNext: busy
                    ? null
                    : () {
                        if (items.length > 1) {
                          setState(
                            () => _featuredIndex =
                                (activeIdx + 1) % items.length,
                          );
                        } else {
                          recommend(
                            shuffle: true,
                            avoid: featured.s('candidate_ref_id'),
                          );
                        }
                      },
              ),
              if (items.length > 1) ...[
                section('更多备选'),
                SizedBox(
                  height: 112,
                  child: ListView.separated(
                    scrollDirection: Axis.horizontal,
                    itemCount: items.length,
                    separatorBuilder: (_, _) => const SizedBox(width: 10),
                    itemBuilder: (_, idx) {
                      final alt = items[idx];
                      final selected = idx == activeIdx;
                      final n = alt.obj('nutrition');
                      final mins = alt.n('prep_minutes') + alt.n('cook_minutes');
                      return GestureDetector(
                        onTap: () => setState(() => _featuredIndex = idx),
                        child: Container(
                          width: 204,
                          padding: const EdgeInsets.all(14),
                          decoration: BoxDecoration(
                            color: P.surface,
                            borderRadius: BorderRadius.circular(16),
                            border: selected
                                ? Border.all(color: P.blue, width: 1.5)
                                : null,
                          ),
                          child: Column(
                            crossAxisAlignment: CrossAxisAlignment.start,
                            mainAxisAlignment: MainAxisAlignment.spaceBetween,
                            children: [
                              Row(
                                children: [
                                  Expanded(
                                    child: Text(
                                      '匹配 ${display(alt['score'])} 分 · ${display(mins)} 分钟',
                                      maxLines: 1,
                                      overflow: TextOverflow.ellipsis,
                                      style: TextStyle(
                                        fontSize: 11.5,
                                        fontWeight: FontWeight.w600,
                                        color: selected ? P.blue : P.green,
                                      ),
                                    ),
                                  ),
                                ],
                              ),
                              Text(
                                alt.s('title'),
                                maxLines: 2,
                                overflow: TextOverflow.ellipsis,
                                style: const TextStyle(
                                  fontSize: 14,
                                  fontWeight: FontWeight.w700,
                                  height: 1.25,
                                ),
                              ),
                              Text(
                                '${display(n.n('kcal'))} 千卡 · 蛋白 ${display(n.n('protein_g'), 0)}g',
                                style: const TextStyle(
                                  fontSize: 12,
                                  color: P.secondary,
                                  fontFeatures: [FontFeature.tabularFigures()],
                                ),
                              ),
                            ],
                          ),
                        ),
                      );
                    },
                  ),
                ),
                const SizedBox(height: 14),
              ],
            ] else if (recommendations != null && !busy)
              Panel(
                child: Column(
                  crossAxisAlignment: CrossAxisAlignment.start,
                  children: [
                    note('当前限制条件下没有匹配的安全候选，可切换其他场景或直接询问 AI 饮食顾问。'),
                    const SizedBox(height: 8),
                    OutlinedButton(
                      onPressed: () => recommend(shuffle: true),
                      child: const Text('换一组试试'),
                    ),
                  ],
                ),
              ),
            // Candidate 1 Inline Natural Language AI Craving Bar
            Panel(
              child: Column(
                crossAxisAlignment: CrossAxisAlignment.start,
                children: [
                  const Row(
                    children: [
                      Icon(Icons.auto_awesome_rounded, size: 16, color: P.blue),
                      SizedBox(width: 6),
                      Expanded(
                        child: Text(
                          '想吃点别的？直接告诉 AI 饮食顾问',
                          style: TextStyle(
                            fontSize: 13.5,
                            fontWeight: FontWeight.w600,
                            color: P.blue,
                          ),
                        ),
                      ),
                    ],
                  ),
                  const SizedBox(height: 10),
                  Row(
                    children: [
                      Expanded(
                        child: TextField(
                          controller: _cravingCtrl,
                          textInputAction: TextInputAction.send,
                          onSubmitted: (_) => _openCravingChat(context),
                          decoration: const InputDecoration(
                            hintText: '例如：下班累了想喝热汤，20 分钟搞定',
                            hintStyle: TextStyle(fontSize: 13, color: P.muted),
                            isDense: true,
                            contentPadding: EdgeInsets.symmetric(
                              horizontal: 13,
                              vertical: 11,
                            ),
                          ),
                        ),
                      ),
                      const SizedBox(width: 8),
                      Material(
                        color: P.blue,
                        shape: const CircleBorder(),
                        child: InkWell(
                          customBorder: const CircleBorder(),
                          onTap: () => _openCravingChat(context),
                          child: const SizedBox(
                            width: 40,
                            height: 40,
                            child: Icon(
                              Icons.arrow_upward_rounded,
                              color: Colors.white,
                              size: 20,
                            ),
                          ),
                        ),
                      ),
                    ],
                  ),
                  const SizedBox(height: 10),
                  SingleChildScrollView(
                    scrollDirection: Axis.horizontal,
                    child: Row(
                      children: [
                        for (final q in _quickCravings)
                          Padding(
                            padding: const EdgeInsets.only(right: 6),
                            child: ActionChip(
                              label: Text(
                                q,
                                style: const TextStyle(
                                  fontSize: 12,
                                  color: P.ink,
                                ),
                              ),
                              backgroundColor: P.background,
                              side: BorderSide.none,
                              visualDensity: VisualDensity.compact,
                              onPressed: () => _openCravingChat(context, q),
                            ),
                          ),
                      ],
                    ),
                  ),
                ],
              ),
            ),
            const SizedBox(height: 16),
          ],
        );
      },
    );
  }
}

class RecommendationCard extends StatefulWidget {
  final Json item;
  final String day;
  final String mealLabel;
  final String sourceNote;
  final Future<void> Function() reload;
  final VoidCallback? onNext;
  const RecommendationCard({
    super.key,
    required this.item,
    required this.day,
    this.mealLabel = '今日',
    this.sourceNote = '安全首选',
    required this.reload,
    this.onNext,
  });
  @override
  State<RecommendationCard> createState() => _RecommendationCardState();
}

class _RecommendationCardState extends State<RecommendationCard> {
  double servings = 1;
  bool busy = false;
  @override
  Widget build(BuildContext context) {
    final app = AppScope.of(context),
        item = widget.item,
        n = item.obj('nutrition');
    final kcal = n.n('kcal') * servings;
    final p = n.n('protein_g') * servings;
    final c = n.n('carb_g') * servings;
    final f = n.n('fat_g') * servings;
    final macroKcal = (p * 4 + c * 4 + f * 9);
    final pFlex = macroKcal > 0 ? ((p * 4 / macroKcal) * 100).round().clamp(1, 98) : 34;
    final cFlex = macroKcal > 0 ? ((c * 4 / macroKcal) * 100).round().clamp(1, 98) : 33;
    final fFlex = macroKcal > 0 ? ((f * 9 / macroKcal) * 100).round().clamp(1, 98) : 33;
    final mins = item.n('prep_minutes') + item.n('cook_minutes');

    return Panel(
      child: Column(
        crossAxisAlignment: CrossAxisAlignment.start,
        children: [
          Row(
            children: [
              const Icon(Icons.eco_rounded, size: 15, color: P.green),
              const SizedBox(width: 5),
              Expanded(
                child: Text(
                  '${widget.sourceNote} · 匹配 ${display(item['score'])} 分',
                  style: const TextStyle(
                    color: P.green,
                    fontSize: 12.5,
                    fontWeight: FontWeight.w600,
                  ),
                ),
              ),
              const Icon(Icons.schedule_rounded, size: 14, color: P.muted),
              const SizedBox(width: 3),
              Text(
                '${display(mins)} 分钟${item['estimated_cost_cny'] == null ? '' : ' · ¥${display(item.n('estimated_cost_cny') * servings, 0)}'}',
                style: const TextStyle(fontSize: 12, color: P.secondary),
              ),
            ],
          ),
          const SizedBox(height: 10),
          Text(
            item.s('title'),
            style: const TextStyle(
              fontSize: 20,
              fontWeight: FontWeight.w700,
              color: P.ink,
              height: 1.25,
              letterSpacing: -0.3,
            ),
          ),
          if ((item['reasons'] as List? ?? []).isNotEmpty) ...[
            const SizedBox(height: 4),
            note((item['reasons'] as List).first.toString()),
          ],
          const SizedBox(height: 10),
          Row(
            crossAxisAlignment: CrossAxisAlignment.baseline,
            textBaseline: TextBaseline.alphabetic,
            children: [
              Text(
                display(kcal),
                style: const TextStyle(
                  fontSize: 32,
                  fontWeight: FontWeight.w700,
                  color: P.ink,
                  letterSpacing: -0.6,
                  fontFeatures: [FontFeature.tabularFigures()],
                ),
              ),
              const SizedBox(width: 4),
              const Text(
                '千卡',
                style: TextStyle(fontSize: 13.5, color: P.secondary),
              ),
              const Spacer(),
              // Compact segmented servings switcher (no clunky dropdown!)
              Container(
                padding: const EdgeInsets.all(2),
                decoration: BoxDecoration(
                  color: P.background,
                  borderRadius: BorderRadius.circular(9),
                ),
                child: Row(
                  mainAxisSize: MainAxisSize.min,
                  children: [
                    for (final s in [0.5, 1.0, 1.5, 2.0])
                      GestureDetector(
                        onTap: busy ? null : () => setState(() => servings = s),
                        child: Container(
                          padding: const EdgeInsets.symmetric(
                            horizontal: 7,
                            vertical: 4,
                          ),
                          decoration: BoxDecoration(
                            color: servings == s ? P.surface : Colors.transparent,
                            borderRadius: BorderRadius.circular(7),
                          ),
                          child: Text(
                            s == s.roundToDouble() ? '${s.round()}份' : '$s份',
                            style: TextStyle(
                              fontSize: 11,
                              fontWeight: servings == s
                                  ? FontWeight.w700
                                  : FontWeight.w500,
                              color: servings == s ? P.ink : P.secondary,
                            ),
                          ),
                        ),
                      ),
                  ],
                ),
              ),
            ],
          ),
          const SizedBox(height: 10),
          // 3-color macro proportion bar
          ClipRRect(
            borderRadius: BorderRadius.circular(99),
            child: SizedBox(
              height: 6,
              child: Row(
                children: [
                  Expanded(flex: pFlex, child: Container(color: P.cyan)),
                  const SizedBox(width: 2),
                  Expanded(flex: cFlex, child: Container(color: P.carb)),
                  const SizedBox(width: 2),
                  Expanded(flex: fFlex, child: Container(color: P.yellow)),
                ],
              ),
            ),
          ),
          const SizedBox(height: 6),
          Row(
            mainAxisAlignment: MainAxisAlignment.spaceBetween,
            children: [
              Text(
                '蛋白 ${display(p, 1)}g',
                style: const TextStyle(
                  fontSize: 12,
                  color: P.secondary,
                  fontFeatures: [FontFeature.tabularFigures()],
                ),
              ),
              Text(
                '碳水 ${display(c, 1)}g',
                style: const TextStyle(
                  fontSize: 12,
                  color: P.secondary,
                  fontFeatures: [FontFeature.tabularFigures()],
                ),
              ),
              Text(
                '脂肪 ${display(f, 1)}g',
                style: const TextStyle(
                  fontSize: 12,
                  color: P.secondary,
                  fontFeatures: [FontFeature.tabularFigures()],
                ),
              ),
            ],
          ),
          for (final text in ((item['reasons'] as List?) ?? []).skip(1))
            note(text.toString()),
          for (final text in (item['modifications'] as List?) ?? [])
            note('建议：$text'),
          RecommendationEvidence(item: item),
          const Padding(
            padding: EdgeInsets.symmetric(vertical: 8),
            child: Divider(height: 0.5, color: P.line),
          ),
          Row(
            children: [
              Expanded(
                child: FilledButton(
                  onPressed: busy
                      ? null
                      : () async {
                          if (widget.day != today()) {
                            message(context, '日期已变化，请重新生成今天的推荐');
                            return;
                          }
                          setState(() => busy = true);
                          await runTask(context, () async {
                            await app.api.post(
                              '/recommendations/${item['id']}/accept',
                              {'servings': servings},
                            );
                            app.navigate(0);
                            if (context.mounted) {
                              message(context, '已加入计划，实际食用后请确认吃过');
                            }
                          });
                          if (mounted) setState(() => busy = false);
                        },
                  child: Text(busy ? '正在加入…' : '加入${widget.mealLabel}计划'),
                ),
              ),
              if (widget.onNext != null) ...[
                const SizedBox(width: 8),
                OutlinedButton(
                  onPressed: busy ? null : widget.onNext,
                  child: const Text('换一道'),
                ),
              ],
            ],
          ),
          const SizedBox(height: 4),
          Row(
            mainAxisAlignment: MainAxisAlignment.spaceBetween,
            children: [
              TextButton.icon(
                onPressed: () => runTask(
                  context,
                  () => recipeSheet(
                    context,
                    item.s('candidate_ref_id'),
                    servings,
                  ),
                ),
                icon: const Icon(Icons.menu_book_outlined, size: 16),
                label: const Text('菜谱与食材'),
              ),
              TextButton.icon(
                onPressed: () => feedbackSheet(context, item, widget.reload),
                icon: const Icon(Icons.tune_rounded, size: 16),
                label: Text(
                  item['feedback_type'] == null
                      ? '调整偏好'
                      : '已反馈 ${item['feedback_type']}',
                  style: const TextStyle(color: P.secondary),
                ),
              ),
            ],
          ),
        ],
      ),
    );
  }
}

Future<void> feedbackSheet(
  BuildContext context,
  Json item,
  Future<void> Function() reload,
) async {
  final app = AppScope.of(context);
  await editSheet(
    context,
    '调整后续推荐',
    [
      const Field(
        'feedback_type',
        '反馈',
        choices: {
          'DISLIKE': '不喜欢',
          'REPEATED': '最近吃太多',
          'UNSUITABLE': '不合适',
          'CLEAR': '撤销反馈',
        },
      ),
    ],
    (body) async {
      await app.api.post('/recommendations/${item['id']}/feedback', body);
      await reload();
    },
    introduction: note('反馈影响排序，不会自动修改永久忌口或过敏库。'),
  );
}

Future<void> recipeSheet(
  BuildContext context,
  String id,
  double servings,
) async {
  final recipe = await AppScope.of(context).api.get('/recipes/$id');
  if (!context.mounted) return;
  await showModalBottomSheet(
    context: context,
    isScrollControlled: true,
    useSafeArea: true,
    builder: (c) => Padding(
      padding: const EdgeInsets.all(22),
      child: SizedBox(
        height: MediaQuery.sizeOf(c).height * .8,
        child: ListView(
          children: [
            title(recipe.s('name'), subtitle: '$servings 份 · 按标准份缩放食材'),
            if (recipe['matches_current_restrictions'] != true)
              note('与最新饮食限制冲突，请重新推荐', color: P.red),
            for (final i in recipe.rows('ingredients'))
              ListTile(
                contentPadding: EdgeInsets.zero,
                title: Text(i.s('name')),
                trailing: Text('${display(i.n('grams') * servings, 1)}g'),
              ),
            section('烹饪步骤'),
            for (var i = 0; i < (recipe['instructions'] as List).length; i++)
              Padding(
                padding: const EdgeInsets.only(bottom: 12),
                child: Text('${i + 1}. ${recipe['instructions'][i]}'),
              ),
            section('可选食材替代'),
            for (final s in recipe.rows('substitutions'))
              Panel(
                color: P.background,
                child: Column(
                  crossAxisAlignment: CrossAxisAlignment.start,
                  children: [
                    Text(
                      '${s['original_name']} → ${s['replacement_name']} ${display(s.n('grams_per_serving') * servings, 1)}g',
                    ),
                    note(
                      '替换后整餐约 ${display(s.obj('nutrition_per_serving_if_used').n('kcal') * servings)} kcal · 蛋白 ${display(s.obj('nutrition_per_serving_if_used').n('protein_g') * servings, 1)}g',
                    ),
                  ],
                ),
              ),
            note('食材替代仅供备餐参考，不会自动改写预记餐食。实际替换后请到饮食页编辑明细。'),
            note(
              '估算价格 ${recipe['estimated_cost_cny'] == null ? '未知' : '¥${display(recipe.n('estimated_cost_cny') * servings, 1)}'} · 过敏原 ${(recipe['allergens'] as List).join('、')}',
            ),
          ],
        ),
      ),
    ),
  );
}

class BlindBoxDialog extends StatelessWidget {
  final Json box;
  final String selected;
  const BlindBoxDialog(this.box, this.selected, {super.key});
  @override
  Widget build(BuildContext context) {
    final pool = box.rows('candidate_pool');
    return AlertDialog(
      title: const Text('今天的饮食盲盒'),
      content: Column(
        mainAxisSize: MainAxisSize.min,
        children: [
          TweenAnimationBuilder<double>(
            tween: Tween(begin: 0, end: pi * 8),
            duration: const Duration(milliseconds: 1800),
            curve: Curves.easeOutCubic,
            builder: (_, angle, child) =>
                Transform.rotate(angle: angle, child: child),
            child: SizedBox(
              width: 220,
              height: 220,
              child: CustomPaint(painter: WheelPainter(pool)),
            ),
          ),
          const SizedBox(height: 15),
          Text(
            '抽中：$selected',
            style: const TextStyle(fontWeight: FontWeight.w700),
          ),
          note('来自 ${box['candidate_count']} 道已通过限制校验的候选'),
        ],
      ),
      actions: [
        TextButton(
          onPressed: () => Navigator.pop(context),
          child: const Text('查看方案'),
        ),
      ],
    );
  }
}

class WheelPainter extends CustomPainter {
  final List<Json> items;
  WheelPainter(this.items);
  @override
  void paint(Canvas canvas, Size size) {
    if (items.isEmpty) return;
    final center = size.center(Offset.zero), radius = size.width / 2;
    for (var i = 0; i < items.length; i++) {
      final start = 2 * pi * i / items.length, sweep = 2 * pi / items.length;
      canvas.drawArc(
        Rect.fromCircle(center: center, radius: radius),
        start,
        sweep,
        true,
        Paint()..color = [P.green, P.cyan, P.blue, P.yellow][i % 4],
      );
      canvas.save();
      canvas.translate(center.dx, center.dy);
      final mid = start + sweep / 2;
      canvas.rotate(mid);
      // 下半圈的扇区文字会倒置，额外旋转 180° 并从外缘向内绘制。
      final upsideDown = mid > pi / 2 && mid < 3 * pi / 2;
      if (upsideDown) canvas.rotate(pi);
      final text = TextPainter(
        text: TextSpan(
          text: (items[i]['title'] ?? items[i]['name'] ?? items[i]['recipe_id'])
              .toString(),
          style: const TextStyle(color: Colors.white, fontSize: 10),
        ),
        maxLines: 1,
        ellipsis: '…',
        textDirection: TextDirection.ltr,
      )..layout(maxWidth: radius - 16);
      text.paint(
        canvas,
        upsideDown
            ? Offset(-(radius - 16), -text.height / 2)
            : Offset(14, -text.height / 2),
      );
      canvas.restore();
    }
    canvas.drawCircle(center, 20, Paint()..color = Colors.white);
  }

  @override
  bool shouldRepaint(covariant WheelPainter old) => old.items != items;
}
