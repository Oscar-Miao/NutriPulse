import 'package:flutter/material.dart';
import '../../core/app_scope.dart';
import '../../core/data.dart';
import '../../ui/design.dart';

/// 今日决策卡（§2.7）：服务端主动发现的调整建议，采纳后调用现有接口改计划。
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
      message(context, '已采纳，计划已更新');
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
        // 决策卡是增强项：读取失败时静默隐藏，不打扰记账主流程。
        if (state.hasError) return const SizedBox.shrink();
        final card = state.data;
        if (card == null || card.s('id').isEmpty) return const SizedBox.shrink();
        final evidence = card.rows('evidence');
        final alternatives = card.rows('alternatives');
        final recipeId = _recipeId(card);
        final choiceLabel = _choiceLabel(card);
        return Panel(
          color: P.softGreen,
          child: Column(
            crossAxisAlignment: CrossAxisAlignment.start,
            children: [
              Row(
                children: [
                  const Icon(
                    Icons.auto_awesome,
                    size: 17,
                    color: P.deepGreen,
                  ),
                  const SizedBox(width: 6),
                  Expanded(
                    child: Text(
                      '今日决策 · ${card.s('rule_id')}',
                      style: const TextStyle(
                        color: P.deepGreen,
                        fontWeight: FontWeight.w700,
                        fontSize: 13,
                      ),
                    ),
                  ),
                  pill('规则来源'),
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
              const SizedBox(height: 8),
              Row(
                children: [
                  Expanded(
                    child: FilledButton(
                      onPressed: _busy
                          ? null
                          : () => _accept(context, app, card, recipeId),
                      style: FilledButton.styleFrom(backgroundColor: P.green),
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
