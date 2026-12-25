import 'package:flutter/material.dart';
import '../../core/app_scope.dart';
import '../../core/data.dart';
import '../../ui/design.dart';

/// Layer-3 长期记忆与多智能体可观测指标页（支持透明查看与单条删除，满足 16.3 / 16.6 / 16.7）。
class AgentMemoryPage extends StatefulWidget {
  const AgentMemoryPage({super.key});

  @override
  State<AgentMemoryPage> createState() => _AgentMemoryPageState();
}

class _AgentMemoryPageState extends State<AgentMemoryPage> {
  Future<(Json, List<Json>, List<Json>)>? _future;
  int _rev = -1;

  Future<(Json, List<Json>, List<Json>)> _load(AppController app) async {
    final metrics = await app.api.get('/agent/metrics');
    final memRes = await app.api.get('/memories?limit=30');
    final traceRes = await app.api.get('/agent/traces?limit=10');
    return (metrics, memRes.rows('items'), traceRes.rows('items'));
  }

  Future<void> _deleteMemory(BuildContext context, AppController app, String id) async {
    try {
      await app.api.delete('/memories/$id');
      if (!context.mounted) return;
      message(context, '已删除该条长期记忆');
      app.refresh();
    } on Exception catch (error) {
      if (context.mounted) message(context, error);
    }
  }

  @override
  Widget build(BuildContext context) {
    final app = AppScope.of(context);
    if (_rev != app.revision) {
      _rev = app.revision;
      _future = _load(app);
    }
    return Scaffold(
      appBar: AppBar(title: const Text('Agent 记忆与可观测指标')),
      body: FutureBuilder<(Json, List<Json>, List<Json>)>(
        future: _future,
        builder: (context, snap) {
          if (snap.connectionState == ConnectionState.waiting) {
            return const Center(child: CircularProgressIndicator());
          }
          if (snap.hasError) {
            return PageBody(
              children: [
                Panel(child: Text('读取失败：${snap.error}')),
                action('重试', app.refresh),
              ],
            );
          }
          final (metrics, memories, traces) = snap.data!;
          final cache = metrics.obj('cache');
          final traceStats = metrics.obj('traces');
          final cards = metrics.obj('decision_cards');

          return PageBody(
            refresh: () async => app.refresh(),
            children: [
              Panel(
                child: Column(
                  crossAxisAlignment: CrossAxisAlignment.start,
                  children: [
                    const Row(
                      children: [
                        Icon(
                          Icons.psychology_outlined,
                          size: 16,
                          color: P.indigo,
                        ),
                        SizedBox(width: 5),
                        Text(
                          '智能体性能与安全指标',
                          style: TextStyle(
                            color: P.indigo,
                            fontSize: 14,
                            fontWeight: FontWeight.w600,
                          ),
                        ),
                      ],
                    ),
                    const SizedBox(height: 14),
                    Row(
                      children: [
                        Expanded(
                          child: metric(
                            '缓存命中率 %',
                            cache.n('estimated_hit_rate') * 100,
                            color: P.green,
                          ),
                        ),
                        Expanded(
                          child: metric(
                            'P95 延迟 ms',
                            traceStats.i('latency_p95_ms'),
                            color: P.blue,
                          ),
                        ),
                        Expanded(
                          child: metric(
                            '采纳率 %',
                            cards.n('acceptance_rate') * 100,
                            color: P.indigo,
                          ),
                        ),
                      ],
                    ),
                    const Padding(
                      padding: EdgeInsets.symmetric(vertical: 10),
                      child: Divider(height: 0.5, color: P.line),
                    ),
                    note(
                      '累计轨迹 ${traceStats.i('total_traces')} 条 · 平均仲裁轮数 ${traceStats.n('avg_rounds')} · 规则降级 ${traceStats.i('degraded_count')} 次 · 长期记忆 ${metrics.i('memories_count')} 条',
                    ),
                  ],
                ),
              ),
              Panel(
                child: Column(
                  crossAxisAlignment: CrossAxisAlignment.start,
                  children: [
                    section('Layer-3 长期记忆（透明可控）'),
                    if (memories.isEmpty)
                      note('暂无沉淀记忆。打卡身体状态、采纳或忽略决策卡后会自动形成个体记忆。'),
                    for (final m in memories) ...[
                      ListTile(
                        contentPadding: EdgeInsets.zero,
                        title: Text(m.s('summary'), style: const TextStyle(fontSize: 13.5)),
                        subtitle: Text(
                          '类别：${m.s('category')} · 置信度 ${(m.n('confidence') * 100).toStringAsFixed(0)}% · 来源 ${m.s('source')}',
                          style: const TextStyle(fontSize: 11.5, color: P.muted),
                        ),
                        trailing: IconButton(
                          tooltip: '删除记忆',
                          icon: const Icon(Icons.delete_outline, size: 19, color: P.muted),
                          onPressed: () => _deleteMemory(context, app, m.s('id')),
                        ),
                      ),
                      const Divider(height: 1, color: P.line),
                    ],
                  ],
                ),
              ),
              Panel(
                child: Column(
                  crossAxisAlignment: CrossAxisAlignment.start,
                  children: [
                    section('近期多智能体执行轨迹'),
                    if (traces.isEmpty) note('暂无执行轨迹。'),
                    for (final t in traces)
                      Padding(
                        padding: const EdgeInsets.only(bottom: 10),
                        child: Column(
                          crossAxisAlignment: CrossAxisAlignment.start,
                          children: [
                            Text(
                              '${t.s('trace_type')} · ${t.i('rounds')} 轮 · ${t.i('latency_ms')} ms'
                              '${t['degraded_reason'] != null ? ' · 降级(${t.s('degraded_reason')})' : ''}',
                              style: const TextStyle(
                                fontWeight: FontWeight.w700,
                                fontSize: 12.5,
                              ),
                            ),
                            for (final s in t.rows('steps'))
                              note('· [${s.s('agent')}] ${s.s('summary')}'),
                          ],
                        ),
                      ),
                  ],
                ),
              ),
            ],
          );
        },
      ),
    );
  }
}
