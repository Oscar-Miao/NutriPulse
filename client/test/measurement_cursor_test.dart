import 'dart:async';
import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:nutripulse/core/api.dart';
import 'package:nutripulse/core/app_scope.dart';
import 'package:nutripulse/core/data.dart';
import 'app_test.dart' show MemoryDevice;
import 'measurements_test.dart' show MeasurementApi, host, reveal;

class PagedMeasurementApi extends MeasurementApi {
  final paths = <String>[];
  bool stale = false, duplicate = false, changeVersion = false, offline = false;
  Completer<Json>? moreResult;
  Json row(int index) => {
    'id': 'row-$index',
    'time_status': 'known',
    'revision_status': 'current',
    'source_revision': 0,
    'replaces_measurement_id': null,
    'superseded_by': null,
    'weight_kg': 70 + index,
    'body_fat_pct': null,
    'waist_cm': null,
    'source_type': 'manual',
    'measured_at':
        '2020-01-${(21 - index).toString().padLeft(2, '0')}T00:00:00Z',
  };
  Json page(bool more) => {
    'items': more ? [row(duplicate ? 0 : 20)] : List.generate(20, row),
    'total': 21,
    'limit': 20,
    'version': '1:0',
    'history_version': more && changeVersion ? '1:99' : '1:21',
    'next_cursor': more ? null : 'opaque_cursor_page_two',
  };
  @override
  Future<Json> get(String path) async {
    paths.add(path);
    final more = path.contains('&cursor=');
    if (more && offline) {
      throw ApiException('网络中断', code: 'CONNECTION_ERROR');
    }
    if (more && stale) {
      throw ApiException(
        '测量历史已变化，请重新读取历史',
        status: 409,
        code: 'VERSION_CONFLICT',
      );
    }
    if (more && moreResult != null) return moreResult!.future;
    return page(more);
  }
}

void main() {
  testWidgets(
    'history follows the opaque cursor once and completes without duplicate records',
    (tester) async {
      final api = PagedMeasurementApi();
      final controller = AppController(api, MemoryDevice());
      await tester.pumpWidget(host(controller));
      await tester.pumpAndSettle();
      await reveal(tester, find.text('加载更多（20/21）'));
      await tester.tap(find.text('加载更多（20/21）'));
      await tester.pumpAndSettle();
      expect(api.paths, [
        '/measurements?limit=20',
        '/measurements?limit=20&cursor=opaque_cursor_page_two',
      ]);
      expect(find.text('加载更多（20/21）'), findsNothing);
      expect(find.text('测量时间 2020-01-01T00:00:00Z'), findsOneWidget);
      expect(tester.takeException(), isNull);
      await tester.pumpWidget(const SizedBox());
      controller.dispose();
      api.close();
    },
  );

  testWidgets(
    'stale history retains typed input and prior rows until an explicit first-page reload',
    (tester) async {
      final api = PagedMeasurementApi()..stale = true;
      final app = AppController(api, MemoryDevice());
      await tester.pumpWidget(host(app));
      await tester.pumpAndSettle();
      await tester.enterText(find.byKey(const ValueKey('weight_kg')), '72.3');
      FocusManager.instance.primaryFocus?.unfocus();
      await tester.pumpAndSettle();
      await reveal(tester, find.text('加载更多（20/21）'));
      await tester.tap(find.text('加载更多（20/21）'));
      await tester.pumpAndSettle();
      expect(find.text('测量时间 2020-01-02T00:00:00Z'), findsOneWidget);
      expect(find.text('测量时间 2020-01-01T00:00:00Z'), findsNothing);
      expect(
        tester
            .widget<TextButton>(find.widgetWithText(TextButton, '加载更多（20/21）'))
            .onPressed,
        isNull,
      );
      expect(
        tester
            .widget<TextFormField>(find.byKey(const ValueKey('weight_kg')))
            .controller!
            .text,
        '72.3',
      );
      await tester.ensureVisible(find.text('重新读取'));
      await tester.tap(find.text('重新读取'));
      await tester.pumpAndSettle();
      expect(api.paths.last, '/measurements?limit=20');
      expect(
        tester
            .widget<TextButton>(find.widgetWithText(TextButton, '加载更多（20/21）'))
            .onPressed,
        isNotNull,
      );
      expect(
        tester
            .widget<TextFormField>(find.byKey(const ValueKey('weight_kg')))
            .controller!
            .text,
        '72.3',
      );
      await tester.pumpWidget(const SizedBox());
      app.dispose();
      api.close();
    },
  );

  for (final failure in ['duplicate', 'different_snapshot']) {
    testWidgets(
      '$failure response is rejected without appending another snapshot',
      (tester) async {
        final api = PagedMeasurementApi()
          ..duplicate = failure == 'duplicate'
          ..changeVersion = failure == 'different_snapshot';
        final app = AppController(api, MemoryDevice());
        await tester.pumpWidget(host(app));
        await tester.pumpAndSettle();
        await reveal(tester, find.text('加载更多（20/21）'));
        await tester.tap(find.text('加载更多（20/21）'));
        await tester.pumpAndSettle();
        expect(find.text('测量时间 2020-01-21T00:00:00Z'), findsOneWidget);
        expect(find.text('测量时间 2020-01-01T00:00:00Z'), findsNothing);
        expect(
          tester
              .widget<TextButton>(
                find.widgetWithText(TextButton, '加载更多（20/21）'),
              )
              .onPressed,
          isNull,
        );
        expect(tester.takeException(), isNull);
        await tester.pumpWidget(const SizedBox());
        app.dispose();
        api.close();
      },
    );
  }

  testWidgets(
    'a transient read failure allows an explicit retry of the same cursor',
    (tester) async {
      final api = PagedMeasurementApi()..offline = true;
      final app = AppController(api, MemoryDevice());
      await tester.pumpWidget(host(app));
      await tester.pumpAndSettle();
      await reveal(tester, find.text('加载更多（20/21）'));
      await tester.tap(find.text('加载更多（20/21）'));
      await tester.pumpAndSettle();
      expect(
        tester
            .widget<TextButton>(find.widgetWithText(TextButton, '加载更多（20/21）'))
            .onPressed,
        isNotNull,
      );
      api.offline = false;
      await tester.ensureVisible(find.text('加载更多（20/21）'));
      await tester.tap(find.text('加载更多（20/21）'));
      await tester.pumpAndSettle();
      expect(api.paths[1], api.paths[2]);
      expect(find.text('测量时间 2020-01-01T00:00:00Z'), findsOneWidget);
      expect(tester.takeException(), isNull);
      await tester.pumpWidget(const SizedBox());
      app.dispose();
      api.close();
    },
  );

  testWidgets(
    'a late page cannot reintroduce history after privacy generation changes',
    (tester) async {
      final api = PagedMeasurementApi()..moreResult = Completer<Json>();
      final app = AppController(api, MemoryDevice());
      await tester.pumpWidget(host(app));
      await tester.pumpAndSettle();
      await reveal(tester, find.text('加载更多（20/21）'));
      await tester.tap(find.text('加载更多（20/21）'));
      await tester.pump();
      app.snapshotGeneration++;
      api.moreResult!.complete(api.page(true));
      await tester.pumpAndSettle();
      expect(find.textContaining('测量时间 2020-'), findsNothing);
      expect(find.text('加载更多（20/21）'), findsNothing);
      expect(tester.takeException(), isNull);
      await tester.pumpWidget(const SizedBox());
      app.dispose();
      api.close();
    },
  );
}
