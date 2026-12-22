import 'dart:async';
import 'dart:convert';
import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:nutripulse/core/app_scope.dart';
import 'package:nutripulse/core/api.dart';
import 'package:nutripulse/core/read_snapshot.dart';
import 'package:nutripulse/core/data.dart';
import 'package:nutripulse/features/analytics/analytics_page.dart';
import 'package:nutripulse/features/analytics/diagnosis_view.dart';
import 'package:nutripulse/features/analytics/macro_percentages.dart';
import 'package:nutripulse/features/diet/diet_page.dart';
import 'package:nutripulse/features/fitness/rest_clock.dart';
import 'package:nutripulse/features/fitness/rest_timer.dart';
import 'package:nutripulse/features/fitness/workout_editor.dart';
import 'package:nutripulse/ui/design.dart';
import 'package:nutripulse/ui/forms.dart';
import 'app_test.dart' show FixtureApi, MemoryDevice;

class ReminderDevice extends MemoryDevice {
  final deadlines = <int?>[];
  bool granted = false;
  @override
  Future<bool> restReminder(int? deadline) async {
    deadlines.add(deadline);
    return granted;
  }
}

class DelayedDiagnosisApi extends FixtureApi {
  final result = Completer<Json>();
  @override
  Future<Json> post(String path, [Json? data, String? key]) => result.future;
}

class MacroApi extends FixtureApi {
  @override
  Future<Json> get(String path) async {
    final result = await super.get(path);
    if (path.startsWith('/nutrition/days')) {
      final summary = result['summary'] as Json;
      summary['macros'] = {'carb_g': 300, 'protein_g': 120, 'fat_g': 30};
    }
    return result;
  }
}

Json report() => {
  'version': 2,
  'source': 'rules-v1',
  'start': '2026-10-26',
  'end': '2026-11-01',
  'created_at': '2026-11-01T02:00:00Z',
  'confidence': null,
  'model_name': 'rules-v1',
  'prompt_version': 'rule-diagnosis.v1',
  'input_hash': 'a' * 64,
  'observations': ['可追溯的观察'],
  'advice_details': [
    {
      'text': '请复核记录与目标',
      'evidence_refs': [
        {'period': '2026-10-31', 'metric': 'net_kcal', 'value': -600},
      ],
    },
  ],
};

Widget host(Widget child, AppController app) => AppScope(
  controller: app,
  child: MaterialApp(
    theme: appTheme(),
    home: Scaffold(body: child),
  ),
);

