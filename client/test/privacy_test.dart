import 'package:flutter/material.dart';
import 'package:flutter/services.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:nutripulse/core/api.dart';
import 'package:nutripulse/core/app_scope.dart';
import 'package:nutripulse/core/data.dart';
import 'package:nutripulse/core/native_device.dart';
import 'package:nutripulse/features/profile/privacy_page.dart';
import 'package:nutripulse/features/eat/chat_page.dart';
import 'package:nutripulse/features/diet/diet_page.dart';
import 'package:nutripulse/ui/design.dart';
import 'app_test.dart' show FixtureApi, MemoryDevice;

class PolicyApi extends ApiClient {
  Json policy = {
    'agent_sharing_enabled': false,
    'chat_retention_days': 90,
    'photo_retention_days': 7,
    'version': 1,
    'audit_retention_days': 180,
  };
  final writes = <Json>[];
  bool offline = false;
  @override
  Future<Json> get(String path) async {
    if (offline) throw ApiException('电脑未连接', code: 'CONNECTION_ERROR');
    return {...policy};
  }

  @override
  Future<Json> put(String path, Json data) async {
    if (data['version'] != policy['version']) {
      throw ApiException('设置已变更，请重新读取', code: 'VERSION_CONFLICT', status: 409);
    }
    writes.add(data);
    policy = {...policy, ...data, 'version': policy.n('version').toInt() + 1};
    return {...policy};
  }
}

class PolicyDevice extends NativeDevice {
  int retention = 7;
  bool hasDraft = true;
  final values = <String, String>{};
  @override
  Future<void> setPhotoRetention(int days) async {
    retention = days;
    if (days == 0) hasDraft = false;
  }

  @override
  Future<Json> photoPolicy() async => {
    'retention_days': retention,
    'has_draft': hasDraft,
    'expires_at': null,
  };
  @override
  Future<void> clearPhotoDraft() async {
    hasDraft = false;
  }

  @override
  Future<void> write(String key, String? value) async {
    if (value == null) {
      values.remove(key);
    } else {
      values[key] = value;
    }
  }
}

class UnsavedChatApi extends ApiClient {
  int closed = 0;
  @override
  Future<Json> get(String path) async => {
    'session': {'status': 'ACTIVE'},
    'messages': [],
    'history_retained': false,
    'context_expired': false,
  };
  @override
  Future<Json> post(String path, [Json? data, String? key]) async {
    closed++;
    return {'status': 'CLOSED', 'history_retained': false};
  }
}

class CorruptPhotoDevice extends MemoryDevice {
  bool corrupt = true;
  @override
  Future<Json?> photoDraft() async {
    if (corrupt) {
      throw PlatformException(code: 'PLATFORM_ERROR', message: '草稿无法解密');
    }
    return null;
  }

  @override
  Future<void> clearPhotoDraft() async {
    corrupt = false;
  }
}

Widget host(AppController app, Widget child) => AppScope(
  controller: app,
  child: MaterialApp(theme: appTheme(), home: child),
);

Future<void> revealSave(WidgetTester tester) =>
    tester.scrollUntilVisible(find.text('保存隐私设置'), 250);

