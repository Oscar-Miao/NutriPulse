import 'package:flutter/material.dart';
import '../../core/app_scope.dart';
import '../../core/data.dart';
import '../../ui/design.dart';
import 'admin_page.dart';

/// Displays current logged-in account, today's AI quota usage, Admin Console link (for admins),
/// and Logout button inside ProfilePage.
class AccountPanel extends StatefulWidget {
  const AccountPanel({super.key});

  @override
  State<AccountPanel> createState() => _AccountPanelState();
}

class _AccountPanelState extends State<AccountPanel> {
  int _seenRev = -1;
  Json? _me;

  Future<void> _load(AppController app) async {
    try {
      final data = await app.api.get('/auth/me');
      if (!mounted) return;
      if (data.containsKey('username') && data.containsKey('quota')) {
        setState(() => _me = data);
      } else {
        setState(() => _me = null);
      }
    } catch (_) {
      if (mounted) setState(() => _me = null);
    }
  }

  Future<void> _logout(BuildContext context, AppController app) async {
    if (!await confirm(context, '退出当前账号？', '退出后将返回登录页，可切换其他已审批账号登录。')) {
      return;
    }
    if (!context.mounted) return;
    await app.signOut();
  }

  @override
  Widget build(BuildContext context) {
    final app = AppScope.of(context);
    if (_seenRev != app.revision) {
      _seenRev = app.revision;
      _load(app);
    }
    final me = _me;
    if (me == null) return const SizedBox.shrink();
    final quota = me.obj('quota');
    final isAdmin = me.s('role') == 'admin';

    return Panel(
      child: Column(
        crossAxisAlignment: CrossAxisAlignment.start,
        children: [
          Row(
            children: [
              const Icon(Icons.verified_user_outlined, color: P.green, size: 20),
              const SizedBox(width: 8),
              Expanded(
                child: Text(
                  '当前账号：${me.s('username')}',
                  style: const TextStyle(fontWeight: FontWeight.w700, fontSize: 15),
                ),
              ),
              pill(isAdmin ? '管理员' : '已审批成员'),
            ],
          ),
          const SizedBox(height: 8),
          note(
            '今日 AI 额度：已用 ${quota.i('used_today')} / ${quota.i('daily_ai_quota')} 次（剩余 ${quota.i('remaining_today')} 次 · 缓存免费命中 ${quota.i('cache_hits_today')} 次）',
          ),
          if (isAdmin) ...[
            const Divider(color: P.line),
            ListTile(
              contentPadding: EdgeInsets.zero,
              leading: const Icon(Icons.admin_panel_settings_outlined, color: P.deepGreen),
              title: const Text('管理员控制台'),
              subtitle: const Text('审批新注册用户、调整每人每日 AI 额度'),
              trailing: const Icon(Icons.chevron_right),
              onTap: () => Navigator.push(
                context,
                MaterialPageRoute(builder: (_) => const AdminPage()),
              ),
            ),
          ],
          const Divider(color: P.line),
          ListTile(
            contentPadding: EdgeInsets.zero,
            leading: const Icon(Icons.logout_rounded, color: P.red),
            title: const Text('退出登录 / 切换账号', style: TextStyle(color: P.red)),
            onTap: () => _logout(context, app),
          ),
        ],
      ),
    );
  }
}
