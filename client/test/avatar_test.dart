import 'dart:convert';
import 'dart:io';
import 'package:flutter/material.dart';
import 'package:flutter/services.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:nutripulse/core/api.dart';
import 'package:nutripulse/core/app_scope.dart';
import 'package:nutripulse/core/data.dart';
import 'package:nutripulse/features/profile/avatar_page.dart';
import 'package:nutripulse/features/profile/avatar_view.dart';
import 'package:nutripulse/features/profile/profile_page.dart';
import 'package:nutripulse/ui/design.dart';
import 'app_test.dart' show MemoryDevice;
import 'profile_conflict_test.dart' show ProfileApi;

final picture = File('test/fixtures/avatar.jpg').readAsBytesSync();
Json emptyAvatar([String version = '1:0']) => {
  'version': version,
  'has_image': false,
  'image_base64': null,
  'image_sha256': null,
  'mime_type': null,
  'width': null,
  'height': null,
  'updated_at': null,
};
Json filledAvatar([String version = '1:1']) => {
  ...emptyAvatar(version),
  'has_image': true,
  'image_base64': base64Encode(picture),
  'image_sha256': 'a' * 64,
  'mime_type': 'image/jpeg',
  'width': 96,
  'height': 96,
};

class AvatarDevice extends MemoryDevice {
  Uint8List? selectedPicture = picture;
  int selections = 0;
  @override
  Future<Uint8List?> photo(bool camera) async {
    selections++;
    return selectedPicture;
  }
}

class CacheFailureDevice extends AvatarDevice {
  bool failClear = true;
  @override
  Future<void> write(String key, String? value) async {
    if (failClear &&
        key.startsWith('read_snapshot:profile:') &&
        value == null) {
      throw PlatformException(code: 'SYNTHETIC_CACHE_FAILURE');
    }
    return super.write(key, value);
  }
}

class AvatarHubApi extends ProfileApi {
  bool offline = false;
  @override
  Future<Json> get(String path) {
    if (offline) throw ApiException('合成断网', code: 'CONNECTION_ERROR');
    return super.get(path);
  }
}

class AvatarApi extends ApiClient {
  Json current = emptyAvatar();
  final attempts = <Json>[];
  int failures = 0, reads = 0;
  bool malformed = false, corruptImage = false, wrongDimensions = false;
  ApiException? failure;
  @override
  Future<Json> get(String path) async {
    reads++;
    return {...current};
  }

  @override
  Future<Json> post(String path, [Json? data, String? key]) async {
    attempts.add({
      'data': {...data!},
      'key': key,
      'path': path,
    });
    if (failure != null) throw failure!;
    if (failures > 0) {
      failures--;
      throw ApiException('保存结果未知', code: 'CONNECTION_ERROR');
    }
    if (malformed) {
      return {'current': {}, 'superseded': false, 'applied_revision': 1};
    }
    current = data['image_base64'] == null
        ? emptyAvatar('1:1')
        : filledAvatar();
    if (corruptImage) {
      current['image_base64'] = base64Encode([255, 216, 255, 224]);
    }
    if (wrongDimensions) current['width'] = 512;
    return {
      'current': {...current},
      'superseded': false,
      'applied_revision': 1,
    };
  }
}

Widget avatarHost(AppController app, {bool enlarged = false}) => AppScope(
  controller: app,
  child: MaterialApp(
    theme: appTheme(),
    builder: (context, child) => MediaQuery(
      data: MediaQuery.of(
        context,
      ).copyWith(textScaler: TextScaler.linear(enlarged ? 1.5 : 1)),
      child: child!,
    ),
    home: const AvatarPage(),
  ),
);

Future<void> settleAvatar(WidgetTester tester) async {
  await tester.pump();
  final deadline = Stopwatch()..start();
  // The actual image codec uses OS threads; fake test time cannot complete it.
  while ((find.byType(LinearProgressIndicator).evaluate().isNotEmpty ||
          find.byType(CircularProgressIndicator).evaluate().isNotEmpty) &&
      deadline.elapsed < const Duration(seconds: 5)) {
    await tester.runAsync(
      () => Future<void>.delayed(const Duration(milliseconds: 10)),
    );
    await tester.pump(const Duration(milliseconds: 16));
  }
  expect(find.byType(LinearProgressIndicator), findsNothing);
  expect(find.byType(CircularProgressIndicator), findsNothing);
  await tester.pumpAndSettle();
}

