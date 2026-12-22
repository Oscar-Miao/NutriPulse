import 'dart:convert';
import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:nutripulse/core/api.dart';
import 'package:nutripulse/core/app_scope.dart';
import 'package:nutripulse/core/data.dart';
import 'package:nutripulse/features/profile/calibration_page.dart';
import 'package:nutripulse/ui/design.dart';
import 'app_test.dart' show MemoryDevice;

class CalibrationApi extends ApiClient {
  final Json metabolism = {'version': '1:1', 'tdee_method': 'activity'};
  Json? active;
  final history = <Json>[], previews = <Json>[], commits = <Json>[];
  int loads = 0;
  bool enoughData = true, badTarget = false;
  Json snapshot(int days) {
    final end = DateTime(2026, 11, 1),
        start = DateTime(2026, 11, 1).subtract(Duration(days: days - 1));
    return {
      'method_version': 'observed-body-energy-v1',
      'period_start': dayString(start),
      'period_end': dayString(end),
      'days': days,
      'timezone': 'Asia/Shanghai',
      'daily_intake': [
        for (var index = 0; index < days; index++)
          {
            'local_date': dayString(start.add(Duration(days: index))),
            'kcal': enoughData ? 2000 : null,
          },
      ],
      'used_measurements': [
        for (var index = 0; index < 7; index++)
          {
            'local_date': dayString(
              start.add(Duration(days: index * (days - 1) ~/ 6)),
            ),
            'measured_at': '2026-10-20T04:00:00Z',
            'weight_kg': 70 - index * 0.1,
            'body_fat_pct': 20,
            'source_type': 'manual',
          },
      ],
      'unused_measurements': <Json>[],
      'result': enoughData
          ? {
              'tdee_kcal': 2377.6,
              'mean_intake_kcal': 2000,
              'paired_days': 7,
              'weight_kg_per_week': -0.28,
              'stored_energy_kcal_per_day': -377.6,
              'fit_slope_se_kcal_per_day': 25,
            }
          : null,
    };
  }

  Json copy(Json data) => object(jsonDecode(jsonEncode(data)));
  @override
  Future<Json> get(String path) async {
    if (path == '/metabolism/calibrations') {
      loads++;
      return copy({
        'metabolism': metabolism,
        'calibration': active,
        'target': {'kcal': 2000},
        'goal': {'goal_type': 'maintenance'},
        'items': history,
      });
    }
    return {'snapshot': snapshot(28)};
  }

  @override
  Future<Json> post(String path, [Json? data, String? key]) async {
    if (data!['version'] != metabolism['version']) {
      throw ApiException('资料已变化，请重新预览', code: 'VERSION_CONFLICT', status: 409);
    }
    final calibrating = data['action'] == 'calibrate';
    if (path.endsWith('/preview')) {
      previews.add(copy(data));
      final ready =
          !calibrating ||
          enoughData &&
              data['intake_complete'] == true &&
              data['measurements_reviewed'] == true;
      return {
        'action': data['action'],
        'can_apply': ready,
        'missing_fields': ready ? <String>[] : ['请复核完整性及测量覆盖'],
        'input_fingerprint': List.filled(64, 'a').join(),
        'snapshot': calibrating ? snapshot(data['days'] as int) : null,
        'current_target': {'kcal': 2000},
        'inputs': {
          'calorie_adjustment_kcal': 0,
          'custom_calorie_adjustment': false,
        },
        'proposed_target': badTarget
            ? <String, dynamic>{'tdee_kcal': 2378}
            : {
                'bmr_kcal': 1600,
                'tdee_kcal': calibrating ? 2378 : 2200,
                'target_kcal': calibrating ? 2378 : 2200,
                'carb_g': 250,
                'protein_g': 110,
                'fat_g': 70,
                'water_ml': 2400,
                'fiber_g': 25,
                'allocation_basis': 'automatic',
                'automatic_floor_applied': false,
              },
      };
    }
    commits.add(copy(data));
    metabolism['version'] = '1:${commits.length + 1}';
    metabolism['tdee_method'] = calibrating ? 'trend' : 'activity';
    active = calibrating
        ? {
            'id': List.filled(32, 'b').join(),
            'period_start': '2026-10-05',
            'period_end': '2026-11-01',
            'tdee_kcal': 2377.6,
            'created_at': '2026-11-02T00:00:00Z',
          }
        : null;
    if (active != null) history.add({...active!});
    return {};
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
            child: CalibrationPage(),
          )
        : const CalibrationPage(),
  ),
);

Future<void> reveal(WidgetTester tester, Finder finder) async {
  await tester.scrollUntilVisible(
    finder,
    250,
    scrollable: find.byType(Scrollable).first,
  );
  await tester.pumpAndSettle();
}

Future<void> review(WidgetTester tester) async {
  for (final text in ['我确认每天的全部实吃摄入均已完整记录', '我已复核测量时间、来源和明显异常']) {
    await reveal(tester, find.text(text));
    await tester.tap(find.text(text));
    await tester.pumpAndSettle();
  }
}

Future<void> preview(WidgetTester tester) async {
  await reveal(tester, find.text('预览观测校准'));
  await tester.tap(find.text('预览观测校准'));
  await tester.pumpAndSettle();
}

