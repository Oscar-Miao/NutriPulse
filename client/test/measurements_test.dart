import 'dart:convert';
import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:nutripulse/core/api.dart';
import 'package:nutripulse/core/app_scope.dart';
import 'package:nutripulse/core/data.dart';
import 'package:nutripulse/features/profile/measurements_page.dart';
import 'package:nutripulse/features/profile/measurement_review.dart';
import 'package:nutripulse/ui/design.dart';
import 'app_test.dart' show MemoryDevice;

class MeasurementApi extends ApiClient {
  final attempts = <Json>[];
  final keys = <String?>[];
  bool failFirst = false;
  bool timeConflict = false;
  bool alterPreview = false, staleReview = false;
  final previews = <Json>[];
  Json review = {
    'rule_version': 'measurement-entry-review-v1',
    'notice': '录入核对，不是医学阈值',
    'requires_review': false,
    'fields': [],
  };
  List<Json> items = [];
  @override
  Future<Json> get(String path) async => {
    'items': [
      for (final row in items)
        {
          'time_status': 'known',
          'revision_status': 'current',
          'source_revision': 0,
          'replaces_measurement_id': null,
          'superseded_by': null,
          ...row,
        },
    ],
    'total': items.length,
    'limit': 20,
    'version': '1:0',
    'history_version': '1:0',
    'next_cursor': null,
  };
  @override
  Future<Json> post(String path, [Json? data, String? key]) async {
    if (path == '/measurements/preview') {
      previews.add({...data!});
      if (timeConflict) {
        throw ApiException(
          '该时刻已有手工测量，请核对历史',
          status: 409,
          code: 'MEASUREMENT_TIME_CONFLICT',
        );
      }
      return {
        'candidate': {...data, if (alterPreview) 'weight_kg': 99},
        'version': data['version'],
        'input_fingerprint': 'a' * 64,
        'review': review,
      };
    }
    attempts.add({...data!});
    keys.add(key);
    if (staleReview) {
      throw ApiException(
        '测量比较依据已变化，请重新预览',
        status: 409,
        code: 'VERSION_CONFLICT',
      );
    }
    if (failFirst && attempts.length == 1) {
      throw ApiException('保存结果未知', code: 'CONNECTION_ERROR');
    }
    return {};
  }
}