void main() {
  test(
    'offline snapshots are scoped to server and selection; HTTP failures stay visible',
    () async {
      final api = FixtureApi(), device = MemoryDevice();
      Future<ReadSnapshot<Json>> read(
        String identity, {
        String page = 'diet',
      }) => readSnapshot(
        api: api,
        device: device,
        page: page,
        identity: identity,
        load: () => api.get('/nutrition/days/$identity'),
        decode: object,
        canStore: () => true,
      );
      expect((await read('2026-11-01')).offline, isFalse);
      api.offline = true;
      expect((await read('2026-11-01')).offline, isTrue);
      await expectLater(read('2026-10-31'), throwsA(isA<ApiException>()));
      api.baseUrl = 'http://127.0.0.1:9999';
      await expectLater(read('2026-11-01'), throwsA(isA<ApiException>()));
      api.baseUrl = 'http://10.0.2.2:8787';
      await expectLater(
        readSnapshot<Json>(
          api: api,
          device: device,
          page: 'diet',
          identity: '2026-11-01',
          load: () async => throw ApiException('令牌已过期', status: 401),
          decode: object,
          canStore: () => true,
        ),
        throwsA(isA<ApiException>().having((e) => e.status, 'status', 401)),
      );
      api.close();
    },
  );

  test(
    'an in-flight response cannot repopulate snapshots after privacy erasure',
    () async {
      final api = FixtureApi(),
          device = MemoryDevice(),
          result = Completer<Json>();
      var mayStore = true;
      final request = readSnapshot<Json>(
        api: api,
        device: device,
        page: 'diet',
        identity: 'day',
        load: () => result.future,
        decode: object,
        canStore: () => mayStore,
      );
      mayStore = false;
      result.complete({'private': 'old response'});
      await request;
      expect(device.values, isEmpty);
      api.close();
    },
  );

  testWidgets(
    'cached diet remains scrollable, blocks writes, then returns online',
    (tester) async {
      final app = AppController(FixtureApi(), MemoryDevice());
      final liveApi = app.api as FixtureApi;
      await tester.pumpWidget(host(const DietPage(), app));
      await tester.pumpAndSettle();
      liveApi.offline = true;
      app.refresh();
      await tester.pumpAndSettle();
      expect(find.textContaining('只读缓存'), findsOneWidget);
      await tester.scrollUntilVisible(find.text('确认吃过'), 300);
      await tester.tap(find.text('确认吃过'), warnIfMissed: false);
      await tester.pumpAndSettle();
      expect(liveApi.calls.where((c) => c['method'] == 'PATCH'), isEmpty);
      liveApi.offline = false;
      await tester.tap(find.text('重新连接').first);
      await tester.pumpAndSettle();
      expect(find.textContaining('只读缓存'), findsNothing);
      await tester.scrollUntilVisible(find.text('确认吃过'), 200);
      await tester.tap(find.text('确认吃过'));
      await tester.pumpAndSettle();
      expect(liveApi.meal['status'], 'CONSUMED');
      await tester.pumpWidget(const SizedBox());
      liveApi.close();
    },
  );

  testWidgets(
    'integer form rejects fractional values and saves integral decimals',
    (tester) async {
      Json? saved;
      await tester.pumpWidget(
        MaterialApp(
          home: Scaffold(
            body: Builder(
              builder: (context) => TextButton(
                onPressed: () => editSheet(
                  context,
                  '整数表单',
                  [
                    const Field(
                      'value',
                      '次数',
                      numeric: true,
                      integer: true,
                      required: true,
                      min: 0,
                      max: 1000,
                    ),
                  ],
                  (body) async {
                    saved = body;
                  },
                ),
                child: const Text('编辑'),
              ),
            ),
          ),
        ),
      );
      await tester.tap(find.text('编辑'));
      await tester.pumpAndSettle();
      await tester.enterText(find.byType(TextFormField), '8.5');
      await tester.tap(find.text('保存'));
      await tester.pumpAndSettle();
      expect(saved, isNull);
      expect(find.text('请输入整数'), findsOneWidget);
      await tester.enterText(find.byType(TextFormField), '8.0');
      await tester.tap(find.text('保存'));
      await tester.pumpAndSettle();
      expect(saved!['value'], 8);
      expect(tester.takeException(), isNull);
    },
  );

  testWidgets(
    'strength sheet and timer fit a narrow display with enlarged text',
    (tester) async {
      tester.view.physicalSize = const Size(320, 720);
      tester.view.devicePixelRatio = 1;
      addTearDown(tester.view.resetPhysicalSize);
      addTearDown(tester.view.resetDevicePixelRatio);
      final app = AppController(FixtureApi(), ReminderDevice());
      await tester.pumpWidget(
        host(
          MediaQuery(
            data: const MediaQueryData(
              size: Size(320, 720),
              textScaler: TextScaler.linear(1.3),
            ),
            child: const StrengthEditor(),
          ),
          app,
        ),
      );
      await tester.pumpAndSettle();
      expect(tester.takeException(), isNull);
      await tester.tap(find.text('开始 90s'));
      await tester.pump();
      expect(tester.takeException(), isNull);
      await tester.pumpWidget(const SizedBox());
      app.api.close();
    },
  );

  test(
    'rest clock preserves time across background gaps, pause and extension',
    () {
      var now = DateTime(2026, 11, 1, 12);
      final clock = RestClock(now: () => now);
      clock.start();
      now = now.add(const Duration(milliseconds: 1500));
      expect(clock.seconds, 89);
      clock.pause();
      now = now.add(const Duration(minutes: 2));
      expect(clock.seconds, 89);
      clock.extend();
      expect(clock.remaining, const Duration(milliseconds: 103500));
      clock.resume();
      now = now.add(const Duration(seconds: 100));
      expect(clock.seconds, 4);
      clock.extend();
      expect(clock.remaining, const Duration(milliseconds: 18500));
      now = now.add(const Duration(minutes: 2));
      expect(clock.seconds, 0);
      expect(clock.running, isFalse);
      clock.clear();
      expect(clock.active, isFalse);
      clock.dispose();
    },
  );

  test('macro percentages total 100 without changing source grams', () {
    final grams = [25.0, 25.0, 100 / 9];
    expect(macroPercentages(grams), [34, 33, 33]);
    expect(grams, [25.0, 25.0, 100 / 9]);
    expect(macroPercentages([0, 0, 0]), isNull);
    expect(macroPercentages([0, 10, 0]), [0, 100, 0]);
  });

  testWidgets(
    'rest controls update and cancel platform reminders; denied permission keeps timer usable',
    (tester) async {
      final clock = RestClock(), device = ReminderDevice();
      await tester.pumpWidget(
        MaterialApp(
          home: Scaffold(
            body: RestTimer(clock: clock, device: device),
          ),
        ),
      );
      await tester.tap(find.text('开始 90s'));
      await tester.pump();
      expect(find.textContaining('仅应用内计时'), findsOneWidget);
      expect(device.deadlines.last, clock.deadline!.millisecondsSinceEpoch);
      await tester.tap(find.text('暂停'));
      await tester.pump();
      expect(device.deadlines.last, isNull);
      expect(find.textContaining('已暂停'), findsOneWidget);
      device.granted = true;
      await tester.tap(find.text('+15 秒'));
      await tester.tap(find.text('继续'));
      await tester.pump();
      expect(find.text('后台提醒已启用'), findsOneWidget);
      expect(clock.seconds, greaterThan(90));
      await tester.tap(find.text('跳过'));
      await tester.pump();
      expect(device.deadlines.last, isNull);
      expect(clock.active, isFalse);
      await tester.pumpWidget(const SizedBox());
      expect(device.deadlines.last, isNull);
      clock.dispose();
    },
  );

  testWidgets(
    'diagnosis exposes evidence and generation metadata at large text scale',
    (tester) async {
      await tester.pumpWidget(
        MaterialApp(
          theme: appTheme(),
          home: Scaffold(
            body: MediaQuery(
              data: const MediaQueryData(textScaler: TextScaler.linear(1.6)),
              child: SingleChildScrollView(child: DiagnosisView(report())),
            ),
          ),
        ),
      );
      expect(find.text('置信度未评估'), findsOneWidget);
      await tester.tap(find.text('请复核记录与目标'));
      await tester.pumpAndSettle();
      expect(find.text('2026-10-31 · 净差 kcal：-600.0'), findsOneWidget);
      await tester.ensureVisible(find.text('生成信息'));
      await tester.tap(find.text('生成信息'));
      await tester.pumpAndSettle();
      expect(find.textContaining('输入快照指纹'), findsOneWidget);
      expect(tester.takeException(), isNull);
    },
  );

  testWidgets(
    'changing period while diagnosis runs never shows the old result',
    (tester) async {
      final app = AppController(DelayedDiagnosisApi(), MemoryDevice());
      final liveApi = app.api as DelayedDiagnosisApi;
      await tester.pumpWidget(host(const AnalyticsPage(), app));
      await tester.pumpAndSettle();
      await tester.scrollUntilVisible(find.text('生成本期诊断'), 400);
      await tester.tap(find.text('生成本期诊断'));
      await tester.pump();
      await tester.scrollUntilVisible(find.text('日'), -400);
      await tester.tap(find.text('日'));
      await tester.pumpAndSettle();
      liveApi.result.complete(report());
      await tester.pumpAndSettle();
      await tester.scrollUntilVisible(find.text('生成本期诊断'), 400);
      expect(find.text('可追溯的观察'), findsNothing);
      await tester.pumpWidget(const SizedBox());
      liveApi.close();
    },
  );

  testWidgets('diet displays over-target macros without clamping percentages', (
    tester,
  ) async {
    final app = AppController(MacroApi(), MemoryDevice());
    await tester.pumpWidget(host(const DietPage(), app));
    await tester.pumpAndSettle();
    expect(find.text('125%'), findsOneWidget);
    final remaining = tester.widget<Text>(find.text('剩余 -60.0g'));
    expect(remaining.style!.color, P.red);
    expect(find.text('剩余 0.0g'), findsOneWidget);
    await tester.pumpWidget(const SizedBox());
    app.api.close();
  });

  testWidgets(
    'offline news hides expired cache and hides the module with no cache',
    (tester) async {
      final api = FixtureApi()..offline = true, device = MemoryDevice();
      final app = AppController(api, device);
      final cacheKey = 'articles:${api.baseUrl}';
      await device.write(
        cacheKey,
        jsonEncode({
          'saved_at': '2026-11-01',
          'items': [
            {
              'title': '过期资讯',
              'source': 'Demo',
              'cover_url': '',
              'expires_at': '2020-01-01T00:00:00Z',
            },
            {
              'title': '有效资讯',
              'source': 'Demo',
              'cover_url': '',
              'expires_at': '2099-01-01T00:00:00Z',
            },
          ],
        }),
      );
      await tester.pumpWidget(host(const ArticleFeed(), app));
      await tester.pumpAndSettle();
      expect(find.text('有效资讯'), findsOneWidget);
      expect(find.text('过期资讯'), findsNothing);
      await device.write(cacheKey, null);
      app.refresh();
      await tester.pumpAndSettle();
      expect(find.text('每日健康资讯'), findsNothing);
      expect(find.text('重新连接'), findsNothing);
      await tester.pumpWidget(const SizedBox());
      api.close();
    },
  );
}