Future<void> clickAvatar(WidgetTester tester, String label) async {
  await tester.scrollUntilVisible(
    find.text(label).last,
    200,
    scrollable: find.byType(Scrollable).first,
  );
  await settleAvatar(tester);
  await tester.tap(find.text(label).last);
  await settleAvatar(tester);
}

void main() {
  testWidgets(
    'a structurally valid but undecodable image never clears the original operation',
    (tester) async {
      final api = AvatarApi()..corruptImage = true;
      final device = AvatarDevice();
      await tester.pumpWidget(avatarHost(AppController(api, device)));
      await settleAvatar(tester);
      await clickAvatar(tester, '从相册选择头像');
      await clickAvatar(tester, '保存本次头像操作');
      await tester.tap(find.text('保存头像'));
      await settleAvatar(tester);
      expect(find.textContaining('无法完整解码'), findsOneWidget);
      expect(device.values['pending_avatar'], isNotNull);
      expect(find.text('头像已更新'), findsNothing);
      await tester.pumpWidget(const SizedBox());
      api.close();
    },
  );

  testWidgets('a decoded size mismatch keeps the operation for review', (
    tester,
  ) async {
    final api = AvatarApi()..wrongDimensions = true;
    final device = AvatarDevice();
    await tester.pumpWidget(avatarHost(AppController(api, device)));
    await settleAvatar(tester);
    await clickAvatar(tester, '从相册选择头像');
    await clickAvatar(tester, '保存本次头像操作');
    await tester.tap(find.text('保存头像'));
    await settleAvatar(tester);
    expect(find.textContaining('实际尺寸与响应不一致'), findsOneWidget);
    expect(device.values['pending_avatar'], isNotNull);
    await tester.pumpWidget(const SizedBox());
    api.close();
  });

  testWidgets(
    'profile snapshot retains the actual portrait while offline and keeps editing read-only',
    (tester) async {
      final api = AvatarHubApi();
      api.state['avatar'] = filledAvatar();
      final device = MemoryDevice();
      final app = AppController(api, device);
      await tester.pumpWidget(
        AppScope(
          controller: app,
          child: MaterialApp(theme: appTheme(), home: const ProfilePage()),
        ),
      );
      await settleAvatar(tester);
      expect(
        tester
            .widget<AvatarPicture>(find.byType(AvatarPicture))
            .data['image_base64'],
        base64Encode(picture),
      );
      expect(device.values['read_snapshot:profile:${api.baseUrl}'], isNotNull);
      api.offline = true;
      app.refresh();
      await settleAvatar(tester);
      expect(find.textContaining('只读缓存'), findsOneWidget);
      expect(
        tester
            .widget<AvatarPicture>(find.byType(AvatarPicture))
            .data['has_image'],
        true,
      );
      await tester.tap(find.byTooltip('管理头像'), warnIfMissed: false);
      await settleAvatar(tester);
      expect(find.byType(AvatarPage), findsNothing);
      await tester.pumpWidget(const SizedBox());
      api.close();
    },
  );

  testWidgets(
    'cache cleanup failure preserves the key and shows the known server state',
    (tester) async {
      final api = AvatarApi();
      final device = CacheFailureDevice();
      final app = AppController(api, device);
      await tester.pumpWidget(avatarHost(app));
      await settleAvatar(tester);
      await clickAvatar(tester, '从相册选择头像');
      await clickAvatar(tester, '保存本次头像操作');
      await tester.tap(find.text('保存头像'));
      await settleAvatar(tester);
      expect(find.textContaining('电脑端操作已完成'), findsOneWidget);
      expect(device.values['pending_avatar'], isNotNull);
      expect(
        tester
            .widget<AvatarPicture>(find.byType(AvatarPicture))
            .data['has_image'],
        true,
      );
      final original = {...api.attempts.single};
      device.failClear = false;
      await clickAvatar(tester, '使用原内容重试');
      expect(api.attempts.last, original);
      expect(device.values['pending_avatar'], isNull);
      expect(app.snapshotGeneration, 2);
      await tester.pumpWidget(const SizedBox());
      api.close();
    },
  );

  testWidgets('canceling the gallery does not create a pending request', (
    tester,
  ) async {
    final api = AvatarApi(), device = AvatarDevice()..selectedPicture = null;
    await tester.pumpWidget(avatarHost(AppController(api, device)));
    await settleAvatar(tester);
    await clickAvatar(tester, '从相册选择头像');
    expect(find.text('保存本次头像操作'), findsNothing);
    expect(api.attempts, isEmpty);
    expect(device.values['pending_avatar'], isNull);
    await tester.pumpWidget(const SizedBox());
    api.close();
  });

  testWidgets(
    'canceling confirmation preserves the selected preview and sends nothing',
    (tester) async {
      final api = AvatarApi(), device = AvatarDevice();
      await tester.pumpWidget(avatarHost(AppController(api, device)));
      await settleAvatar(tester);
      await clickAvatar(tester, '从相册选择头像');
      await clickAvatar(tester, '保存本次头像操作');
      expect(find.text('保存这张头像？'), findsOneWidget);
      await tester.tap(find.text('取消'));
      await settleAvatar(tester);
      expect(find.text('本次预览'), findsOneWidget);
      expect(api.attempts, isEmpty);
      expect(device.values['pending_avatar'], isNull);
      await tester.pumpWidget(const SizedBox());
      api.close();
    },
  );

  testWidgets(
    'unknown results survive reopening with the original bytes version server and key',
    (tester) async {
      final api = AvatarApi()..failures = 1;
      final device = AvatarDevice();
      final cacheKey = 'read_snapshot:profile:${api.baseUrl}';
      device.values[cacheKey] = 'old cached avatar';
      await tester.pumpWidget(avatarHost(AppController(api, device)));
      await settleAvatar(tester);
      await clickAvatar(tester, '从相册选择头像');
      await clickAvatar(tester, '保存本次头像操作');
      await tester.tap(find.text('保存头像'));
      await settleAvatar(tester);
      expect(device.values['pending_avatar'], isNotNull);
      expect(find.text('从相册选择头像'), findsNothing);
      final original = {...api.attempts.single};
      await tester.pumpWidget(const SizedBox());
      final reopened = AppController(api, device);
      await tester.pumpWidget(avatarHost(reopened));
      await settleAvatar(tester);
      await clickAvatar(tester, '使用原内容重试');
      expect(api.attempts.last, original);
      expect(device.selections, 1);
      expect(device.values['pending_avatar'], isNull);
      expect(device.values[cacheKey], isNull);
      expect(reopened.snapshotGeneration, 1);
      await tester.pumpWidget(const SizedBox());
      api.close();
    },
  );

  testWidgets('malformed save responses retain the request for verification', (
    tester,
  ) async {
    final api = AvatarApi()..malformed = true;
    final device = AvatarDevice();
    await tester.pumpWidget(avatarHost(AppController(api, device)));
    await settleAvatar(tester);
    await clickAvatar(tester, '从相册选择头像');
    await clickAvatar(tester, '保存本次头像操作');
    await tester.tap(find.text('保存头像'));
    await settleAvatar(tester);
    expect(device.values['pending_avatar'], isNotNull);
    expect(find.textContaining('头像响应或版本无效'), findsOneWidget);
    expect(find.text('头像已更新'), findsNothing);
    await tester.pumpWidget(const SizedBox());
    api.close();
  });

  testWidgets(
    're-reading a conflicting avatar never silently changes the pending version',
    (tester) async {
      final api = AvatarApi()
        ..failure = ApiException(
          '头像已变化',
          code: 'VERSION_CONFLICT',
          status: 409,
        );
      final device = AvatarDevice();
      await tester.pumpWidget(avatarHost(AppController(api, device)));
      await settleAvatar(tester);
      await clickAvatar(tester, '从相册选择头像');
      await clickAvatar(tester, '保存本次头像操作');
      await tester.tap(find.text('保存头像'));
      await settleAvatar(tester);
      final original = {...api.attempts.single};
      api.current = filledAvatar('1:2');
      await clickAvatar(tester, '重新读取当前头像');
      await clickAvatar(tester, '使用原内容重试');
      expect(api.attempts.last, original);
      expect(device.values['pending_avatar'], isNotNull);
      await tester.pumpWidget(const SizedBox());
      api.close();
    },
  );

  testWidgets(
    'removal needs confirmation and invalidates the old portrait cache',
    (tester) async {
      final api = AvatarApi()..current = filledAvatar();
      final device = AvatarDevice();
      final cacheKey = 'read_snapshot:profile:${api.baseUrl}';
      device.values[cacheKey] = 'old cached portrait';
      await tester.pumpWidget(avatarHost(AppController(api, device)));
      await settleAvatar(tester);
      await clickAvatar(tester, '预览移除头像');
      await clickAvatar(tester, '保存本次头像操作');
      expect(api.attempts, isEmpty);
      await tester.tap(find.text('移除头像'));
      await settleAvatar(tester);
      expect(api.attempts.single.obj('data')['image_base64'], isNull);
      expect(api.attempts.single.obj('data')['version'], '1:1');
      expect(device.values[cacheKey], isNull);
      expect(device.values['pending_avatar'], isNull);
      expect(find.text('预览移除头像'), findsNothing);
      await tester.pumpWidget(const SizedBox());
      api.close();
    },
  );

  testWidgets(
    'corrupt local requests require explicit clearing and are never treated as empty',
    (tester) async {
      final api = AvatarApi(), device = AvatarDevice();
      device.values['pending_avatar'] = 'not-json';
      await tester.pumpWidget(avatarHost(AppController(api, device)));
      await settleAvatar(tester);
      expect(find.text('从相册选择头像'), findsNothing);
      expect(api.reads, 0);
      await clickAvatar(tester, '清除无法读取的本机请求');
      await tester.tap(find.text('取消'));
      await settleAvatar(tester);
      expect(device.values['pending_avatar'], 'not-json');
      await clickAvatar(tester, '清除无法读取的本机请求');
      await tester.tap(find.text('清除本机请求'));
      await settleAvatar(tester);
      expect(device.values['pending_avatar'], isNull);
      expect(api.attempts, isEmpty);
      expect(find.text('从相册选择头像'), findsOneWidget);
      await tester.pumpWidget(const SizedBox());
      api.close();
    },
  );

  testWidgets('avatar editing remains usable at 320dp and enlarged text', (
    tester,
  ) async {
    tester.view.physicalSize = const Size(320, 800);
    tester.view.devicePixelRatio = 1;
    addTearDown(tester.view.resetPhysicalSize);
    addTearDown(tester.view.resetDevicePixelRatio);
    final api = AvatarApi(), device = AvatarDevice();
    await tester.pumpWidget(
      avatarHost(AppController(api, device), enlarged: true),
    );
    await settleAvatar(tester);
    await clickAvatar(tester, '从相册选择头像');
    await clickAvatar(tester, '保存本次头像操作');
    expect(tester.takeException(), isNull);
    await tester.tap(find.text('取消'));
    await settleAvatar(tester);
    await tester.pumpWidget(const SizedBox());
    api.close();
  });

  test(
    'inconsistent empty images and malformed image payloads fail at the response boundary',
    () {
      expect(
        () => validateAvatar(emptyAvatar()..['image_base64'] = '/9j/'),
        throwsA(isA<ApiException>()),
      );
      expect(
        () => validateAvatar(filledAvatar()..['image_base64'] = '/9j/bad!'),
        throwsA(isA<ApiException>()),
      );
      expect(
        () => validateAvatar(filledAvatar()..['width'] = 513),
        throwsA(isA<ApiException>()),
      );
    },
  );
}
