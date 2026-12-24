import 'package:flutter/material.dart';
import '../../core/app_scope.dart';
import '../../core/data.dart';
import '../../ui/design.dart';

/// 今日弹性调度决策卡（R1-R5）：服务端多智能体感知与安全校验后主动出卡，一键采纳即完成闭环。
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
    _ => '规则来源',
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
        final evidence = card.rows('evidence');
        final alternatives = card.rows('alternatives');
        final recipeId = _recipeId(card);
        final choiceLabel = _choiceLabel(card);
        final trace = card['trace'] is Map ? object(card['trace']) : null;
        final traceSteps = trace == null ? const <Json>[] : trace.rows('steps');

        return Panel(
          color: isElastic ? const Color(0xFFFFF8E7) : P.softGreen,
          child: Column(
            crossAxisAlignment: CrossAxisAlignment.start,
            children: [
              Row(
                children: [
                  Icon(
                    isElastic ? Icons.shield_outlined : Icons.auto_awesome,
                    size: 17,
                    color: isElastic ? const Color(0xFFB76E00) : P.deepGreen,
                  ),
                  const SizedBox(width: 6),
                  Expanded(
                    child: Text(
                      '今日决策 · $ruleId',
                      style: TextStyle(
                        color: isElastic ? const Color(0xFFB76E00) : P.deepGreen,
                        fontWeight: FontWeight.w700,
                        fontSize: 13,
                      ),
                    ),
                  ),
                  pill(_ruleBadge(ruleId)),
                ],
              ),
              const SizedBox(height: 10),
              Text(
                card.s('title'),
                style: const TextStyle(
                  fontSize: 15,
                  fontWeight: FontWeight.w700,
                  color: P.ink,
                  height: 1.4,
                ),
              ),
              const SizedBox(height: 4),
              note(card.s('reason')),
              for (final item in evidence)
                note('· ${item.s('label')}：${item.s('value')}'),
              if (choiceLabel != null)
                note('将改用候选：$choiceLabel', color: P.deepGreen),
              if (traceSteps.isNotEmpty) ...[
                const SizedBox(height: 6),
                InkWell(
                  onTap: () => setState(() => _showTrace = !_showTrace),
                  child: Row(
                    children: [
                      Icon(
                        _showTrace ? Icons.expand_less : Icons.expand_more,
                        size: 16,
                        color: P.muted,
                      ),
                      const SizedBox(width: 4),
                      Text(
                        'Agent 思考与安全校验轨迹（${traceSteps.length} 步 · ${trace!.i('latency_ms')} ms）',
                        style: const TextStyle(
                          fontSize: 12,
                          color: P.muted,
                          fontWeight: FontWeight.w600,
                        ),
                      ),
                    ],
                  ),
                ),
                if (_showTrace)
                  Container(
                    margin: const EdgeInsets.only(top: 6),
                    padding: const EdgeInsets.all(10),
                    decoration: BoxDecoration(
                      color: Colors.white.withValues(alpha: 0.85),
                      borderRadius: BorderRadius.circular(10),
                    ),
                    child: Column(
                      crossAxisAlignment: CrossAxisAlignment.start,
                      children: [
                        for (final step in traceSteps)
                          Padding(
                            padding: const EdgeInsets.only(bottom: 4),
                            child: Text(
                              '${step['passed'] == false ? '⚠️' : '✅'} [${step.s('agent')}] ${step.s('summary')}',
                              style: const TextStyle(fontSize: 11.5, color: P.ink),
                            ),
                          ),
                      ],
                    ),
                  ),
              ],
              const SizedBox(height: 8),
              Row(
                children: [
                  Expanded(
                    child: FilledButton(
                      onPressed: _busy
                          ? null
                          : () => _accept(context, app, card, recipeId),
                      style: FilledButton.styleFrom(
                        backgroundColor: isElastic ? const Color(0xFFD98200) : P.green,
                      ),
                      child: Text(_busy ? '处理中…' : '采纳'),
                    ),
                  ),
                  if (alternatives.isNotEmpty) ...[
                    const SizedBox(width: 8),
                    OutlinedButton(
                      onPressed: _busy
                          ? null
                          : () => setState(() {
                              _choice = (_choice + 1) % (alternatives.length + 1);
                            }),
                      child: const Text('换一个'),
                    ),
                  ],
                  const SizedBox(width: 4),
                  TextButton(
                    onPressed: _busy ? null : () => _dismiss(context, app, card),
                    child: const Text('不用了'),
                  ),
                ],
              ),
            ],
          ),
        );
      },
    );
  }
}
