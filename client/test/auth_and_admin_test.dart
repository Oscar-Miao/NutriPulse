import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:nutripulse/core/api.dart';
import 'package:nutripulse/core/app_scope.dart';
import 'package:nutripulse/core/data.dart';
import 'package:nutripulse/core/native_device.dart';
import 'package:nutripulse/features/auth/auth_page.dart';
import 'package:nutripulse/features/profile/account_panel.dart';
import 'package:nutripulse/features/profile/admin_page.dart';

class _FakeAuthApi extends ApiClient {
  final List<(String, String, Json?)> calls = [];
  String role;
  List<Json> users;

  _FakeAuthApi({this.role = 'admin', List<Json>? users})
    : users =
          users ??
          [
            {
              'user_id': 'u-admin',
              'username': 'admin',
              'display_name': '系统管理员',
              'role': 'admin',
              'status': 'ACTIVE',
              'daily_ai_quota': 500,
              'used_today': 2,
              'cache_hits_today': 5,
              'used_total': 10,
              'note': '',
            },
            {
              'user_id': 'u-pending',
              'username': 'alice_new',
              'display_name': '爱丽丝',
              'role': 'member',
              'status': 'PENDING',
              'daily_ai_quota': 20,
              'used_today': 0,
              'cache_hits_today': 0,
              'used_total': 0,
              'note': '课程组员',
            },
          ];

  @override
  Future<Json> request(
    String method,
    String path, {
    Json? data,
    String? key,
  }) async {
    calls.add((method, path, data));
    if (method == 'POST' && path == '/auth/register') {
      return {
        'status': 'PENDING',
        'message': '注册申请已提交，请等待管理员审批后登录',
      };
    }
    if (method == 'POST' && path == '/auth/login') {
      return {
        'access_token': 'tok-demo-123',
        'username': data?['username'] ?? 'admin',
        'role': role,
      };
    }
    if (method == 'GET' && path == '/auth/me') {
      return {
        'user_id': role == 'admin' ? 'u-admin' : 'u-member',
        'username': role == 'admin' ? 'admin' : 'alice_new',
        'display_name': role == 'admin' ? '系统管理员' : '爱丽丝',
        'role': role,
        'status': 'ACTIVE',
        'quota': {
          'daily_ai_quota': role == 'admin' ? 500 : 20,
          'used_today': 3,
          'remaining_today': role == 'admin' ? 497 : 17,
          'cache_hits_today': 4,
        },
      };
    }
    if (method == 'GET' && path == '/admin/overview') {
      final pendingCount = users.where((u) => u.s('status') == 'PENDING').length;
      return {
        'users': {
          'total': users.length,
          'active': users.length - pendingCount,
          'pending': pendingCount,
        },
        'ai_usage': {
          'today_llm_calls': 3,
          'today_cache_hits': 5,
          'estimated_total_rmb': 0.012,
        },
      };
    }
    if (method == 'GET' && path == '/admin/users') {
      return {'items': users};
    }
    if (method == 'POST' && path.endsWith('/approve')) {
      for (final u in users) {
        if (path.contains(u.s('user_id'))) {
          u['status'] = 'ACTIVE';
        }
      }
      return {'status': 'ACTIVE'};
    }
    if (method == 'PATCH' && path.startsWith('/admin/users/')) {
      for (final u in users) {
        if (path.contains(u.s('user_id'))) {
          if (data?['daily_ai_quota'] != null) {
            u['daily_ai_quota'] = data!['daily_ai_quota'];
          }
          if (data?['status'] != null) {
            u['status'] = data!['status'];
          }
        }
      }
      return {'ok': true};
    }
    return {};
  }
}

class _FakeDevice extends NativeDevice {
  String? savedUrl;
  String? savedToken;

  @override
  Future<void> configure(String url, String token) async {
    savedUrl = url;
    savedToken = token;
  }
}

void main() {
  testWidgets('AuthPage submits registration for approval and logs in', (
    tester,
  ) async {
    final api = _FakeAuthApi();
    final device = _FakeDevice();
    var authenticated = false;

    await tester.pumpWidget(
      MaterialApp(
        home: AuthPage(
          device: device,
          initialUrl: '',
          onAuthenticated: () => authenticated = true,
          clientFactory: (_) => api,
        ),
      ),
    );
    await tester.pumpAndSettle();

    expect(find.textContaining(defaultCloudUrl), findsOneWidget);

    // Switch to register mode
    await tester.tap(find.text('注册申请'));
    await tester.pumpAndSettle();
    await tester.enterText(find.byType(TextField).at(0), 'alice_new');
    await tester.enterText(find.byType(TextField).at(1), '爱丽丝');
    await tester.enterText(find.byType(TextField).at(2), 'secret123');
    await tester.tap(find.text('提交注册申请'));
    await tester.pumpAndSettle();

    expect(find.textContaining('等待管理员审批'), findsOneWidget);
    expect(api.calls.any((c) => c.$1 == 'POST' && c.$2 == '/auth/register'), isTrue);

    // Now log in (register switched back to login mode)
    await tester.tap(find.text('立即登录'));
    await tester.pumpAndSettle();
    expect(authenticated, isTrue);
    expect(device.savedToken, 'tok-demo-123');
    expect(device.savedUrl, defaultCloudUrl);
  });

  testWidgets('AccountPanel shows quota and hides Admin Console for regular member', (
    tester,
  ) async {
    final memberApi = _FakeAuthApi(role: 'member');
    final controller = AppController(memberApi, _FakeDevice());

    await tester.pumpWidget(
      AppScope(
        controller: controller,
        child: const MaterialApp(
          home: Scaffold(body: SingleChildScrollView(child: AccountPanel())),
        ),
      ),
    );
    await tester.pumpAndSettle();

    expect(find.text('当前账号：alice_new'), findsOneWidget);
    expect(find.textContaining('已用 3 / 20 次'), findsOneWidget);
    expect(find.text('管理员控制台'), findsNothing);
  });

  testWidgets('AdminPage lists pending registrations and approves user', (
    tester,
  ) async {
    final adminApi = _FakeAuthApi(role: 'admin');
    final controller = AppController(adminApi, _FakeDevice());

    await tester.pumpWidget(
      AppScope(
        controller: controller,
        child: const MaterialApp(home: AdminPage()),
      ),
    );
    await tester.pumpAndSettle();

    expect(find.text('全站用户与 AI 成本概览'), findsOneWidget);
    expect(find.textContaining('待审批注册申请（1）'), findsOneWidget);

    await tester.tap(find.text('批准').first);
    await tester.pumpAndSettle();

    expect(
      adminApi.calls.any((c) => c.$1 == 'POST' && c.$2 == '/admin/users/u-pending/approve'),
      isTrue,
    );
    expect(find.textContaining('待审批注册申请'), findsNothing);
  });
}