class UnreadableMeasurementDevice extends MemoryDevice {
  @override
  Future<String?> read(String key) async {
    if (key == 'pending_measurement' && values.containsKey(key)) {
      throw ApiException('本机待处理测量无法解密', code: 'STORE_ERROR');
    }
    return super.read(key);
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
            child: MeasurementsPage(),
          )
        : const MeasurementsPage(),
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

Json flaggedReview() => {
  'rule_version': 'measurement-entry-review-v1',
  'notice':
      '录入核对，不是医学阈值。比较前后 7 天内有效测量；两次体重差达到较小值的 5%、体脂差达 5 个百分点、腰围差达 5 cm 或同刻数值不同时提示。请核对时间、单位和测量条件，原始数值不会自动修正。',
  'requires_review': true,
  'fields': [
    {
      'field': 'weight_kg',
      'label': '体重',
      'unit': 'kg',
      'status': 'compared',
      'comparisons': [
        {
          'measurement_id': 'synthetic-reference',
          'source_type': 'health_connect',
          'measured_at': '2020-01-01T00:00:00Z',
          'direction': 'before',
          'value': 70,
          'delta': 20,
          'requires_review': true,
        },
      ],
    },
    {
      'field': 'body_fat_pct',
      'label': '体脂率',
      'unit': '%',
      'status': 'time_unknown',
      'comparisons': [],
    },
  ],
};

void main() {
  testWidgets(
    'changed source without a usable projection stays historical instead of looking current',
    (tester) async {
      final api = MeasurementApi()
        ..items = [
          {
            'id': 'old',
            'weight_kg': 70,
            'measured_at': '2020-01-01T00:00:00Z',
            'source_type': 'health_connect',
            'device_sample_id': 'sample',
            'revision_status': 'source_changed',
          },
        ];
      final app = AppController(api, MemoryDevice());
      await tester.pumpWidget(host(app));
      await tester.pumpAndSettle();
      await reveal(tester, find.text('来源已更新或缺失，当前值无法核实；原值仅供历史查看，不参与当前估算和趋势。'));
      expect(find.text('体重 70 kg'), findsOneWidget);
      expect(find.text('此记录未提供录入比较信息，请在线重新读取。'), findsNothing);
      expect(tester.takeException(), isNull);
      await tester.pumpWidget(const SizedBox());
      app.dispose();
      api.close();
    },
  );

  testWidgets(
    'superseded source values remain visible with an explicit historical status',
    (tester) async {
      final api = MeasurementApi();
      api.items = [
        {
          'id': 'new',
          'weight_kg': 72,
          'measured_at': '2020-01-01T00:00:00Z',
          'source_type': 'health_connect',
          'device_sample_id': 'sample',
          'source_revision': 1,
          'replaces_measurement_id': 'old',
          'measurement_review': api.review,
        },
        {
          'id': 'old',
          'weight_kg': 70,
          'measured_at': '2020-01-01T00:00:00Z',
          'source_type': 'health_connect',
          'device_sample_id': 'sample',
          'revision_status': 'superseded',
          'superseded_by': 'new',
        },
      ];
      final app = AppController(api, MemoryDevice());
      await tester.pumpWidget(host(app));
      await tester.pumpAndSettle();
      await reveal(tester, find.text('来源修订 1 · 同一条设备测量'));
      expect(find.text('体重 72 kg'), findsOneWidget);
      await reveal(tester, find.text('已被后续来源修订替代；保留原值，不参与当前估算和趋势。'));
      expect(find.text('体重 70 kg'), findsOneWidget);
      expect(find.text('此记录未提供录入比较信息，请在线重新读取。'), findsNothing);
      expect(tester.takeException(), isNull);
      await tester.pumpWidget(const SizedBox());
      app.dispose();
      api.close();
    },
  );

  testWidgets(
    'unknown revision states and negative counters cannot appear as current records',
    (tester) async {
      for (final invalid in [
        {'revision_status': 'invented'},
        {'source_revision': -1},
      ]) {
        final api = MeasurementApi()
          ..items = [
            {
              'id': 'invalid',
              'weight_kg': 70,
              'measured_at': '2020-01-01T00:00:00Z',
              ...invalid,
            },
          ];
        final app = AppController(api, MemoryDevice());
        await tester.pumpWidget(host(app));
        await tester.pumpAndSettle();
        expect(find.textContaining('测量历史存在无效字段'), findsOneWidget);
        expect(find.text('体重 70 kg'), findsNothing);
        await tester.enterText(find.byKey(const ValueKey('weight_kg')), '72.5');
        expect(api.attempts, isEmpty);
        expect(tester.takeException(), isNull);
        await tester.pumpWidget(const SizedBox());
        app.dispose();
        api.close();
      }
    },
  );

  testWidgets(
    'same-time preview conflict keeps editable inputs without a pending write',
    (tester) async {
      final api = MeasurementApi()..timeConflict = true;
      final device = MemoryDevice();
      await tester.pumpWidget(host(AppController(api, device)));
      await tester.pumpAndSettle();
      await tester.enterText(find.byKey(const ValueKey('weight_kg')), '72.5');
      await reveal(tester, find.text('保存测量'));
      await tester.tap(find.text('保存测量'));
      await tester.pumpAndSettle();
      expect(api.attempts, isEmpty);
      expect(device.values['pending_measurement'], isNull);
      final field = tester.widget<TextFormField>(
        find.byKey(const ValueKey('weight_kg')),
      );
      expect(field.controller!.text, '72.5');
      await reveal(tester, find.byKey(const ValueKey('weight_kg')));
      await tester.enterText(find.byKey(const ValueKey('weight_kg')), '72.6');
      expect(field.controller!.text, '72.6');
      await tester.pumpWidget(const SizedBox());
      api.close();
    },
  );

  testWidgets(
    'an unknown historical clock stays visible and is not presented as verified',
    (tester) async {
      final api = MeasurementApi()
        ..items = [
          {
            'id': 'legacy',
            'weight_kg': 70,
            'measured_at': 'time not recorded',
            'source_type': 'manual',
            'time_status': 'unknown',
          },
        ];
      await tester.pumpWidget(host(AppController(api, MemoryDevice())));
      await tester.pumpAndSettle();
      await reveal(tester, find.text('测量时间未核实，保留原文；不参与自动估算。'));
      expect(find.text('测量时间 time not recorded'), findsOneWidget);
      expect(api.attempts, isEmpty);
      expect(tester.takeException(), isNull);
      await tester.pumpWidget(const SizedBox());
      api.close();
    },
  );

  testWidgets(
    'outlier cancel preserves inputs without a write or pending key',
    (tester) async {
      final api = MeasurementApi()..review = flaggedReview();
      final device = MemoryDevice();
      await tester.pumpWidget(host(AppController(api, device)));
      await tester.pumpAndSettle();
      await tester.enterText(find.byKey(const ValueKey('weight_kg')), '90');
      await reveal(tester, find.text('保存测量'));
      await tester.tap(find.text('保存测量'));
      await tester.pumpAndSettle();
      expect(find.text('请核对测量变化'), findsOneWidget);
      expect(api.attempts, isEmpty);
      await tester.tap(find.text('返回修改'));
      await tester.pumpAndSettle();
      expect(device.values['pending_measurement'], isNull);
      await reveal(tester, find.byKey(const ValueKey('weight_kg')));
      expect(find.text('90'), findsOneWidget);
      expect(api.previews.length, 1);
      await tester.pumpWidget(const SizedBox());
      api.close();
    },
  );

  testWidgets(
    'review confirmation freezes the token through an unknown result retry',
    (tester) async {
      final api = MeasurementApi()
        ..review = flaggedReview()
        ..failFirst = true;
      final device = MemoryDevice();
      await tester.pumpWidget(host(AppController(api, device)));
      await tester.pumpAndSettle();
      await tester.enterText(find.byKey(const ValueKey('weight_kg')), '90');
      await reveal(tester, find.text('保存测量'));
      await tester.tap(find.text('保存测量'));
      await tester.pumpAndSettle();
      await tester.tap(find.text('已核对，保存原值'));
      await tester.pumpAndSettle();
      expect(api.attempts.single['weight_kg'], 90);
      expect(api.attempts.single['review_fingerprint'], 'a' * 64);
      await reveal(tester, find.text('使用原内容重试'));
      await tester.tap(find.text('使用原内容重试'));
      await tester.pumpAndSettle();
      expect(api.previews.length, 1);
      expect(api.attempts[1], api.attempts[0]);
      expect(api.keys[1], api.keys[0]);
      expect(device.values['pending_measurement'], isNull);
      await tester.pumpWidget(const SizedBox());
      api.close();
    },
  );

  testWidgets(
    'stale comparison keeps the frozen request and never silently re-previews',
    (tester) async {
      final api = MeasurementApi()
        ..review = flaggedReview()
        ..staleReview = true;
      final device = MemoryDevice();
      await tester.pumpWidget(host(AppController(api, device)));
      await tester.pumpAndSettle();
      await tester.enterText(find.byKey(const ValueKey('weight_kg')), '90');
      await reveal(tester, find.text('保存测量'));
      await tester.tap(find.text('保存测量'));
      await tester.pumpAndSettle();
      await tester.tap(find.text('已核对，保存原值'));
      await tester.pumpAndSettle();
      expect(find.textContaining('比较依据已变化'), findsOneWidget);
      expect(device.values['pending_measurement'], isNotNull);
      await reveal(tester, find.text('使用原内容重试'));
      await tester.tap(find.text('使用原内容重试'));
      await tester.pumpAndSettle();
      expect(api.previews.length, 1);
      expect(api.attempts[1], api.attempts[0]);
      await tester.pumpWidget(const SizedBox());
      api.close();
    },
  );

  testWidgets('a preview cannot silently change the submitted measurement', (
    tester,
  ) async {
    final api = MeasurementApi()..alterPreview = true;
    final device = MemoryDevice();
    await tester.pumpWidget(host(AppController(api, device)));
    await tester.pumpAndSettle();
    await tester.enterText(find.byKey(const ValueKey('weight_kg')), '70');
    await reveal(tester, find.text('保存测量'));
    await tester.tap(find.text('保存测量'));
    await tester.pumpAndSettle();
    expect(find.textContaining('预览与输入不一致'), findsOneWidget);
    expect(api.attempts, isEmpty);
    expect(device.values['pending_measurement'], isNull);
    await tester.pumpWidget(const SizedBox());
    api.close();
  });

  testWidgets(
    'entry review dialog fits narrow enlarged displays with unknown device time',
    (tester) async {
      tester.view.physicalSize = const Size(320, 800);
      tester.view.devicePixelRatio = 1;
      addTearDown(tester.view.resetPhysicalSize);
      addTearDown(tester.view.resetDevicePixelRatio);
      final api = MeasurementApi()..review = flaggedReview();
      await tester.pumpWidget(
        host(AppController(api, MemoryDevice()), enlarged: true),
      );
      await tester.pumpAndSettle();
      await tester.enterText(find.byKey(const ValueKey('weight_kg')), '90');
      await reveal(tester, find.text('保存测量'));
      await tester.tap(find.text('保存测量'));
      await tester.pumpAndSettle();
      expect(find.textContaining('独立来源时刻未知'), findsOneWidget);
      expect(tester.takeException(), isNull);
      await tester.tap(find.text('返回修改'));
      await tester.pumpAndSettle();
      await tester.pumpWidget(const SizedBox());
      api.close();
    },
  );

  test(
    'invalid nested comparisons or a false review summary are rejected at the boundary',
    () {
      final invalid = flaggedReview()..['requires_review'] = false;
      expect(
        () => validateMeasurementReview(invalid),
        throwsA(isA<ApiException>()),
      );
      final malformed = flaggedReview();
      (malformed['fields'][0]['comparisons'][0] as Json)['delta'] = '20';
      expect(
        () => validateMeasurementReview(malformed),
        throwsA(isA<ApiException>()),
      );
    },
  );

  testWidgets(
    'measurement retries freeze original values, time and request key',
    (tester) async {
      final api = MeasurementApi()..failFirst = true;
      final device = MemoryDevice();
      final app = AppController(api, device);
      await tester.pumpWidget(host(app));
      await tester.pumpAndSettle();
      for (final entry in {
        'weight_kg': '70.5',
        'body_fat_pct': '20.25',
        'waist_cm': '81.5',
      }.entries) {
        final field = find.byKey(ValueKey(entry.key));
        await reveal(tester, field);
        await tester.enterText(field, entry.value);
      }
      await reveal(tester, find.text('保存测量'));
      await tester.tap(find.text('保存测量'));
      await tester.pumpAndSettle();
      expect(api.attempts.single['waist_cm'], 81.5);
      expect(api.attempts.single['version'], '1:0');
      expect(api.attempts.single['measured_at'], endsWith('Z'));
      expect(device.values['pending_measurement'], isNotNull);
      await reveal(tester, find.byKey(const ValueKey('weight_kg')));
      expect(
        tester
            .widget<TextField>(
              find.descendant(
                of: find.byKey(const ValueKey('weight_kg')),
                matching: find.byType(TextField),
              ),
            )
            .readOnly,
        isTrue,
      );
      await reveal(tester, find.text('使用原内容重试'));
      await tester.tap(find.text('使用原内容重试'));
      await tester.pumpAndSettle();
      expect(api.attempts[1], api.attempts[0]);
      expect(api.keys[1], api.keys[0]);
      expect(device.values['pending_measurement'], isNull);
      expect(app.revision, 1);
      await tester.pumpWidget(const SizedBox());
      api.close();
    },
  );

  testWidgets(
    'restored requests retain original server, timestamps and privacy version',
    (tester) async {
      final api = MeasurementApi();
      final device = MemoryDevice();
      final payload = {
        'version': '1:0',
        'weight_kg': 71,
        'body_fat_pct': null,
        'waist_cm': 80,
        'measured_at': '2020-01-01T00:00:00Z',
      };
      device.values['pending_measurement'] = jsonEncode(
        PendingWrite(
          '/measurements',
          payload,
          key: 'existing-key',
          serverUrl: api.baseUrl,
        ).toJson(),
      );
      await tester.pumpWidget(host(AppController(api, device)));
      await tester.pumpAndSettle();
      await reveal(tester, find.text('使用原内容重试'));
      await tester.tap(find.text('使用原内容重试'));
      await tester.pumpAndSettle();
      expect(api.attempts.single, payload);
      expect(api.keys.single, 'existing-key');
      await tester.pumpWidget(const SizedBox());
      api.close();
    },
  );

  testWidgets(
    'invalid stored payload remains visible and deletion requires confirmation',
    (tester) async {
      final api = MeasurementApi();
      final device = MemoryDevice();
      device.values['pending_measurement'] = '[]';
      await tester.pumpWidget(host(AppController(api, device)));
      await tester.pumpAndSettle();
      expect(find.textContaining('待处理测量内容无效'), findsOneWidget);
      await tester.tap(find.text('清除本机待处理测量'));
      await tester.pumpAndSettle();
      await tester.tap(find.text('取消'));
      await tester.pumpAndSettle();
      expect(device.values['pending_measurement'], '[]');
      expect(api.attempts, isEmpty);
      await tester.tap(find.text('清除本机待处理测量'));
      await tester.pumpAndSettle();
      await tester.tap(find.text('放弃重试'));
      await tester.pumpAndSettle();
      expect(device.values['pending_measurement'], isNull);
      expect(find.byKey(const ValueKey('weight_kg')), findsOneWidget);
      await tester.pumpWidget(const SizedBox());
      api.close();
    },
  );

  testWidgets(
    'unreadable encrypted pending data is never treated as an empty request',
    (tester) async {
      final api = MeasurementApi();
      final device = UnreadableMeasurementDevice();
      device.values['pending_measurement'] = 'unreadable encrypted value';
      await tester.pumpWidget(host(AppController(api, device)));
      await tester.pumpAndSettle();
      expect(find.textContaining('无法解密'), findsOneWidget);
      expect(find.byKey(const ValueKey('weight_kg')), findsNothing);
      expect(device.values['pending_measurement'], isNotNull);
      await tester.tap(find.text('清除本机待处理测量'));
      await tester.pumpAndSettle();
      await tester.tap(find.text('放弃重试'));
      await tester.pumpAndSettle();
      expect(device.values['pending_measurement'], isNull);
      expect(find.byKey(const ValueKey('weight_kg')), findsOneWidget);
      expect(api.attempts, isEmpty);
      await tester.pumpWidget(const SizedBox());
      api.close();
    },
  );

  testWidgets(
    'waist validation and history remain usable on narrow enlarged displays',
    (tester) async {
      tester.view.physicalSize = const Size(320, 800);
      tester.view.devicePixelRatio = 1;
      addTearDown(tester.view.resetPhysicalSize);
      addTearDown(tester.view.resetDevicePixelRatio);
      final api = MeasurementApi()
        ..items = [
          {
            'id': 'history',
            'weight_kg': 70,
            'body_fat_pct': null,
            'waist_cm': 80,
            'measured_at': '2020-01-01T00:00:00+00:00',
            'source_type': 'manual',
          },
        ];
      await tester.pumpWidget(
        host(AppController(api, MemoryDevice()), enlarged: true),
      );
      await tester.pumpAndSettle();
      for (final entry in {'weight_kg': '70', 'waist_cm': '301'}.entries) {
        final field = find.byKey(ValueKey(entry.key));
        await reveal(tester, field);
        await tester.enterText(field, entry.value);
      }
      await reveal(tester, find.text('保存测量'));
      await tester.tap(find.text('保存测量'));
      await tester.pumpAndSettle();
      expect(api.attempts, isEmpty);
      expect(find.text('范围：1.0–300.0'), findsOneWidget);
      await reveal(tester, find.text('体重 70 kg'));
      expect(tester.takeException(), isNull);
      await tester.pumpWidget(const SizedBox());
      api.close();
    },
  );
}
