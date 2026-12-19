import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:nutripulse/core/app_scope.dart';
import 'package:nutripulse/core/data.dart';
import 'package:nutripulse/features/profile/goal_page.dart';
import 'package:nutripulse/ui/design.dart';
import 'app_test.dart' show MemoryDevice;
import 'profile_conflict_test.dart' show ProfileApi;

class InvalidGoalApi extends ProfileApi {
  @override
  Future<Json> post(String path, [Json? data, String? key]) async {
    final result = await super.post(path, data, key);
    if (path.endsWith('/preview')) result['warnings'] = 'not-a-list';
    return result;
  }
}

Widget host(AppController app, {String? initialType, bool enlarged = false}) =>
    AppScope(
      controller: app,
      child: MaterialApp(
        theme: appTheme(),
        home: enlarged
            ? MediaQuery(
                data: const MediaQueryData(
                  size: Size(320, 800),
                  textScaler: TextScaler.linear(1.4),
                ),
                child: GoalPage(initialGoalType: initialType),
              )
            : GoalPage(initialGoalType: initialType),
      ),
    );

Finder field(String label) => find.widgetWithText(TextFormField, label);
Future<void> enter(WidgetTester tester, String label, String text) async {
  final finder = field(label);
  await tester.ensureVisible(finder);
  await tester.enterText(finder, text);
  await tester.pumpAndSettle();
}

Future<void> preview(WidgetTester tester) async {
  final button = find.text('预览阶段目标');
  await tester.ensureVisible(button);
  await tester.tap(button);
  await tester.pumpAndSettle();
}

const weightLabel = '目标体重 kg（可不填）';
const dateLabel = '目标日期（可不填）';
const adjustmentLabel = '热量调整 kcal/日（留空用阶段默认）';

