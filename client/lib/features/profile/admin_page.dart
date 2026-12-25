import 'package:flutter/material.dart';
import '../../core/app_scope.dart';
import '../../core/data.dart';
import '../../ui/design.dart';

/// In-app Administrator Console: approve/reject registrations, manage per-user daily AI quotas,
/// and monitor global LLM calls & cache savings.
class AdminPage extends StatefulWidget {
  const AdminPage({super.key});

  @override
  State<AdminPage> createState() => _AdminPageState();
}

class _AdminPageState extends State<AdminPage> {
  Future<(Json, List<Json>)>? _future;
  int _localRev = 0;

  void _reload() => setState(() => _localRev++);

  Future<(Json, List<Json>)> _load(AppController app) async {
    final overview = await app.api.get('/admin/overview');
    final usersRes = await app.api.get('/admin/users');
    return (overview, usersRes.rows('items'));
  }

  Future<void> _approve(BuildContext context, AppController app, Json user) async {
    try {
      await app.api.post('/admin/users/${user.s('user_id')}/approve', {
        'daily_ai_quota': user.i('daily_ai_quota', 20),
      });
      if (!context.mounted) return;
      message(context, '已批准 ${user.s('username')}');
      _reload();
    } on Exception catch (error) {
      if (context.mounted) message(context, error);
    }
  }

  Future<void> _reject(BuildContext context, AppController app, Json user) async {
    try {
      await app.api.post('/admin/users/${user.s('user_id')}/reject', {});
      if (!context.mounted) return;
      message(context, '已拒绝 ${user.s('username')}');
      _reload();
    } on Exception catch (error) {
      if (context.mounted) message(context, error);
    }
  }

  Future<void> _toggleStatus(
    BuildContext context,
    AppController app,
    Json user,
    String nextStatus,
  ) async {
    try {
      await app.api.patch('/admin/users/${user.s('user_id')}', {
        'status': nextStatus,
      });
      if (!context.mounted) return;
      message(context, '已更新 ${user.s('username')} 状态为 $nextStatus');
      _reload();
    } on Exception catch (error) {
      if (context.mounted) message(context, error);
    }
  }

  Future<void> _editQuota(
    BuildContext context,
    AppController app,
    Json user,
  ) async {
    final ctrl = TextEditingController(text: '${user.i('daily_ai_quota', 20)}');
    final saved = await showDialog<int>(
      context: context,
      builder: (c) => AlertDialog(
        title: Text('调整 ${user.s('username')} 每日 AI 额度'),
        content: TextField(
          controller: ctrl,
          keyboardType: TextInputType.number,
          decoration: const InputDecoration(
            labelText: '每日最大真实大模型调用次数',
            helperText: '范围 0–10000；SQLite 缓存命中不消耗额度',
          ),
        ),
        actions: [
          TextButton(
            onPressed: () => Navigator.pop(c),
            child: const Text('取消'),
          ),
          FilledButton(
            onPressed: () {
              final v = int.tryParse(ctrl.text.trim());
              if (v != null && v >= 0 && v <= 10000) Navigator.pop(c, v);
            },
            child: const Text('保存'),
          ),
        ],
      ),
    );
    if (saved == null || !context.mounted) return;
    try {
      await app.api.patch('/admin/users/${user.s('user_id')}', {
        'daily_ai_quota': saved,
      });
      if (!context.mounted) return;
      message(context, '已更新每日 AI 额度为 $saved 次');
      _reload();
    } on Exception catch (error) {
      if (context.mounted) message(context, error);
    }
  }

  Color _statusColor(String status) => switch (status) {
    'ACTIVE' => P.deepGreen,
    'PENDING' => const Color(0xFFB76E00),
    _ => P.red,
  };

