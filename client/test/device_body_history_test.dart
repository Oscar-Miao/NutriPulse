import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:nutripulse/core/api.dart';
import 'package:nutripulse/core/app_scope.dart';
import 'package:nutripulse/core/data.dart';
import 'package:nutripulse/features/profile/device_body_history_page.dart';
import 'app_test.dart' show MemoryDevice;

Json entry(String id, int value, {bool baseline = false}) => {
  'id': id,
  'revision': value - 70,
  'capture_kind': baseline ? 'migration_baseline' : 'received',
  'received_at': baseline ? null : '2020-01-02T00:00:00Z',
  'time_status': baseline ? 'unknown' : 'known',
  'excluded_from_current': false,
  'snapshot': {
    'external_id': 'same-weight',
    'sample_type': 'body_weight',
    'value': value,
    'start_at': baseline
        ? 'time not recorded'
        : '2020-01-01T00:00:00.000000001Z',
    'source_metadata': baseline
        ? null
        : {
            'app_id': 'qa.synthetic.scale',
            'record_id': 'raw-weight',
            'last_modified_at': '2020-01-01T01:00:00Z',
            'client_record_version': 1,
            'device': {'manufacturer': 'Synthetic', 'model': 'Scale'},
          },
  },
};

class BodyHistoryApi extends ApiClient {
  final paths = <String>[];
  bool baseline = false, stale = false, malformed = false;
  @override
  Future<Json> get(String path) async {
    paths.add(path);
    if (stale && path.contains('cursor=')) {
      throw ApiException(
        '身体样本历史已变化，请重新读取',
        status: 409,
        code: 'VERSION_CONFLICT',
      );
    }
    final rows = baseline
        ? [entry('old', 70, baseline: true)]
        : stale
        ? List.generate(20, (i) => entry('row-$i', 70 + i))
        : [entry('new', 71), entry('old', 70)];
    if (malformed) (rows[0]['snapshot'] as Json)['source_metadata'] = 'broken';
    return {
      'items': rows,
      'total': stale ? 21 : rows.length,
      'limit': 20,
      'version': '1:2',
      'next_cursor': stale ? 'next_page' : null,
      'notice': '来源信息由同步端提供；设备型号不能证明来自同一台设备。',
    };
  }
}

Widget host(AppController app) => AppScope(
  controller: app,
  child: MaterialApp(home: DeviceBodyHistoryPage(connectionId: 'c' * 32)),
);

void main() {
  testWidgets(
    'received versions show both values, their own times and declared origin',
    (tester) async {
      final api = BodyHistoryApi();
      final controller = AppController(api, MemoryDevice());
      await tester.pumpWidget(host(controller));
      await tester.pumpAndSettle();
      expect(find.text('体重 71 kg'), findsOneWidget);
      expect(find.text('体重 70 kg'), findsOneWidget);
      expect(find.text('来源应用 qa.synthetic.scale'), findsNWidgets(2));
      expect(find.text('设备 Synthetic Scale'), findsNWidgets(2));
      expect(api.paths.length, 1);
      expect(tester.takeException(), isNull);
      await tester.pumpWidget(const SizedBox());
      controller.dispose();
      api.close();
    },
  );

  testWidgets(
    'migration baseline displays unknown origin and receipt time without invented values',
    (tester) async {
      final api = BodyHistoryApi()..baseline = true;
      final app = AppController(api, MemoryDevice());
      await tester.pumpWidget(host(app));
      await tester.pumpAndSettle();
      expect(find.text('迁移基线：更早的版本和接收时间未记录'), findsOneWidget);
      expect(find.text('来源应用 未记录'), findsOneWidget);
      expect(find.text('测量时刻 time not recorded'), findsOneWidget);
      expect(find.text('测量时刻未核实，保留原文。'), findsOneWidget);
      expect(tester.takeException(), isNull);
      await tester.pumpWidget(const SizedBox());
      app.dispose();
      api.close();
    },
  );

  testWidgets(
    'concurrent source change retains loaded versions and requires an explicit reload',
    (tester) async {
      final api = BodyHistoryApi()..stale = true;
      final app = AppController(api, MemoryDevice());
      await tester.pumpWidget(host(app));
      await tester.pumpAndSettle();
      await tester.scrollUntilVisible(
        find.text('加载更多（20/21）'),
        600,
        maxScrolls: 60,
      );
      await tester.tap(find.text('加载更多（20/21）'));
      await tester.pumpAndSettle();
      expect(api.paths.last, contains('cursor=next_page'));
      expect(find.text('体重 89 kg'), findsOneWidget);
      await tester.scrollUntilVisible(
        find.text('加载更多（20/21）'),
        600,
        maxScrolls: 5,
      );
      expect(
        tester
            .widget<TextButton>(find.widgetWithText(TextButton, '加载更多（20/21）'))
            .onPressed,
        isNull,
      );
      expect(tester.takeException(), isNull);
      await tester.pumpWidget(const SizedBox());
      app.dispose();
      api.close();
    },
  );

  testWidgets(
    'malformed origin is an error and does not masquerade as an unknown baseline',
    (tester) async {
      final api = BodyHistoryApi()..malformed = true;
      final app = AppController(api, MemoryDevice());
      await tester.pumpWidget(host(app));
      await tester.pumpAndSettle();
      expect(find.textContaining('身体样本数值或来源无效'), findsOneWidget);
      expect(find.text('体重 71 kg'), findsNothing);
      expect(tester.takeException(), isNull);
      await tester.pumpWidget(const SizedBox());
      app.dispose();
      api.close();
    },
  );
}
