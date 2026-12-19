import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:nutripulse/core/app_scope.dart';
import 'package:nutripulse/features/profile/profile_page.dart';
import 'package:nutripulse/ui/design.dart';
import 'package:nutripulse/ui/forms.dart' show EditorSheet;
import 'app_test.dart' show MemoryDevice;
import 'profile_conflict_test.dart' show ProfileApi, click, host;

const stepsLabel = '日常平均步数（自填，步/日）';
const occupationLabel = '职业活动（可不填）';

Future<void> open(WidgetTester tester, ProfileApi api) async {
  final app = AppController(api, MemoryDevice());
  await tester.pumpWidget(
    host(app, (context) => editProfile(context, api.copy())),
  );
  await tester.tap(find.text('打开设置'));
  await tester.pumpAndSettle();
}

Future<void> steps(WidgetTester tester, String text) async {
  final field = find.widgetWithText(TextFormField, stepsLabel);
  await tester.ensureVisible(field);
  await tester.enterText(field, text);
  await tester.pumpAndSettle();
}

Future<void> occupation(WidgetTester tester, String label) async {
  final field = find.widgetWithText(
    DropdownButtonFormField<String>,
    occupationLabel,
  );
  await tester.ensureVisible(field);
  await tester.tap(field);
  await tester.pumpAndSettle();
  await tester.tap(find.text(label).last);
  await tester.pumpAndSettle();
}

