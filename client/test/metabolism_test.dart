import 'dart:convert';
import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:nutripulse/core/api.dart';
import 'package:nutripulse/core/app_scope.dart';
import 'package:nutripulse/core/data.dart';
import 'package:nutripulse/features/profile/metabolism_page.dart';
import 'package:nutripulse/ui/design.dart';
import 'app_test.dart' show MemoryDevice;

class MetabolismApi extends ApiClient {
  final Json state = {
    'profile': <String, dynamic>{'version': '1:1'},
    'metabolism': <String, dynamic>{
      'version': '1:1',
      'bmr_method': 'mifflin',
      'tdee_method': 'activity',
      'manual_bmr_kcal': null,
      'activity_factor_override': null,
      'locked_fields': <String, dynamic>{},
      'target_eligibility': 'eligible',
      'target_eligibility_checked_at': '2026-11-02T00:00:00+00:00',
    },
    'target': <String, dynamic>{'kcal': 2000},
  };
  final previews = <Json>[], saves = <Json>[];
  Json? lastTarget;
  bool offline = false, canSave = true, badProposal = false;
  Json copy() => object(jsonDecode(jsonEncode(state)));
  Json get settings => state['metabolism'] as Json;
  @override
  Future<Json> get(String path) async {
    if (offline) throw ApiException('电脑未连接', code: 'CONNECTION_ERROR');
    return copy();
  }

  @override
  Future<Json> post(String path, [Json? data, String? key]) async {
    previews.add(object(jsonDecode(jsonEncode(data))));
    if (data!['version'] != settings['version']) {
      throw ApiException('资料已变化，请重新读取', code: 'VERSION_CONFLICT', status: 409);
    }
    final locks = data.obj('locked_fields');
    final target = <String, dynamic>{
      'bmr_kcal': data['bmr_method'] == 'manual'
          ? data['manual_bmr_kcal']
          : 1600,
      'tdee_kcal': 2250,
      'target_kcal': locks['kcal'] ?? 2000,
      'carb_g': 230,
      'protein_g': locks['protein_g'] ?? 100,
      'fat_g': 48.8,
      'fiber_g': locks['fiber_g'] ?? 25,
      'water_ml': locks['water_ml'] ?? 2400,
      'allocation_basis': locks.containsKey('kcal')
          ? 'locked_kcal'
          : 'automatic',
      'automatic_floor_applied': false,
    };
    lastTarget = target;
    if (badProposal) target.remove('protein_g');
    return {
      'can_save': canSave,
      'missing_fields': canSave ? [] : ['公式性别', '体重测量'],
      'input_fingerprint': List.filled(64, 'a').join(),
      'current_target': state['target'],
      'inputs': {
        'goal_type': 'maintenance',
        'calorie_adjustment_kcal': 0,
        'custom_calorie_adjustment': false,
        'activity_factor': 1.5,
        'tdee_method': 'activity',
      },
      'proposed_target': canSave && data['target_eligibility'] == 'eligible'
          ? target
          : null,
    };
  }

  @override
  Future<Json> put(String path, Json data) async {
    saves.add(object(jsonDecode(jsonEncode(data))));
    if (data['version'] != settings['version']) {
      throw ApiException('确认期间资料已变化', code: 'VERSION_CONFLICT', status: 409);
    }
    final values = {...data}..remove('preview_fingerprint');
    values['version'] = '1:2';
    settings.addAll(values);
    state['target'] = data['target_eligibility'] == 'eligible'
        ? {...lastTarget!, 'kcal': lastTarget!['target_kcal']}
        : null;
    return copy();
  }
}

Widget host(AppController app, {bool enlarged = false}) => AppScope(
  controller: app,
  child: MaterialApp(
    theme: appTheme(),
    home: enlarged
        ? const MediaQuery(
            data: MediaQueryData(
              size: Size(320, 800),
              textScaler: TextScaler.linear(1.4),
            ),
            child: MetabolismPage(),
          )
        : const MetabolismPage(),
  ),
);

Future<void> reveal(WidgetTester tester, Finder target) async {
  await tester.scrollUntilVisible(
    target,
    250,
    scrollable: find.byType(Scrollable).first,
  );
  await tester.pumpAndSettle();
}

