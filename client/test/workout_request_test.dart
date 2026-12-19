import 'dart:async';
import 'dart:convert';
import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:nutripulse/core/api.dart';
import 'package:nutripulse/core/app_scope.dart';
import 'package:nutripulse/core/data.dart';
import 'package:nutripulse/features/fitness/workout_request.dart';
import 'app_test.dart' show MemoryDevice;

class WorkoutApi extends ApiClient {
  final calls = <Json>[];
  dynamic version = '1:0';
  bool offline = false, loseResponse = false, invalidResponse = false;
  Completer<Json>? contextResult;
  @override
  Future<Json> request(
    String method,
    String path, {
    Json? data,
    String? key,
  }) async {
    calls.add({'method': method, 'path': path, 'data': data, 'key': key});
    if (method == 'GET') {
      if (offline) throw ApiException('电脑服务未连接');
      return contextResult == null
          ? {'version': version}
          : await contextResult!.future;
    }
    if (loseResponse) throw ApiException('模拟保存后响应丢失');
    return invalidResponse ? {} : {'id': 'saved-workout'};
  }
}

class FailingWorkoutDevice extends MemoryDevice {
  bool failWrite = false, failClear = false;
  @override
  Future<void> write(String key, String? value) async {
    if (failWrite || value == null && failClear) {
      throw ApiException('测试：本机持久化失败');
    }
    await super.write(key, value);
  }
}

Json body() => {
  'local_date': '2026-11-03',
  'workout_type': 'walking',
  'minutes': 10,
  'kcal': 100,
};
WorkoutRequest restored(MemoryDevice device) => WorkoutRequest.fromJson(
  object(jsonDecode(device.values['pending_workout']!)),
);