void main() {
  testWidgets(
    'missing occupation and steps remain explicit unknowns when saving other details',
    (tester) async {
      final api = ProfileApi();
      await open(tester, api);
      expect(find.text('未填写或不确定'), findsOneWidget);
      expect(
        tester
            .widget<TextFormField>(
              find.widgetWithText(TextFormField, stepsLabel),
            )
            .controller!
            .text,
        isEmpty,
      );
      await click(tester, '保存');
      expect(api.writes.single['data']['occupation_activity'], isNull);
      expect(api.writes.single['data']['average_steps_per_day'], isNull);
      expect(api.writes.single['data']['version'], '1:1');
      await tester.pumpWidget(const SizedBox());
      api.close();
    },
  );

  testWidgets(
    'self reported zero and an occupation are sent without conversion to device data',
    (tester) async {
      final api = ProfileApi();
      await open(tester, api);
      await occupation(tester, '主要站立');
      await steps(tester, '0.0');
      await click(tester, '保存');
      final body = api.writes.single['data'];
      expect(body['occupation_activity'], 'standing');
      expect(body['average_steps_per_day'], 0);
      expect(body['average_steps_per_day'], isA<int>());
      expect(body.containsKey('activity_factor_override'), isFalse);
      expect(body.containsKey('steps'), isFalse);
      await tester.pumpWidget(const SizedBox());
      api.close();
    },
  );

  testWidgets(
    'fractional steps are rejected and conflicts preserve context until a confirmed reload',
    (tester) async {
      final api = ProfileApi();
      await open(tester, api);
      await occupation(tester, '主要坐着');
      await steps(tester, '8.5');
      await click(tester, '保存');
      expect(api.writes, isEmpty);
      expect(find.text('请输入整数'), findsOneWidget);
      await steps(tester, '8000');
      api.profile.addAll({
        'occupation_activity': 'walking',
        'average_steps_per_day': 12000,
        'version': '1:2',
      });
      await click(tester, '保存');
      expect(
        tester
            .widget<TextFormField>(
              find.widgetWithText(TextFormField, stepsLabel),
            )
            .controller!
            .text,
        '8000',
      );
      await click(tester, '重新读取并替换表单');
      await tester.tap(find.text('取消'));
      await tester.pumpAndSettle();
      expect(
        tester
            .widget<TextFormField>(
              find.widgetWithText(TextFormField, stepsLabel),
            )
            .controller!
            .text,
        '8000',
      );
      await click(tester, '重新读取并替换表单');
      await tester.tap(find.text('确认'));
      await tester.pumpAndSettle();
      expect(
        tester
            .widget<TextFormField>(
              find.widgetWithText(TextFormField, stepsLabel),
            )
            .controller!
            .text,
        '12000',
      );
      expect(find.text('经常走动'), findsOneWidget);
      await click(tester, '保存');
      expect(api.writes.last['data']['version'], '1:2');
      expect(api.writes.last['data']['average_steps_per_day'], 12000);
      expect(api.writes.last['data']['occupation_activity'], 'walking');
      await tester.pumpWidget(const SizedBox());
      api.close();
    },
  );

  testWidgets(
    'the profile distinguishes unknown context from self reported zero',
    (tester) async {
      final api = ProfileApi(), app = AppController(api, MemoryDevice());
      Widget page() => AppScope(
        controller: app,
        child: MaterialApp(
          theme: appTheme(),
          home: const Scaffold(body: ProfilePage()),
        ),
      );
      await tester.pumpWidget(page());
      await tester.pumpAndSettle();
      expect(find.textContaining('日常平均步数 未知（自填）'), findsOneWidget);
      expect(find.textContaining('活动画像来源未核实'), findsOneWidget);
      api.profile.addAll({
        'occupation_activity': 'mixed',
        'average_steps_per_day': 0,
        'activity_profile_source': 'user_reported',
        'activity_profile_updated_at': '2026-11-02T08:00:00Z',
        'activity_profile_version': '1:1',
      });
      app.refresh();
      await tester.pumpAndSettle();
      expect(find.textContaining('日常平均步数 0（自填）'), findsOneWidget);
      expect(find.textContaining('并非设备验证'), findsOneWidget);
      await tester.pumpWidget(const SizedBox());
      api.close();
    },
  );

  testWidgets(
    'invalid server context is displayed as an error before opening an editor',
    (tester) async {
      final api = ProfileApi()..profile['average_steps_per_day'] = 8.5;
      final app = AppController(api, MemoryDevice());
      await tester.pumpWidget(
        AppScope(
          controller: app,
          child: MaterialApp(
            theme: appTheme(),
            home: const Scaffold(body: ProfilePage()),
          ),
        ),
      );
      await tester.pumpAndSettle();
      await tester.tap(find.text('编辑').first);
      await tester.pumpAndSettle();
      expect(find.byType(EditorSheet), findsNothing);
      expect(find.textContaining('活动画像响应无效'), findsOneWidget);
      expect(api.writes, isEmpty);
      await tester.pumpWidget(const SizedBox());
      api.close();
    },
  );

  testWidgets(
    'activity fields and explanations remain usable on a narrow enlarged display',
    (tester) async {
      tester.view.physicalSize = const Size(320, 800);
      tester.view.devicePixelRatio = 1;
      addTearDown(tester.view.resetPhysicalSize);
      addTearDown(tester.view.resetDevicePixelRatio);
      final api = ProfileApi(), app = AppController(api, MemoryDevice());
      await tester.pumpWidget(
        AppScope(
          controller: app,
          child: MaterialApp(
            theme: appTheme(),
            builder: (context, child) => MediaQuery(
              data: MediaQuery.of(
                context,
              ).copyWith(textScaler: const TextScaler.linear(1.4)),
              child: child!,
            ),
            home: Builder(
              builder: (context) => Scaffold(
                body: TextButton(
                  onPressed: () => editProfile(context, api.copy()),
                  child: const Text('打开'),
                ),
              ),
            ),
          ),
        ),
      );
      await tester.tap(find.text('打开'));
      await tester.pumpAndSettle();
      await occupation(tester, '较多体力活动');
      await steps(tester, '10000');
      await click(tester, '保存');
      expect(api.writes.single['data']['average_steps_per_day'], 10000);
      expect(tester.takeException(), isNull);
      await tester.pumpWidget(const SizedBox());
      api.close();
    },
  );
}
