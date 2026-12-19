import 'dart:convert';
import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:nutripulse/core/api.dart';
import 'package:nutripulse/core/app_scope.dart';
import 'package:nutripulse/core/data.dart';
import 'package:nutripulse/features/profile/profile_page.dart';
import 'package:nutripulse/features/profile/goal_page.dart';
import 'package:nutripulse/ui/design.dart';
import 'app_test.dart' show MemoryDevice;

class ProfileApi extends ApiClient {
  final Json state = {
    'avatar': {
      'version': '1:0',
      'has_image': false,
      'image_base64': null,
      'image_sha256': null,
      'mime_type': null,
      'width': null,
      'height': null,
      'updated_at': null,
    },
    'height_review_rule': {
      'rule_version': 'height-entry-review-v1',
      'difference_cm': 5,
      'notice': '身高改动达 5 cm 请核对，不是医学异常阈值。',
    },
    'profile': <String, dynamic>{
      'display_name': '初始昵称',
      'timezone': 'Asia/Shanghai',
      'birth_date': '1998-01-01',
      'formula_sex': null,
      'height_cm': 175,
      'activity_level': 'light',
      'occupation_activity': null,
      'average_steps_per_day': null,
      'activity_profile_source': null,
      'activity_profile_updated_at': null,
      'activity_profile_version': '1:0',
      'profile_version': 1,
      'version': '1:1',
    },
    'measurement': null,
    'goal': null,
    'target': null,
    'allergies': [],
    'restrictions': [],
    'preferences': [
      {'category': 'flavor', 'value_code': '清淡', 'weight': .5},
    ],
    'preferences_version': '1:1',
    'dining': <String, dynamic>{
      'flavors': [],
      'preferred_scenario': 'self_cook',
      'max_cost_cny': null,
      'max_cook_minutes': null,
    },
    'training': <String, dynamic>{
      'version': '1:1',
      'level': 'beginner',
      'days_per_week': 3,
      'session_minutes': 45,
      'active_kcal_goal': 300,
      'equipment': [],
      'limitations': [],
      'goal_type': null,
      'equipment_confirmed': false,
      'pain_notes': null,
      'liked_exercises': [],
      'avoided_exercises': [],
    },
  };
  final writes = <Json>[];
  final goalPreviewBodies = <Json>[], goalRequests = <Json>[];
  int goalRevision = 1, goalPreviews = 0, goalsWritten = 0;
  Json get profile => state['profile'] as Json;
  Json get training => state['training'] as Json;
  Json copy() => object(jsonDecode(jsonEncode(state)));
  String next(String version) => '1:${int.parse(version.split(':').last) + 1}';
  String fingerprint() =>
      List.filled(64, goalRevision.toRadixString(16)).join();

  @override
  Future<Json> get(String path) async {
    if (path == '/training-profile/catalog') {
      return {
        'goals': {
          'maintenance': '一般体能/维持',
          'fat_loss': '减脂体能',
          'muscle_gain': '增肌',
          'strength': '力量提升',
          'recovery': '停训后回归',
        },
        'equipment': ['哑铃', '杠铃', '训练凳', '弹力带'],
        'exercises': ['深蹲', '卧推', '划船', '墙面俯卧撑'],
      };
    }
    return copy();
  }

  @override
  Future<Json> put(String path, Json data) async {
    writes.add({
      'path': path,
      'data': {...data},
    });
    final version = switch (path) {
      '/profile' => profile['version'],
      '/training-profile' => training['version'],
      '/preferences' => state['preferences_version'],
      _ => throw StateError('unexpected path $path'),
    };
    if (data['version'] != version) {
      throw ApiException('设置已在其他位置变化', code: 'VERSION_CONFLICT', status: 409);
    }
    final values = {...data}
      ..remove('version')
      ..remove('height_reviewed');
    switch (path) {
      case '/profile':
        profile.addAll({...values, 'version': next(version as String)});
      case '/training-profile':
        training.addAll({...values, 'version': next(version as String)});
      case '/preferences':
        state.addAll({
          ...values,
          'preferences_version': next(version as String),
        });
    }
    return copy();
  }

  @override
  Future<Json> post(String path, [Json? data, String? key]) async {
    if (path == '/goals/preview') {
      goalPreviews++;
      goalPreviewBodies.add({...data!});
      final manual = data['calorie_adjustment_override'];
      return {
        for (final key in [
          'goal_type',
          'target_weight_kg',
          'target_date',
          'calorie_adjustment_override',
        ])
          key: data[key],
        'can_activate': true,
        'ready': true,
        'missing_fields': <String>[],
        'warnings': <String>[],
        'inputs': {
          'calorie_adjustment_kcal':
              manual ??
              {
                'fat_loss': -400,
                'muscle_gain': 250,
                'maintenance': 0,
                'recovery': 0,
              }[data['goal_type']],
          'custom_calorie_adjustment': manual != null,
          'tdee_method': 'activity',
        },
        'current_target': {'kcal': 2000},
        'proposed_target': {
          'target_kcal': 2000 + goalRevision * 100,
          'carb_g': 250,
          'protein_g': 100,
          'fat_g': 60,
          'bmr_kcal': 1600,
          'tdee_kcal': 2200,
          'fiber_g': 25,
          'water_ml': 2400,
          'allocation_basis': 'automatic',
          'automatic_floor_applied': false,
        },
        'input_fingerprint': fingerprint(),
      };
    }
    goalRequests.add({...data!});
    if (data['preview_fingerprint'] != fingerprint()) {
      throw ApiException('测量已变化，请重新预览', code: 'VERSION_CONFLICT', status: 409);
    }
    goalsWritten++;
    state['goal'] = {...data}..remove('preview_fingerprint');
    goalRevision++;
    return copy();
  }
}

