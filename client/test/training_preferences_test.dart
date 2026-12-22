import 'dart:convert';
import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:nutripulse/core/api.dart';
import 'package:nutripulse/core/app_scope.dart';
import 'package:nutripulse/core/data.dart';
import 'package:nutripulse/features/profile/profile_page.dart';
import 'package:nutripulse/features/fitness/fitness_page.dart';
import 'package:nutripulse/features/fitness/training_context.dart';
import 'package:nutripulse/ui/design.dart';
import 'app_test.dart' show MemoryDevice;
import 'profile_conflict_test.dart' show ProfileApi;

Widget host(ProfileApi api, {bool enlarged = false, bool plan = false}) =>
    AppScope(
      controller: AppController(api, MemoryDevice()),
      child: MaterialApp(
        theme: appTheme(),
        builder: (context, child) => MediaQuery(
          data: MediaQuery.of(
            context,
          ).copyWith(textScaler: TextScaler.linear(enlarged ? 1.5 : 1)),
          child: child!,
        ),
        home: Builder(
          builder: (context) => Scaffold(
            body: TextButton(
              onPressed: () => plan
                  ? planSheet(context, {
                      'id': 'PLAN-01',
                      'name': '合成计划',
                      'days': [],
                      'profile_match': {
                        'notice': '仅配置核对',
                        'required_equipment': [],
                        'reasons': [],
                        'notes': [],
                        'training_version': '1:1',
                      },
                    })
                  : runTask(
                      context,
                      () => trainingSheet(context, api.copy().obj('training')),
                    ),
              child: Text(plan ? '打开计划' : '打开训练设置'),
            ),
          ),
        ),
      ),
    );

Future<void> tap(WidgetTester tester, String text) async {
  final finder = find.text(text).last;
  await tester.ensureVisible(finder);
  await tester.pumpAndSettle();
  await tester.tap(finder);
  await tester.pumpAndSettle();
}

Future<void> enter(WidgetTester tester, String label, String text) async {
  final finder = find.widgetWithText(TextFormField, label);
  await tester.ensureVisible(finder);
  await tester.pumpAndSettle();
  await tester.enterText(finder, text);
  await tester.pumpAndSettle();
}

Future<void> choose(WidgetTester tester, String label, String value) async {
  final finder = find.widgetWithText(DropdownButtonFormField<String>, label);
  await tester.ensureVisible(finder);
  await tester.pumpAndSettle();
  await tester.tap(finder);
  await tester.pumpAndSettle();
  await tester.tap(find.text(value).last);
  await tester.pumpAndSettle();
}

Future<void> open(
  WidgetTester tester,
  ProfileApi api, {
  bool enlarged = false,
  bool plan = false,
}) async {
  await tester.pumpWidget(host(api, enlarged: enlarged, plan: plan));
  await tester.pumpAndSettle();
  await tap(tester, plan ? '打开计划' : '打开训练设置');
}

const painLabel = '伤痛提示（仅提醒，可留空）',
    likesLabel = '喜欢的动作（准确名称，逗号分隔）',
    avoidsLabel = '排斥的动作（准确名称，逗号分隔）';

Json contextSnapshot(String note) => {
  'version': '1:2',
  'goal_label': '力量提升',
  'notice': '只作提醒，不代表医学适用性',
  'notes': [note],
  'values': {
    'equipment_confirmed': true,
    'equipment': ['哑铃'],
    'days_per_week': 4,
    'session_minutes': 60,
    'liked_exercises': ['卧推'],
    'avoided_exercises': ['深蹲'],
  },
};
Widget snapshotHost(Json plan, {bool enlarged = false}) => MaterialApp(
  theme: appTheme(),
  home: Scaffold(
    body: MediaQuery(
      data: MediaQueryData(
        size: const Size(320, 1000),
        textScaler: TextScaler.linear(enlarged ? 1.5 : 1),
      ),
      child: SingleChildScrollView(
        child: Padding(
          padding: const EdgeInsets.all(20),
          child: TrainingSnapshot(plan: plan),
        ),
      ),
    ),
  ),
);