Future<void> manual(WidgetTester tester) async {
  await reveal(tester, find.byKey(const ValueKey('method-mifflin')));
  await tester.tap(find.byKey(const ValueKey('method-mifflin')));
  await tester.pumpAndSettle();
  await tester.tap(find.text('手工 BMR').last);
  await tester.pumpAndSettle();
}

Future<void> input(WidgetTester tester, String key, String value) async {
  final field = find.byKey(ValueKey(key));
  await reveal(tester, field);
  await tester.enterText(field, value);
}

Future<void> preview(WidgetTester tester) async {
  await reveal(tester, find.text('预览变更'));
  await tester.tap(find.text('预览变更'));
  await tester.pumpAndSettle();
}

void main() {
  testWidgets(
    'scope changes are previewed before suspending and reenabling targets',
    (tester) async {
      final api = MetabolismApi();
      final app = AppController(api, MemoryDevice());
      await tester.pumpWidget(host(app));
      await tester.pumpAndSettle();
      await tester.tap(find.byKey(const ValueKey('eligibility-eligible')));
      await tester.pumpAndSettle();
      await tester.tap(
        find.text(eligibilityLabels['pregnancy_lactation']!).last,
      );
      await tester.pumpAndSettle();
      await preview(tester);
      expect(find.textContaining('已有自动目标从今天起暂停'), findsOneWidget);
      await tester.tap(find.text('取消'));
      await tester.pumpAndSettle();
      expect(api.saves, isEmpty);
      expect(api.state['target'], isNotNull);
      await preview(tester);
      await tester.tap(find.text('确认保存'));
      await tester.pumpAndSettle();
      expect(api.saves.single['target_eligibility'], 'pregnancy_lactation');
      expect(api.state['target'], isNull);
      await reveal(
        tester,
        find.byKey(const ValueKey('eligibility-pregnancy_lactation')),
      );
      await tester.tap(
        find.byKey(const ValueKey('eligibility-pregnancy_lactation')),
      );
      await tester.pumpAndSettle();
      await tester.tap(find.text(eligibilityLabels['eligible']!).last);
      await tester.pumpAndSettle();
      await preview(tester);
      expect(api.state['target'], isNull);
      expect(api.saves.length, 1);
      await tester.tap(find.text('确认保存'));
      await tester.pumpAndSettle();
      expect(api.state['target'], isNotNull);
      expect(app.revision, 2);
      await tester.pumpWidget(const SizedBox());
      api.close();
    },
  );

  testWidgets(
    'unknown applicability is retained without silently selecting eligible',
    (tester) async {
      final api = MetabolismApi();
      api.settings['target_eligibility'] = 'unknown';
      api.settings['target_eligibility_checked_at'] = null;
      api.state['target'] = null;
      final app = AppController(api, MemoryDevice());
      await tester.pumpWidget(host(app));
      await tester.pumpAndSettle();
      expect(find.byKey(const ValueKey('eligibility-unknown')), findsOneWidget);
      await preview(tester);
      expect(api.previews.single['target_eligibility'], 'unknown');
      expect(find.textContaining('本次不生成自动目标'), findsOneWidget);
      await tester.tap(find.text('确认保存'));
      await tester.pumpAndSettle();
      expect(api.settings['target_eligibility'], 'unknown');
      expect(api.state['target'], isNull);
      await tester.pumpWidget(const SizedBox());
      api.close();
    },
  );

  testWidgets(
    'manual values are previewed, cancelling does not save, confirmation sends the frozen proposal',
    (tester) async {
      final api = MetabolismApi();
      final app = AppController(api, MemoryDevice());
      await tester.pumpWidget(host(app));
      await tester.pumpAndSettle();
      await manual(tester);
      await input(tester, 'manual_bmr_kcal', '1500.25');
      await input(tester, 'activity_factor_override', '1.5');
      await input(tester, 'protein_g', '110.25');
      await input(tester, 'kcal', '1800.5');
      await input(tester, 'water_ml', '2600.0');
      await preview(tester);
      expect(
        find.descendant(
          of: find.byType(AlertDialog),
          matching: find.textContaining('1500.25'),
        ),
        findsOneWidget,
      );
      await tester.tap(find.text('取消'));
      await tester.pumpAndSettle();
      expect(api.saves, isEmpty);
      await preview(tester);
      await tester.tap(find.text('确认保存'));
      await tester.pumpAndSettle();
      expect(api.saves.single['manual_bmr_kcal'], 1500.25);
      expect(api.saves.single['locked_fields'], {
        'kcal': 1800.5,
        'protein_g': 110.25,
        'water_ml': 2600,
      });
      expect(
        api.saves.single['preview_fingerprint'],
        List.filled(64, 'a').join(),
      );
      expect(app.revision, 1);
      await tester.pumpWidget(const SizedBox());
      api.close();
    },
  );

  testWidgets(
    'offscreen mandatory BMR and fractional water are validated before requesting a preview',
    (tester) async {
      final api = MetabolismApi();
      final app = AppController(api, MemoryDevice());
      await tester.pumpWidget(host(app));
      await tester.pumpAndSettle();
      await manual(tester);
      await preview(tester);
      expect(api.previews, isEmpty);
      await input(tester, 'manual_bmr_kcal', '1600');
      await input(tester, 'water_ml', '2600.5');
      await preview(tester);
      expect(api.previews, isEmpty);
      expect(find.text('请输入整数'), findsOneWidget);
      expect(tester.takeException(), isNull);
      await tester.pumpWidget(const SizedBox());
      api.close();
    },
  );

  testWidgets(
    'a context change during confirmation does not replace the draft or save new settings',
    (tester) async {
      final api = MetabolismApi();
      final app = AppController(api, MemoryDevice());
      await tester.pumpWidget(host(app));
      await tester.pumpAndSettle();
      await input(tester, 'protein_g', '110.25');
      await preview(tester);
      api.settings['version'] = '1:2';
      await tester.tap(find.text('确认保存'));
      await tester.pumpAndSettle();
      expect(api.settings['locked_fields'], isEmpty);
      expect(
        tester
            .widget<TextFormField>(find.byKey(const ValueKey('protein_g')))
            .controller!
            .text,
        '110.25',
      );
      expect(app.revision, 0);
      await reveal(tester, find.text('重新读取并替换输入'));
      await tester.tap(find.text('重新读取并替换输入'));
      await tester.pumpAndSettle();
      await tester.tap(find.text('取消'));
      await tester.pumpAndSettle();
      expect(
        tester
            .widget<TextFormField>(find.byKey(const ValueKey('protein_g')))
            .controller!
            .text,
        '110.25',
      );
      await tester.pumpWidget(const SizedBox());
      api.close();
    },
  );

  testWidgets(
    'incomplete or malformed previews do not offer a save confirmation',
    (tester) async {
      final api = MetabolismApi()..canSave = false;
      final app = AppController(api, MemoryDevice());
      await tester.pumpWidget(host(app));
      await tester.pumpAndSettle();
      await preview(tester);
      expect(api.saves, isEmpty);
      expect(find.text('确认保存'), findsNothing);
      api.canSave = true;
      api.badProposal = true;
      await preview(tester);
      expect(api.saves, isEmpty);
      expect(find.text('确认保存'), findsNothing);
      expect(tester.takeException(), isNull);
      await tester.pumpWidget(const SizedBox());
      api.close();
    },
  );

  testWidgets('calculation controls fit a narrow display with enlarged text', (
    tester,
  ) async {
    tester.view.physicalSize = const Size(320, 800);
    tester.view.devicePixelRatio = 1;
    addTearDown(tester.view.resetPhysicalSize);
    addTearDown(tester.view.resetDevicePixelRatio);
    final api = MetabolismApi();
    final app = AppController(api, MemoryDevice());
    await tester.pumpWidget(host(app, enlarged: true));
    await tester.pumpAndSettle();
    await reveal(tester, find.text('预览变更'));
    expect(tester.takeException(), isNull);
    await tester.pumpWidget(const SizedBox());
    api.close();
  });
}