Widget host(AppController app, Future<void> Function(BuildContext) open) =>
    AppScope(
      controller: app,
      child: MaterialApp(
        theme: appTheme(),
        home: Builder(
          builder: (context) => Scaffold(
            body: TextButton(
              onPressed: () => open(context),
              child: const Text('打开设置'),
            ),
          ),
        ),
      ),
    );

Future<void> click(WidgetTester tester, String label) async {
  await tester.scrollUntilVisible(
    find.text(label).last,
    250,
    scrollable: find.byType(Scrollable).first,
  );
  await tester.pumpAndSettle();
  await tester.tap(find.text(label).last);
  await tester.pumpAndSettle();
}

void main() {
  testWidgets('saving a profile does not silently choose a formula sex', (
    tester,
  ) async {
    final actual = ProfileApi();
    final app = AppController(actual, MemoryDevice());
    final original = actual.copy();
    await tester.pumpWidget(
      host(app, (context) => editProfile(context, original)),
    );
    await tester.tap(find.text('打开设置'));
    await tester.pumpAndSettle();
    expect(find.text('暂不选择'), findsOneWidget);
    await tester.enterText(find.widgetWithText(TextFormField, '昵称'), '只改昵称');
    await click(tester, '保存');
    expect(actual.profile['formula_sex'], isNull);
    expect(actual.writes.single['data']['version'], '1:1');
    await tester.pumpWidget(const SizedBox());
    actual.close();
  });

  testWidgets(
    'profile conflict keeps input until confirmed reload and saves its new version',
    (tester) async {
      final api = ProfileApi();
      final app = AppController(api, MemoryDevice());
      final original = api.copy();
      await tester.pumpWidget(
        host(app, (context) => editProfile(context, original)),
      );
      await tester.tap(find.text('打开设置'));
      await tester.pumpAndSettle();
      await tester.enterText(find.widgetWithText(TextFormField, '昵称'), '未保存昵称');
      api.profile.addAll({'display_name': '另一端的昵称', 'version': '1:2'});
      await click(tester, '保存');
      expect(find.text('未保存昵称'), findsOneWidget);
      await click(tester, '重新读取并替换表单');
      await tester.tap(find.text('取消'));
      await tester.pumpAndSettle();
      expect(find.text('未保存昵称'), findsOneWidget);
      expect(api.writes.length, 1);
      await click(tester, '重新读取并替换表单');
      await tester.tap(find.text('确认'));
      await tester.pumpAndSettle();
      expect(find.text('另一端的昵称'), findsOneWidget);
      await click(tester, '保存');
      expect(api.writes.last['data']['version'], '1:2');
      await tester.pumpWidget(const SizedBox());
      api.close();
    },
  );

  testWidgets(
    'training reload displays and submits the new schedule without default replacement',
    (tester) async {
      final api = ProfileApi();
      final app = AppController(api, MemoryDevice());
      final original = api.copy().obj('training');
      await tester.pumpWidget(
        host(app, (context) => trainingSheet(context, original)),
      );
      await tester.tap(find.text('打开设置'));
      await tester.pumpAndSettle();
      api.training.addAll({
        'days_per_week': 5,
        'session_minutes': 60,
        'equipment': ['哑铃'],
        'version': '1:2',
      });
      await click(tester, '保存');
      await click(tester, '重新读取并替换表单');
      await tester.tap(find.text('确认'));
      await tester.pumpAndSettle();
      expect(
        tester
            .widget<TextFormField>(find.widgetWithText(TextFormField, '每周天数'))
            .controller!
            .text,
        '5',
      );
      await click(tester, '保存');
      expect(api.writes.last['data']['version'], '1:2');
      expect(api.writes.last['data']['session_minutes'], 60);
      expect(api.writes.last['data']['equipment'], ['哑铃']);
      await tester.pumpWidget(const SizedBox());
      api.close();
    },
  );

  testWidgets(
    'a stale goal preview requires another preview and explicit confirmation',
    (tester) async {
      final api = ProfileApi();
      final app = AppController(api, MemoryDevice());
      await tester.pumpWidget(
        host(
          app,
          (context) async => Navigator.push(
            context,
            MaterialPageRoute(
              builder: (_) => const GoalPage(initialGoalType: 'muscle_gain'),
            ),
          ),
        ),
      );
      await tester.tap(find.text('打开设置'));
      await tester.pumpAndSettle();
      await click(tester, '预览阶段目标');
      expect(find.textContaining('拟议目标 2100'), findsOneWidget);
      api.goalRevision = 2;
      await tester.tap(find.text('确认采用'));
      await tester.pumpAndSettle();
      expect(api.goalsWritten, 0);
      expect(api.goalPreviews, 1);
      await click(tester, '预览阶段目标');
      expect(find.textContaining('拟议目标 2200'), findsOneWidget);
      expect(api.goalsWritten, 0);
      await tester.tap(find.text('确认采用'));
      await tester.pumpAndSettle();
      expect(api.goalsWritten, 1);
      expect(api.goalPreviews, 2);
      await tester.pumpWidget(const SizedBox());
      api.close();
    },
  );

  testWidgets(
    'profile display does not claim that unset personal data is verified',
    (tester) async {
      final api = ProfileApi();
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
      expect(find.byIcon(Icons.verified_rounded), findsNothing);
      expect(tester.takeException(), isNull);
      await tester.pumpWidget(const SizedBox());
      api.close();
    },
  );
}