void main() {
  testWidgets(
    'data can be previewed before both explicit review declarations',
    (tester) async {
      final api = CalibrationApi();
      final app = AppController(api, MemoryDevice());
      await tester.pumpWidget(host(app));
      await tester.pumpAndSettle();
      await preview(tester);
      expect(api.previews.single['intake_complete'], false);
      expect(api.previews.single['measurements_reviewed'], false);
      expect(api.commits, isEmpty);
      expect(find.byType(AlertDialog), findsNothing);
      expect(find.textContaining('暂不能采用'), findsOneWidget);
      await tester.pumpWidget(const SizedBox());
      api.close();
    },
  );

  testWidgets(
    'cancel preserves the source and confirmation uses exactly the reviewed body',
    (tester) async {
      final api = CalibrationApi();
      final app = AppController(api, MemoryDevice());
      await tester.pumpWidget(host(app));
      await tester.pumpAndSettle();
      await review(tester);
      await preview(tester);
      expect(find.text('采用观测期校准？'), findsOneWidget);
      await tester.tap(find.text('取消'));
      await tester.pumpAndSettle();
      expect(api.commits, isEmpty);
      await preview(tester);
      await tester.tap(find.text('确认采用'));
      await tester.pumpAndSettle();
      expect(api.commits.single, {
        ...api.previews.last,
        'preview_fingerprint': List.filled(64, 'a').join(),
      });
      expect(api.metabolism['tdee_method'], 'trend');
      expect(app.revision, 1);
      await reveal(tester, find.text('查看当时依据'));
      await tester.tap(find.text('查看当时依据'));
      await tester.pumpAndSettle();
      expect(find.text('历史校准依据'), findsOneWidget);
      expect(find.textContaining('当时确认的只读快照'), findsOneWidget);
      await tester.pumpWidget(const SizedBox());
      api.close();
    },
  );

  testWidgets(
    'a state change during confirmation cannot commit and keeps user choices',
    (tester) async {
      final api = CalibrationApi();
      final app = AppController(api, MemoryDevice());
      await tester.pumpWidget(host(app));
      await tester.pumpAndSettle();
      await review(tester);
      await preview(tester);
      api.metabolism['version'] = '1:2';
      await tester.tap(find.text('确认采用'));
      await tester.pumpAndSettle();
      expect(api.commits, isEmpty);
      expect(api.loads, 1);
      expect(find.textContaining('资料已变化'), findsOneWidget);
      expect(
        tester
            .widgetList<CheckboxListTile>(find.byType(CheckboxListTile))
            .every((widget) => widget.value == true),
        isTrue,
      );
      await reveal(tester, find.text('重新读取状态（保留选择）'));
      await tester.tap(find.text('重新读取状态（保留选择）'));
      await tester.pumpAndSettle();
      expect(api.loads, 2);
      expect(api.commits, isEmpty);
      expect(
        tester
            .widgetList<CheckboxListTile>(find.byType(CheckboxListTile))
            .every((widget) => widget.value == true),
        isTrue,
      );
      await tester.pumpWidget(const SizedBox());
      api.close();
    },
  );

  testWidgets('missing or malformed estimates never offer adoption', (
    tester,
  ) async {
    final api = CalibrationApi()..enoughData = false;
    await tester.pumpWidget(host(AppController(api, MemoryDevice())));
    await tester.pumpAndSettle();
    await review(tester);
    await preview(tester);
    expect(find.byType(AlertDialog), findsNothing);
    expect(api.commits, isEmpty);
    api.enoughData = true;
    api.badTarget = true;
    await preview(tester);
    expect(find.byType(AlertDialog), findsNothing);
    expect(find.textContaining('拟议目标缺少有效数值'), findsOneWidget);
    expect(api.commits, isEmpty);
    await tester.pumpWidget(const SizedBox());
    api.close();
  });

  testWidgets(
    'restoring activity source also requires confirmation and retains history',
    (tester) async {
      final api = CalibrationApi();
      api.metabolism['tdee_method'] = 'trend';
      api.active = {
        'id': List.filled(32, 'b').join(),
        'period_start': '2026-10-05',
        'period_end': '2026-11-01',
        'tdee_kcal': 2377.6,
        'created_at': '2026-11-02T00:00:00Z',
      };
      api.history.add({...api.active!});
      final app = AppController(api, MemoryDevice());
      await tester.pumpWidget(host(app));
      await tester.pumpAndSettle();
      await tester.tap(find.text('恢复活动系数估算'));
      await tester.pumpAndSettle();
      await tester.tap(find.text('取消'));
      await tester.pumpAndSettle();
      expect(api.commits, isEmpty);
      await tester.tap(find.text('恢复活动系数估算'));
      await tester.pumpAndSettle();
      await tester.tap(find.text('确认采用'));
      await tester.pumpAndSettle();
      expect(api.metabolism['tdee_method'], 'activity');
      expect(api.history.length, 1);
      expect(api.commits.single['action'], 'use_activity_factor');
      expect(app.revision, 1);
      await tester.pumpWidget(const SizedBox());
      api.close();
    },
  );

  testWidgets(
    'review controls and observed data fit narrow enlarged displays',
    (tester) async {
      tester.view.physicalSize = const Size(320, 800);
      tester.view.devicePixelRatio = 1;
      addTearDown(tester.view.resetPhysicalSize);
      addTearDown(tester.view.resetDevicePixelRatio);
      final api = CalibrationApi();
      await tester.pumpWidget(
        host(AppController(api, MemoryDevice()), enlarged: true),
      );
      await tester.pumpAndSettle();
      await preview(tester);
      await reveal(tester, find.text('逐日实吃覆盖'));
      await tester.tap(find.text('逐日实吃覆盖'));
      await tester.pumpAndSettle();
      expect(tester.takeException(), isNull);
      expect(api.commits, isEmpty);
      await tester.pumpWidget(const SizedBox());
      api.close();
    },
  );
}
