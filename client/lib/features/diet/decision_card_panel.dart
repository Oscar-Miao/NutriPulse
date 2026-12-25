import 'package:flutter/material.dart';
import '../../core/app_scope.dart';
import '../../core/data.dart';
import '../../ui/design.dart';

/// Apple Health Highlights style decision card (R1-R5) with progressive-disclosure Agent trace.
class DecisionCardPanel extends StatefulWidget {
  final String date;
  const DecisionCardPanel({super.key, required this.date});
  @override
  State<DecisionCardPanel> createState() => _DecisionCardPanelState();
}

class _DecisionCardPanelState extends State<DecisionCardPanel> {
  int _seenRevision = -1;
  Future<Json?>? _future;
  int _choice = 0;
  bool _busy = false;
  bool _showTrace = false;

  Future<Json?> _load(AppController app) async {
    final data = await app.api.get('/decision-cards/today?trigger=page_open');
    return data.isEmpty ? null : data;
  }

  String? _recipeId(Json card) {
    final alternatives = card.rows('alternatives');
    if (_choice > 0 && _choice <= alternatives.length) {
      return alternatives[_choice - 1].s('recipe_id');
    }
    final id = card.obj('params').s('recipe_id');
    return id.isEmpty ? null : id;
  }

  String? _choiceLabel(Json card) {
    final alternatives = card.rows('alternatives');
    if (_choice > 0 && _choice <= alternatives.length) {
      return alternatives[_choice - 1].s('name');
    }
    return null;
  }

  String _ruleBadge(String ruleId) => switch (ruleId) {
    'R4' => '反断签 · 弹性止损',
    'R5' => '防破窗 · 微激活',
    'R1' => '预算守卫',
    'R2' => '蛋白补强',
    'R3' => '口味轮换',
    _ => '智能调度',
  };

  Future<void> _accept(
    BuildContext context,
    AppController app,
    Json card,
    String? recipeId,
  ) async {
    setState(() => _busy = true);
    try {
      await app.api.post(
        '/decision-cards/${card.s('id')}/accept',
        recipeId == null ? {} : {'recipe_id': recipeId},
      );
      if (!context.mounted) return;
      message(context, '已采纳，计划已更新并完成回读验证');
      app.refresh();
    } on Exception catch (error) {
      if (!context.mounted) return;
      message(context, error);
      app.refresh();
    } finally {
      if (mounted) setState(() => _busy = false);
    }
  }

  Future<void> _dismiss(
    BuildContext context,
    AppController app,
    Json card,
  ) async {
    setState(() => _busy = true);
    try {
      await app.api.post('/decision-cards/${card.s('id')}/dismiss', {});
      if (!context.mounted) return;
      app.refresh();
    } on Exception catch (error) {
      if (!context.mounted) return;
      message(context, error);
    } finally {
      if (mounted) setState(() => _busy = false);
    }
  }