void main() {
  testWidgets(
    'current details including an explicit zero load without invented defaults',
    (tester) async {
      final api = ProfileApi();
      api.state['goal'] = {
        'goal_type': 'fat_loss',
        'target_weight_kg': 66.75,
        'target_date': '2030-06-15',
        'calorie_adjustment_override': 0,
      };
      await tester.pumpWidget(host(AppController(api, MemoryDevice())));
      await tester.pumpAndSettle();
      expect(
        tester.widget<TextFormField>(field(weightLabel)).controller!.text,
        '66.75',
      );
      expect(
        tester.widget<TextFormField>(field(dateLabel)).controller!.text,
        '2030-06-15',
      );
      expect(
        tester.widget<TextFormField>(field(adjustmentLabel)).controller!.text,
        '0',
      );
      expect(api.goalPreviews, 0);
      await tester.pumpWidget(const SizedBox());
      api.close();
    },
  );

  testWidgets(
    'cancelling preserves the form and confirmation sends exactly the reviewed details',
    (tester) async {
      final api = ProfileApi(), app = AppController(api, MemoryDevice());
      await tester.pumpWidget(host(app, initialType: 'fat_loss'));
      await tester.pumpAndSettle();
      await enter(tester, weightLabel, '66.75');
      await enter(tester, dateLabel, '2030-06-15');
      await enter(tester, adjustmentLabel, '-321.25');
      await preview(tester);
      expect(find.textContaining('手工热量调整 -321.25'), findsOneWidget);
      await tester.tap(find.text('取消'));
      await tester.pumpAndSettle();
      expect(api.goalRequests, isEmpty);
      expect(
        tester.widget<TextFormField>(field(dateLabel)).controller!.text,
        '2030-06-15',
      );
      await preview(tester);
      await tester.tap(find.text('确认采用'));
      await tester.pumpAndSettle();
      expect(api.goalRequests.single, {
        ...api.goalPreviewBodies.last,
        'preview_fingerprint': List.filled(64, '1').join(),
      });
      expect(api.goalRequests.single['target_weight_kg'], 66.75);
      expect(api.goalRequests.single['calorie_adjustment_override'], -321.25);
      expect(app.revision, 1);
      await tester.pumpWidget(const SizedBox());
      api.close();
    },
  );

  testWidgets(
    'clearing optional details explicitly requests automatic adjustment and no deadline',
    (tester) async {
      final api = ProfileApi();
      api.state['goal'] = {
        'goal_type': 'maintenance',
        'target_weight_kg': 70,
        'target_date': '2030-06-15',
        'calorie_adjustment_override': 125.5,
      };
      await tester.pumpWidget(host(AppController(api, MemoryDevice())));
      await tester.pumpAndSettle();
      await enter(tester, weightLabel, '');
      await enter(tester, dateLabel, '');
      await enter(tester, adjustmentLabel, '');
      await preview(tester);
      expect(api.goalPreviewBodies.single, {
        'goal_type': 'maintenance',
        'target_weight_kg': null,
        'target_date': null,
        'calorie_adjustment_override': null,
      });
      expect(find.textContaining('默认热量调整 0'), findsOneWidget);
      await tester.tap(find.text('取消'));
      await tester.pumpAndSettle();
      expect(api.goalRequests, isEmpty);
      await tester.pumpWidget(const SizedBox());
      api.close();
    },
  );

  testWidgets('invalid date and numeric values never request a preview', (
    tester,
  ) async {
    final api = ProfileApi();
    await tester.pumpWidget(
      host(AppController(api, MemoryDevice()), initialType: 'fat_loss'),
    );
    await tester.pumpAndSettle();
    await enter(tester, dateLabel, '2026-02-30');
    await preview(tester);
    expect(api.goalPreviews, 0);
    await enter(tester, dateLabel, '2030-06-15');
    await enter(tester, weightLabel, '24');
    await preview(tester);
    expect(api.goalPreviews, 0);
    await enter(tester, weightLabel, '65');
    await enter(tester, adjustmentLabel, 'NaN');
    await preview(tester);
    expect(api.goalPreviews, 0);
    expect(api.goalRequests, isEmpty);
    await tester.pumpWidget(const SizedBox());
    api.close();
  });

  testWidgets(
    'a different stage starts with visible empty options and malformed previews cannot be adopted',
    (tester) async {
      final api = InvalidGoalApi();
      api.state['goal'] = {
        'goal_type': 'fat_loss',
        'target_weight_kg': 65,
        'target_date': '2030-06-15',
        'calorie_adjustment_override': -400,
      };
      await tester.pumpWidget(
        host(AppController(api, MemoryDevice()), initialType: 'muscle_gain'),
      );
      await tester.pumpAndSettle();
      expect(
        tester.widget<TextFormField>(field(adjustmentLabel)).controller!.text,
        isEmpty,
      );
      await preview(tester);
      expect(api.goalPreviewBodies.single['goal_type'], 'muscle_gain');
      expect(
        api.goalPreviewBodies.single['calorie_adjustment_override'],
        isNull,
      );
      expect(find.byType(AlertDialog), findsNothing);
      expect(find.textContaining('目标预览响应无效'), findsOneWidget);
      expect(api.goalRequests, isEmpty);
      await tester.pumpWidget(const SizedBox());
      api.close();
    },
  );

  testWidgets('goal form and confirmation fit a narrow enlarged display', (
    tester,
  ) async {
    tester.view.physicalSize = const Size(320, 800);
    tester.view.devicePixelRatio = 1;
    addTearDown(tester.view.resetPhysicalSize);
    addTearDown(tester.view.resetDevicePixelRatio);
    final api = ProfileApi();
    await tester.pumpWidget(
      host(
        AppController(api, MemoryDevice()),
        initialType: 'fat_loss',
        enlarged: true,
      ),
    );
    await tester.pumpAndSettle();
    await enter(tester, dateLabel, '2030-06-15');
    await preview(tester);
    expect(find.byType(AlertDialog), findsOneWidget);
    expect(tester.takeException(), isNull);
    await tester.tap(find.text('取消'));
    await tester.pumpAndSettle();
    expect(api.goalRequests, isEmpty);
    await tester.pumpWidget(const SizedBox());
    api.close();
  });
}