void main() {
  late WorkoutApi api;
  late FailingWorkoutDevice device;
  late AppController app;
  setUp(() {
    api = WorkoutApi();
    device = FailingWorkoutDevice();
    app = AppController(api, device);
  });
  tearDown(() {
    app.dispose();
    api.close();
  });

  test(
    'offline preparation persists an unsent draft, then explicit submission acquires current version',
    () async {
      api.offline = true;
      final request = WorkoutRequest(body());
      await expectLater(request.submit(app), throwsA(isA<ApiException>()));
      final draft = restored(device);
      expect(draft.prepared, isFalse);
      expect(draft.write.payload, body());
      expect(api.calls.where((c) => c['method'] == 'POST'), isEmpty);
      api.offline = false;
      api.version = '2:0';
      final saved = await draft.submit(app);
      expect(saved['id'], 'saved-workout');
      expect(api.calls.last['data']['version'], '2:0');
      expect(api.calls.last['key'], request.write.key);
      expect(device.values, isEmpty);
    },
  );

  test(
    'unknown POST result survives restart and never reacquires a newer privacy version',
    () async {
      api.loseResponse = true;
      final request = WorkoutRequest(body());
      await expectLater(request.submit(app), throwsA(isA<ApiException>()));
      final frozen = api.calls.last;
      final retry = restored(device);
      expect(retry.prepared, isTrue);
      api.version = '9:0';
      api.loseResponse = false;
      await retry.submit(app);
      expect(api.calls.where((c) => c['method'] == 'GET').length, 1);
      expect(api.calls.last, frozen);
    },
  );

  test(
    'caller changes cannot change frozen exercise sets or prescription version',
    () async {
      final payload = body()
        ..['sets'] = [
          {'exercise_name': '卧推', 'reps': 8},
        ];
      payload['session_version'] = 'a' * 64;
      final request = WorkoutRequest(payload);
      payload['sets'][0]['reps'] = 99;
      payload['session_version'] = 'b' * 64;
      await request.submit(app);
      expect(api.calls.last['data']['sets'][0]['reps'], 8);
      expect(api.calls.last['data']['session_version'], 'a' * 64);
    },
  );

  test('a different outstanding request is never overwritten', () async {
    api.offline = true;
    await expectLater(
      WorkoutRequest(body()).submit(app),
      throwsA(isA<ApiException>()),
    );
    final stored = device.values['pending_workout'];
    await expectLater(
      WorkoutRequest(body()).submit(app),
      throwsA(isA<ApiException>()),
    );
    expect(device.values['pending_workout'], stored);
    expect(api.calls.length, 1);
  });

  test(
    'an older unsent view cannot replace a request that has already attempted POST',
    () async {
      api.offline = true;
      final olderDraft = WorkoutRequest(body());
      await expectLater(olderDraft.submit(app), throwsA(isA<ApiException>()));
      final anotherView = restored(device);
      api.offline = false;
      api.loseResponse = true;
      await expectLater(anotherView.submit(app), throwsA(isA<ApiException>()));
      final frozen = device.values['pending_workout'], count = api.calls.length;
      api.version = '9:0';
      await expectLater(olderDraft.submit(app), throwsA(isA<ApiException>()));
      expect(device.values['pending_workout'], frozen);
      expect(api.calls.length, count);
    },
  );

  test(
    'server switch cannot send a local draft to a different computer',
    () async {
      api.offline = true;
      await expectLater(
        WorkoutRequest(body()).submit(app),
        throwsA(isA<ApiException>()),
      );
      final retry = restored(device), count = api.calls.length;
      api.baseUrl = 'http://127.0.0.1:9999';
      await expectLater(retry.submit(app), throwsA(isA<ApiException>()));
      expect(api.calls.length, count);
      expect(device.values, isNotEmpty);
    },
  );

  test('failed durable write prevents any HTTP request', () async {
    device.failWrite = true;
    await expectLater(
      WorkoutRequest(body()).submit(app),
      throwsA(isA<ApiException>()),
    );
    expect(api.calls, isEmpty);
  });

  test('invalid context keeps an unsent draft and prevents POST', () async {
    api.version = 'bad';
    await expectLater(
      WorkoutRequest(body()).submit(app),
      throwsA(isA<ApiException>()),
    );
    expect(restored(device).prepared, isFalse);
    expect(api.calls.where((c) => c['method'] == 'POST'), isEmpty);
  });

  test(
    'erasure during context read cannot send or repersist the old request',
    () async {
      api.contextResult = Completer<Json>();
      final attempt = WorkoutRequest(body()).submit(app);
      await Future<void>.delayed(Duration.zero);
      app.snapshotGeneration++;
      device.values.clear();
      api.contextResult!.complete({'version': '2:0'});
      await expectLater(attempt, throwsA(isA<ApiException>()));
      expect(api.calls.where((c) => c['method'] == 'POST'), isEmpty);
      expect(device.values, isEmpty);
    },
  );

  test(
    'malformed success and cleanup failures retain the original prepared request',
    () async {
      api.invalidResponse = true;
      final request = WorkoutRequest(body());
      await expectLater(request.submit(app), throwsA(isA<ApiException>()));
      expect(restored(device).prepared, isTrue);
      api.invalidResponse = false;
      device.failClear = true;
      await expectLater(
        restored(device).submit(app),
        throwsA(isA<ApiException>()),
      );
      expect(restored(device).write.key, request.write.key);
      expect(app.revision, 1);
    },
  );

  test(
    'legacy pending request remains frozen and never gains a new version',
    () async {
      final legacy = PendingWrite('/workouts', body(), serverUrl: api.baseUrl);
      device.values['pending_workout'] = jsonEncode(legacy.toJson());
      await restored(device).submit(app);
      expect(api.calls.length, 1);
      expect(api.calls.single['data'].containsKey('version'), isFalse);
    },
  );

  testWidgets('unsent draft banner labels intent and sends nothing on render', (
    tester,
  ) async {
    api.offline = true;
    await expectLater(
      WorkoutRequest(body()).submit(app),
      throwsA(isA<ApiException>()),
    );
    final count = api.calls.length;
    await tester.pumpWidget(
      AppScope(
        controller: app,
        child: const MaterialApp(home: Scaffold(body: WorkoutPendingBanner())),
      ),
    );
    await tester.pumpAndSettle();
    expect(find.text('有一份尚未发送的运动草稿'), findsOneWidget);
    expect(find.text('查看并提交本机草稿'), findsOneWidget);
    expect(api.calls.length, count);
    expect(tester.takeException(), isNull);
  });

  testWidgets('damaged local content produces an explicit cleanup state', (
    tester,
  ) async {
    device.values['pending_workout'] = 'not json';
    await tester.pumpWidget(
      AppScope(
        controller: app,
        child: const MaterialApp(home: Scaffold(body: WorkoutPendingBanner())),
      ),
    );
    await tester.pumpAndSettle();
    expect(find.text('清除损坏的本机待处理内容'), findsOneWidget);
    expect(api.calls, isEmpty);
    expect(tester.takeException(), isNull);
  });
}