  @override
  Widget build(BuildContext context) {
    if (widget.date != today()) return const SizedBox.shrink();
    final app = AppScope.of(context);
    if (app.revision != _seenRevision) {
      _seenRevision = app.revision;
      _choice = 0;
      _future = _load(app);
    }
    return FutureBuilder<Json?>(
      future: _future,
      builder: (context, state) {
        if (state.hasError) return const SizedBox.shrink();
        final card = state.data;
        if (card == null || card.s('id').isEmpty) return const SizedBox.shrink();
        final ruleId = card.s('rule_id');
        final isElastic = ruleId == 'R4' || ruleId == 'R5';
        final accent = isElastic ? P.indigo : P.blue;
        final evidence = card.rows('evidence');
        final alternatives = card.rows('alternatives');
        final recipeId = _recipeId(card);
        final choiceLabel = _choiceLabel(card);
        final trace = card['trace'] is Map ? object(card['trace']) : null;
        final traceSteps = trace == null ? const <Json>[] : trace.rows('steps');

        return Column(
          crossAxisAlignment: CrossAxisAlignment.start,
          children: [
            section('亮点'),
            Panel(
              child: Column(
                crossAxisAlignment: CrossAxisAlignment.start,
                children: [
                  Row(
                    children: [
                      Icon(
                        isElastic
                            ? Icons.shield_outlined
                            : Icons.auto_awesome_rounded,
                        size: 16,
                        color: accent,
                      ),
                      const SizedBox(width: 6),
                      Expanded(
                        child: Text(
                          '智能调度建议',
                          style: TextStyle(
                            color: accent,
                            fontWeight: FontWeight.w600,
                            fontSize: 13.5,
                          ),
                        ),
                      ),
                      Text(
                        _ruleBadge(ruleId),
                        style: const TextStyle(
                          fontSize: 12,
                          color: P.secondary,
                          fontWeight: FontWeight.w500,
                        ),
                      ),
                    ],
                  ),
                  const SizedBox(height: 10),
                  Text(
                    card.s('title'),
                    style: const TextStyle(
                      fontSize: 16,
                      fontWeight: FontWeight.w600,
                      color: P.ink,
                      height: 1.38,
                    ),
                  ),
                  const SizedBox(height: 4),
                  note(card.s('reason')),
                  if (isElastic) ...[
                    const Padding(
                      padding: EdgeInsets.symmetric(vertical: 10),
                      child: Divider(height: 0.5, color: P.line),
                    ),
                    HighlightCompareBar(
                      primaryLabel: '今天状态',
                      primaryValue: ruleId == 'R4' ? '偏低 · 需恢复' : '连续静坐',
                      primaryFraction: ruleId == 'R4' ? 0.42 : 0.30,
                      primaryColor: accent,
                      baselineLabel: '近 7 天基线',
                      baselineValue: '正常负荷',
                      baselineFraction: 0.78,
                    ),
                  ],
                  if (evidence.isNotEmpty) ...[
                    const SizedBox(height: 8),
                    for (final item in evidence)
                      note('${item.s('label')}：${item.s('value')}'),
                  ],
                  if (choiceLabel != null)
                    note('已切换为：$choiceLabel', color: P.blue),
                  if (traceSteps.isNotEmpty) ...[
                    const Padding(
                      padding: EdgeInsets.only(top: 10, bottom: 6),
                      child: Divider(height: 0.5, color: P.line),
                    ),
                    InkWell(
                      onTap: () => setState(() => _showTrace = !_showTrace),
                      child: Padding(
                        padding: const EdgeInsets.symmetric(vertical: 4),
                        child: Row(
                          children: [
                            Expanded(
                              child: Text(
                                'Agent 思考与安全校验轨迹（${traceSteps.length} 步 · ${trace!.i('latency_ms')} ms）',
                                style: const TextStyle(
                                  fontSize: 12.5,
                                  color: P.secondary,
                                  fontWeight: FontWeight.w500,
                                ),
                              ),
                            ),
                            Icon(
                              _showTrace
                                  ? Icons.keyboard_arrow_up_rounded
                                  : Icons.chevron_right_rounded,
                              size: 18,
                              color: P.chevron,
                            ),
                          ],
                        ),
                      ),
                    ),
                    if (_showTrace)
                      Container(
                        margin: const EdgeInsets.only(top: 6),
                        padding: const EdgeInsets.all(12),
                        decoration: BoxDecoration(
                          color: P.background,
                          borderRadius: BorderRadius.circular(12),
                        ),
                        child: Column(
                          crossAxisAlignment: CrossAxisAlignment.start,
                          children: [
                            for (final step in traceSteps)
                              Padding(
                                padding: const EdgeInsets.only(bottom: 6),
                                child: Row(
                                  crossAxisAlignment: CrossAxisAlignment.start,
                                  children: [
                                    Icon(
                                      step['passed'] == false
                                          ? Icons.warning_amber_rounded
                                          : Icons.check_circle_outline_rounded,
                                      size: 14,
                                      color: step['passed'] == false
                                          ? P.red
                                          : P.green,
                                    ),
                                    const SizedBox(width: 6),
                                    Expanded(
                                      child: Text(
                                        '[${step.s('agent')}] ${step.s('summary')}',
                                        style: const TextStyle(
                                          fontSize: 12,
                                          color: P.ink,
                                          height: 1.35,
                                        ),
                                      ),
                                    ),
                                  ],
                                ),
                              ),
                          ],
                        ),
                      ),
                  ],
                  const Padding(
                    padding: EdgeInsets.only(top: 10, bottom: 8),
                    child: Divider(height: 0.5, color: P.line),
                  ),
                  Row(
                    children: [
                      Expanded(
                        child: FilledButton(
                          onPressed: _busy
                              ? null
                              : () => _accept(context, app, card, recipeId),
                          style: FilledButton.styleFrom(
                            backgroundColor: accent,
                            minimumSize: const Size(0, 40),
                          ),
                          child: Text(_busy ? '处理中…' : '采纳建议'),
                        ),
                      ),
                      if (alternatives.isNotEmpty) ...[
                        const SizedBox(width: 8),
                        OutlinedButton(
                          onPressed: _busy
                              ? null
                              : () => setState(() {
                                  _choice =
                                      (_choice + 1) % (alternatives.length + 1);
                                }),
                          style: OutlinedButton.styleFrom(
                            minimumSize: const Size(0, 40),
                          ),
                          child: const Text('换一个'),
                        ),
                      ],
                      const SizedBox(width: 4),
                      TextButton(
                        onPressed: _busy
                            ? null
                            : () => _dismiss(context, app, card),
                        child: const Text(
                          '暂不需要',
                          style: TextStyle(color: P.secondary),
                        ),
                      ),
                    ],
                  ),
                ],
              ),
            ),
          ],
        );
      },
    );
  }
}