class EnrollmentApi extends ProfileApi {
  final calls = <Json>[];
  bool failOnce = true, stopped = false;
  @override
  Future<Json> post(String path, [Json? data, String? key]) async {
    if (!path.endsWith('/enroll')) return super.post(path, data, key);
    calls.add({'key': key, 'body': jsonDecode(jsonEncode(data))});
    if (failOnce) {
      failOnce = false;
      throw ApiException('启用结果未知，请查看当前计划');
    }
    return {'id': 'same-enrollment', 'status': stopped ? 'STOPPED' : 'ACTIVE'};
  }
}

void main() {
  testWidgets(
    'independent goal reminders and literal preferences save without touching the nutrition stage',
    (tester) async {
      final api = ProfileApi();
      final originalGoal = jsonEncode(api.state['goal']);
      await open(tester, api);
      await choose(tester, '独立训练目标', '力量提升');
      await choose(tester, '器械可用性', '已确认所列器械');
      await enter(tester, painLabel, '仅本人自填提醒');
      await enter(tester, likesLabel, '卧推，划船');
      await enter(tester, avoidsLabel, '深蹲');
      await tap(tester, '保存');
      final body = api.writes.single['data'] as Json;
      expect(body['goal_type'], 'strength');
      expect(body['equipment_confirmed'], true);
      expect(body['liked_exercises'], ['卧推', '划船']);
      expect(body['avoided_exercises'], ['深蹲']);
      expect(body['pain_notes'], '仅本人自填提醒');
      expect(jsonEncode(api.state['goal']), originalGoal);
      await tester.pumpWidget(const SizedBox());
      api.close();
    },
  );

  testWidgets(
    'an unset training goal and unconfirmed equipment remain explicit until saved',
    (tester) async {
      final api = ProfileApi();
      await open(tester, api);
      expect(find.text('未设置'), findsOneWidget);
      expect(find.text('尚未确认'), findsOneWidget);
      await tap(tester, '保存');
      expect((api.writes.single['data'] as Json)['goal_type'], isNull);
      expect((api.writes.single['data'] as Json)['equipment_confirmed'], false);
      await tester.pumpWidget(const SizedBox());
      api.close();
    },
  );

  testWidgets(
    'stale training notes stay in the draft until a confirmed reload replaces all new fields',
    (tester) async {
      final api = ProfileApi();
      await open(tester, api);
      await enter(tester, painLabel, '未保存提示');
      api.training.addAll({
        'version': '1:2',
        'goal_type': 'recovery',
        'pain_notes': '另一端最新提示',
        'equipment_confirmed': true,
        'liked_exercises': ['划船'],
        'avoided_exercises': ['深蹲'],
      });
      await tap(tester, '保存');
      expect(
        tester
            .widget<TextFormField>(
              find.widgetWithText(TextFormField, painLabel),
            )
            .controller!
            .text,
        '未保存提示',
      );
      await tap(tester, '重新读取并替换表单');
      await tap(tester, '取消');
      expect(
        tester
            .widget<TextFormField>(
              find.widgetWithText(TextFormField, painLabel),
            )
            .controller!
            .text,
        '未保存提示',
      );
      await tap(tester, '重新读取并替换表单');
      await tap(tester, '确认');
      await tap(tester, '保存');
      final body = api.writes.last['data'] as Json;
      expect(body['version'], '1:2');
      expect(body['pain_notes'], '另一端最新提示');
      expect(body['goal_type'], 'recovery');
      expect(body['liked_exercises'], ['划船']);
      expect(body['avoided_exercises'], ['深蹲']);
      await tester.pumpWidget(const SizedBox());
      api.close();
    },
  );

  testWidgets(
    'malformed equipment confirmation is shown as an error instead of guessed false',
    (tester) async {
      final api = ProfileApi();
      api.training['equipment_confirmed'] = 'false';
      await open(tester, api);
      expect(find.textContaining('训练偏好响应无效'), findsWidgets);
      expect(find.text('保存'), findsNothing);
      expect(api.writes, isEmpty);
      await tester.pumpWidget(const SizedBox());
      api.close();
    },
  );

  testWidgets('expanded training form fits a narrow enlarged layout', (
    tester,
  ) async {
    tester.view.physicalSize = const Size(320, 1000);
    tester.view.devicePixelRatio = 1;
    addTearDown(tester.view.resetPhysicalSize);
    addTearDown(tester.view.resetDevicePixelRatio);
    final api = ProfileApi();
    await open(tester, api, enlarged: true);
    await enter(tester, painLabel, '合成提示');
    await enter(tester, likesLabel, '卧推');
    expect(tester.takeException(), isNull);
    await tap(tester, '保存');
    expect(tester.takeException(), isNull);
    await tester.pumpWidget(const SizedBox());
    api.close();
  });

  testWidgets(
    'enrollment snapshot displays the old note separately from current reminders',
    (tester) async {
      final plan = {
        'training_snapshot': contextSnapshot('启用时提醒'),
        'current_training_context': contextSnapshot('当前提醒'),
      };
      validateActiveTraining(plan);
      await tester.pumpWidget(snapshotHost(plan));
      await tap(tester, '启用时的训练配置');
      expect(find.text('当时自填提醒：启用时提醒'), findsOneWidget);
      expect(find.textContaining('当前提醒'), findsNothing);
    },
  );
  testWidgets(
    'missing and erased snapshots are explicit instead of borrowed current values',
    (tester) async {
      await tester.pumpWidget(snapshotHost({}));
      await tap(tester, '启用时的训练配置');
      expect(find.textContaining('不能使用当前值补齐'), findsOneWidget);
      await tester.pumpWidget(const SizedBox());
      await tester.pumpWidget(
        snapshotHost({'training_snapshot_cleared_at': '2026-11-02T01:00:00Z'}),
      );
      await tap(tester, '启用时的训练配置');
      expect(find.textContaining('已随档案清空删除'), findsOneWidget);
      expect(find.textContaining('当时自填提醒'), findsNothing);
    },
  );
  testWidgets('training snapshot details fit a narrow enlarged layout', (
    tester,
  ) async {
    tester.view.physicalSize = const Size(320, 1000);
    tester.view.devicePixelRatio = 1;
    addTearDown(tester.view.resetPhysicalSize);
    addTearDown(tester.view.resetDevicePixelRatio);
    await tester.pumpWidget(
      snapshotHost({
        'training_snapshot': contextSnapshot('这是合成提示'),
      }, enlarged: true),
    );
    await tap(tester, '启用时的训练配置');
    expect(tester.takeException(), isNull);
  });
  test(
    'invalid plan matching and context payloads are rejected at the response boundary',
    () {
      expect(
        () => validateTrainingPlan({
          'profile_match': {'matches': 'true'},
        }),
        throwsA(isA<ApiException>()),
      );
      expect(
        () => validateTrainingContext({'version': '1:1', 'notes': 'bad'}),
        throwsA(isA<ApiException>()),
      );
    },
  );

  testWidgets(
    'uncertain enrollment retries reuse the frozen body and request key',
    (tester) async {
      final api = EnrollmentApi();
      await open(tester, api, plan: true);
      await tap(tester, '选择此计划并开始跟练');
      await tap(tester, '确认');
      expect(api.calls.length, 1);
      expect(find.textContaining('启用结果未知'), findsWidgets);
      await tap(tester, '选择此计划并开始跟练');
      await tap(tester, '确认');
      expect(api.calls.length, 2);
      expect(api.calls[0], api.calls[1]);
      expect(api.calls.first['body']['training_version'], '1:1');
      await tester.pumpWidget(const SizedBox());
      api.close();
    },
  );
  testWidgets(
    'an idempotent response for a stopped plan does not claim activation',
    (tester) async {
      final api = EnrollmentApi()
        ..failOnce = false
        ..stopped = true;
      await open(tester, api, plan: true);
      await tap(tester, '选择此计划并开始跟练');
      await tap(tester, '确认');
      expect(find.textContaining('该计划现已停止'), findsWidgets);
      expect(api.calls.length, 1);
      expect(find.text('选择此计划并开始跟练'), findsOneWidget);
      await tester.pumpWidget(const SizedBox());
      api.close();
    },
  );
}