void main() {
  testWidgets(
    'sharing requires explicit confirmation; cancelling does not change the policy',
    (tester) async {
      final live = PolicyApi();
      final app = AppController(live, PolicyDevice());
      await tester.pumpWidget(host(app, const PrivacyPage()));
      await tester.pumpAndSettle();
      expect(tester.widget<Switch>(find.byType(Switch)).value, isFalse);
      await tester.tap(find.byType(Switch));
      await revealSave(tester);
      await tester.tap(find.text('保存隐私设置'));
      await tester.pumpAndSettle();
      expect(find.text('允许联网 AI 共享？'), findsOneWidget);
      await tester.tap(find.text('取消'));
      await tester.pumpAndSettle();
      expect(live.writes, isEmpty);
      await tester.tap(find.text('保存隐私设置'));
      await tester.pumpAndSettle();
      await tester.tap(find.text('允许共享'));
      await tester.pumpAndSettle();
      expect(live.policy['agent_sharing_enabled'], isTrue);
      await tester.pumpWidget(const SizedBox());
      app.api.close();
    },
  );

  testWidgets(
    'disabling history warns about deletion and sends the current version',
    (tester) async {
      final live = PolicyApi();
      final app = AppController(live, PolicyDevice());
      await tester.pumpWidget(host(app, const PrivacyPage()));
      await tester.pumpAndSettle();
      await tester.tap(find.text('90 天'));
      await tester.pumpAndSettle();
      await tester.tap(find.text('不保存对话').last);
      await tester.pumpAndSettle();
      await revealSave(tester);
      await tester.tap(find.text('保存隐私设置'));
      await tester.pumpAndSettle();
      expect(find.text('缩短保留时间？'), findsOneWidget);
      await tester.tap(find.text('保存并清理'));
      await tester.pumpAndSettle();
      expect(live.writes.single['chat_retention_days'], 0);
      expect(live.writes.single['version'], 1);
      expect(tester.takeException(), isNull);
      await tester.pumpWidget(const SizedBox());
      app.api.close();
    },
  );

  testWidgets(
    'local encrypted photo can be removed while the computer is offline',
    (tester) async {
      final api = PolicyApi()..offline = true, device = PolicyDevice();
      final app = AppController(api, device);
      await tester.pumpWidget(host(app, const PrivacyPage()));
      await tester.pumpAndSettle();
      expect(find.text('电脑未连接'), findsOneWidget);
      await tester.tap(find.text('删除本机照片草稿'));
      await tester.pumpAndSettle();
      await tester.tap(find.text('确认'));
      await tester.pumpAndSettle();
      expect(device.hasDraft, isFalse);
      expect(find.byType(Switch), findsNothing);
      await tester.pumpWidget(const SizedBox());
      api.close();
    },
  );

  testWidgets('failed refresh does not leave stale consent controls visible', (
    tester,
  ) async {
    final api = PolicyApi();
    api.policy['agent_sharing_enabled'] = true;
    final app = AppController(api, PolicyDevice());
    await tester.pumpWidget(host(app, const PrivacyPage()));
    await tester.pumpAndSettle();
    expect(tester.widget<Switch>(find.byType(Switch)).value, isTrue);
    api.offline = true;
    await tester.scrollUntilVisible(find.text('重新读取最新设置'), 250);
    await tester.tap(find.text('重新读取最新设置'));
    await tester.pumpAndSettle();
    expect(find.byType(Switch), findsNothing);
    expect(find.text('电脑未连接'), findsOneWidget);
    await tester.pumpWidget(const SizedBox());
    api.close();
  });

  testWidgets(
    'unsaved chat closes server context and removes its local bookmark before leaving',
    (tester) async {
      final api = UnsavedChatApi(), device = PolicyDevice();
      final app = AppController(api, device);
      device.values['chat:${api.baseUrl}'] = 'chat1';
      await tester.pumpWidget(
        host(
          app,
          Builder(
            builder: (context) => Scaffold(
              body: TextButton(
                onPressed: () => Navigator.push(
                  context,
                  MaterialPageRoute(
                    builder: (_) => const ChatPage(id: 'chat1'),
                  ),
                ),
                child: const Text('打开'),
              ),
            ),
          ),
        ),
      );
      await tester.tap(find.text('打开'));
      await tester.pumpAndSettle();
      await tester.pageBack();
      await tester.pumpAndSettle();
      expect(api.closed, 1);
      expect(device.values, isEmpty);
      expect(find.text('打开'), findsOneWidget);
      await tester.pumpWidget(const SizedBox());
      api.close();
    },
  );

  testWidgets(
    'corrupt encrypted draft is visible and removable instead of silently hidden',
    (tester) async {
      final api = FixtureApi(), device = CorruptPhotoDevice();
      final app = AppController(api, device);
      await tester.pumpWidget(host(app, const Scaffold(body: DietPage())));
      await tester.pumpAndSettle();
      await tester.scrollUntilVisible(find.text('删除无法读取的草稿'), 250);
      await tester.ensureVisible(find.text('删除无法读取的草稿'));
      await tester.pumpAndSettle();
      await tester.tap(find.text('删除无法读取的草稿'));
      await tester.pumpAndSettle();
      await tester.tap(find.text('确认'));
      await tester.pumpAndSettle();
      expect(device.corrupt, isFalse);
      expect(find.text('删除无法读取的草稿'), findsNothing);
      await tester.pumpWidget(const SizedBox());
      api.close();
    },
  );

  testWidgets('privacy settings support a narrow screen and enlarged text', (
    tester,
  ) async {
    tester.view.physicalSize = const Size(320, 800);
    tester.view.devicePixelRatio = 1;
    addTearDown(tester.view.resetPhysicalSize);
    addTearDown(tester.view.resetDevicePixelRatio);
    final app = AppController(PolicyApi(), PolicyDevice());
    await tester.pumpWidget(
      host(
        app,
        const MediaQuery(
          data: MediaQueryData(
            size: Size(320, 800),
            textScaler: TextScaler.linear(1.4),
          ),
          child: PrivacyPage(),
        ),
      ),
    );
    await tester.pumpAndSettle();
    await revealSave(tester);
    expect(tester.takeException(), isNull);
    await tester.pumpWidget(const SizedBox());
    app.api.close();
  });
}