  @override
  Widget build(BuildContext context) {
    final app = AppScope.of(context);
    _future = _load(app);
    return Scaffold(
      appBar: AppBar(
        title: const Text('管理员控制台'),
        actions: [
          IconButton(
            tooltip: '刷新',
            icon: const Icon(Icons.refresh),
            onPressed: _reload,
          ),
        ],
      ),
      body: FutureBuilder<(Json, List<Json>)>(
        key: ValueKey(_localRev),
        future: _future,
        builder: (context, snap) {
          if (snap.connectionState == ConnectionState.waiting) {
            return const Center(child: CircularProgressIndicator());
          }
          if (snap.hasError) {
            return PageBody(
              children: [
                Panel(child: Text('无法加载管理员面板：${snap.error}')),
                action('重试', _reload),
              ],
            );
          }
          final (ov, users) = snap.data!;
          final userStats = ov.obj('users');
          final aiStats = ov.obj('ai_usage');
          final pending = users.where((u) => u.s('status') == 'PENDING').toList();

          return PageBody(
            refresh: () async => _reload(),
            children: [
              Panel(
                child: Column(
                  crossAxisAlignment: CrossAxisAlignment.start,
                  children: [
                    const Row(
                      children: [
                        Icon(
                          Icons.admin_panel_settings_outlined,
                          size: 16,
                          color: P.blue,
                        ),
                        SizedBox(width: 5),
                        Text(
                          '全站用户与 AI 成本概览',
                          style: TextStyle(
                            color: P.blue,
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
                            '待审批',
                            userStats.i('pending'),
                            color: P.carb,
                          ),
                        ),
                        Expanded(
                          child: metric(
                            '今日 LLM',
                            aiStats.i('today_llm_calls'),
                            color: P.blue,
                          ),
                        ),
                        Expanded(
                          child: metric(
                            '缓存命中',
                            aiStats.i('today_cache_hits'),
                            color: P.green,
                          ),
                        ),
                      ],
                    ),
                    const Padding(
                      padding: EdgeInsets.symmetric(vertical: 10),
                      child: Divider(height: 0.5, color: P.line),
                    ),
                    note(
                      '总用户 ${userStats.i('total')}（活跃 ${userStats.i('active')}）· 累计估算费用 ¥${aiStats.n('estimated_total_rmb').toStringAsFixed(3)}',
                    ),
                    note(
                      '浏览器也可访问 ${app.api.baseUrl}/admin 进行网页端审批',
                    ),
                  ],
                ),
              ),
              if (pending.isNotEmpty)
                Panel(
                  child: Column(
                    crossAxisAlignment: CrossAxisAlignment.start,
                    children: [
                      section('待审批注册申请（${pending.length}）'),
                      for (final u in pending) ...[
                        Padding(
                          padding: const EdgeInsets.symmetric(vertical: 6),
                          child: Column(
                            crossAxisAlignment: CrossAxisAlignment.start,
                            children: [
                              Text(
                                '${u.s('username')}（${u.s('display_name')}）',
                                style: const TextStyle(
                                  fontWeight: FontWeight.w700,
                                  fontSize: 14,
                                ),
                              ),
                              note(
                                '备注：${u.s('note').isEmpty ? '无' : u.s('note')} · 默认额度 ${u.i('daily_ai_quota', 20)} 次/天',
                              ),
                              const SizedBox(height: 6),
                              Row(
                                children: [
                                  FilledButton(
                                    onPressed: () => _approve(context, app, u),
                                    style: FilledButton.styleFrom(
                                      backgroundColor: P.green,
                                    ),
                                    child: const Text('批准'),
                                  ),
                                  const SizedBox(width: 8),
                                  OutlinedButton(
                                    onPressed: () => _reject(context, app, u),
                                    child: const Text('拒绝'),
                                  ),
                                ],
                              ),
                            ],
                          ),
                        ),
                        const Divider(color: P.line),
                      ],
                    ],
                  ),
                ),
              Panel(
                child: Column(
                  crossAxisAlignment: CrossAxisAlignment.start,
                  children: [
                    section('用户管理与 AI 每日额度'),
                    for (final u in users) ...[
                      Padding(
                        padding: const EdgeInsets.symmetric(vertical: 8),
                        child: Column(
                          crossAxisAlignment: CrossAxisAlignment.start,
                          children: [
                            Row(
                              children: [
                                Expanded(
                                  child: Text(
                                    '${u.s('username')} · ${u.s('display_name')}',
                                    style: const TextStyle(
                                      fontWeight: FontWeight.w700,
                                      fontSize: 14,
                                    ),
                                  ),
                                ),
                                Text(
                                  '${u.s('role')} · ${u.s('status')}',
                                  style: TextStyle(
                                    fontSize: 12,
                                    fontWeight: FontWeight.w700,
                                    color: _statusColor(u.s('status')),
                                  ),
                                ),
                              ],
                            ),
                            const SizedBox(height: 3),
                            note(
                              '今日 AI：已用 ${u.i('used_today')} / 额度 ${u.i('daily_ai_quota')} 次 · 缓存命中 ${u.i('cache_hits_today')} · 累计 ${u.i('used_total')} 次',
                            ),
                            const SizedBox(height: 6),
                            Wrap(
                              spacing: 8,
                              runSpacing: 6,
                              children: [
                                OutlinedButton(
                                  onPressed: () => _editQuota(context, app, u),
                                  child: const Text('调整 AI 额度'),
                                ),
                                if (u.s('status') == 'PENDING')
                                  FilledButton(
                                    onPressed: () => _approve(context, app, u),
                                    style: FilledButton.styleFrom(
                                      backgroundColor: P.green,
                                    ),
                                    child: const Text('批准'),
                                  ),
                                if (u.s('status') == 'ACTIVE' &&
                                    u.s('role') != 'admin')
                                  TextButton(
                                    onPressed: () => _toggleStatus(
                                      context,
                                      app,
                                      u,
                                      'DISABLED',
                                    ),
                                    child: const Text(
                                      '禁用',
                                      style: TextStyle(color: P.red),
                                    ),
                                  ),
                                if (u.s('status') == 'DISABLED' ||
                                    u.s('status') == 'REJECTED')
                                  TextButton(
                                    onPressed: () => _toggleStatus(
                                      context,
                                      app,
                                      u,
                                      'ACTIVE',
                                    ),
                                    child: const Text('启用'),
                                  ),
                              ],
                            ),
                          ],
                        ),
                      ),
                      const Divider(height: 1, color: P.line),
                    ],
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
