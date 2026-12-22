import 'dart:convert';
import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:nutripulse/core/api.dart';
import 'package:nutripulse/core/app_scope.dart';
import 'package:nutripulse/core/data.dart';
import 'package:nutripulse/features/profile/provenance_page.dart';
import 'package:nutripulse/ui/design.dart';
import 'app_test.dart' show MemoryDevice;

const _version =
    'aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa';
const _changed =
    'bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb';
Json field({
  String key = 'profile.height_cm',
  String label = '身高',
  dynamic value = 175,
  bool canReview = true,
  String source = 'manual',
}) => {
  'field': key,
  'label': label,
  'group': '基础档案',
  'value': value,
  'unit': 'cm',
  'can_review': canReview,
  'metadata': {
    'source': source,
    'source_ref': null,
    'effective_at': '2026-11-01T01:00:00Z',
    'updated_at': '2026-11-01T01:00:00Z',
    'verification': value == null ? 'not_set' : 'unverified',
    'reviewed_at': null,
    'time_issue': null,
    'version': _version,
  },
};

class FieldsApi extends ApiClient {
  Json state = {
    'version': '1:0',
    'items': [field()],
    'calculation': <String, dynamic>{
      'id': 'old-target',
      'effective_from': '2026-11-01',
      'created_at': '2026-11-01T02:00:00Z',
      'fields': [field(value: 170, canReview: false)],
      'inputs': {'height_cm': 170},
    },
  };
  Json? submitted;
  bool conflict = false, invalid = false, historyChanged = false;
  int reads = 0;
  @override
  Future<Json> get(String path) async {
    if (path == '/profile/fields') {
      reads++;
      final result = object(jsonDecode(jsonEncode(state)));
      if (invalid) {
        (result['items'] as List).first['metadata'] = {'version': 42};
      }
      return result;
    }
    if (path.startsWith('/profile/fields/history?')) {
      final offset = int.parse(Uri.parse(path).queryParameters['offset']!);
      return {
        'field': 'profile.height_cm',
        'version': historyChanged ? _changed : _version,
        'total': 21,
        'limit': 20,
        'offset': offset,
        'items': [
          for (var i = offset; i < (offset == 0 ? 20 : 21); i++)
            field(label: '身高记录 $i', value: 175 - i),
        ],
      };
    }
    throw StateError('Unexpected GET $path');
  }

  @override
  Future<Json> post(String path, [Json? data, String? key]) async {
    if (path != '/profile/fields/review') {
      throw StateError('Unexpected POST $path');
    }
    submitted = object(jsonDecode(jsonEncode(data)));
    if (conflict) {
      throw ApiException(
        '字段已变化，请重新读取后核对',
        code: 'VERSION_CONFLICT',
        status: 409,
      );
    }
    final row = (state['items'] as List).first as Json;
    final meta = row['metadata'] as Json;
    meta['verification'] = data!['action'] == 'review'
        ? 'user_reviewed'
        : 'unverified';
    meta['version'] = _changed;
    meta['reviewed_at'] = data['action'] == 'review'
        ? '2026-11-02T01:00:00Z'
        : null;
    return object(jsonDecode(jsonEncode(state)));
  }
}

class HistoryApi extends FieldsApi {
  @override
  Future<Json> get(String path) async {
    final result = await super.get(path);
    if (path.contains('/history?')) {
      for (final row in result['items'] as List) {
        row['event_type'] = 'value_changed';
        row['recorded_at'] = '2026-11-01T00:00:00Z';
      }
    }
    return result;
  }
}

Widget host(FieldsApi api, {Widget child = const ProvenancePage()}) => AppScope(
  controller: AppController(api, MemoryDevice()),
  child: MaterialApp(theme: appTheme(), home: child),
);

Future<void> tap(WidgetTester tester, String text) async {
  final finder = find.text(text);
  if (finder.evaluate().isEmpty) {
    tester
        .state<ScrollableState>(find.byType(Scrollable).first)
        .position
        .jumpTo(0);
    await tester.pumpAndSettle();
    await tester.scrollUntilVisible(
      finder,
      600,
      scrollable: find.byType(Scrollable).first,
      maxScrolls: 100,
    );
  }
  await tester.ensureVisible(finder);
  await tester.pumpAndSettle();
  await tester.tap(finder);
  await tester.pumpAndSettle();
}

void main() {
  testWidgets(
    'review cancellation and exact versions preserve the historical target',
    (tester) async {
      final api = FieldsApi();
      await tester.pumpWidget(host(api));
      await tester.pumpAndSettle();
      await tap(tester, '复核此字段');
      await tap(tester, '取消');
      expect(api.submitted, isNull);
      await tap(tester, '复核此字段');
      await tap(tester, '确认');
      expect(api.submitted, {
        'version': '1:0',
        'field': 'profile.height_cm',
        'field_version': _version,
        'action': 'review',
      });
      expect(find.text('状态：用户已复核'), findsOneWidget);
      await tap(tester, '当前目标的历史依据');
      expect(find.text('170 cm'), findsOneWidget);
      expect(find.text('状态：未复核'), findsOneWidget);
      expect(find.text('复核此字段'), findsNothing);
      await tester.pumpWidget(const SizedBox());
      api.close();
    },
  );

  testWidgets(
    'a stale review keeps displayed values and requires explicit reload',
    (tester) async {
      final api = FieldsApi()..conflict = true;
      await tester.pumpWidget(host(api));
      await tester.pumpAndSettle();
      await tap(tester, '复核此字段');
      await tap(tester, '确认');
      expect(find.textContaining('字段已变化'), findsOneWidget);
      expect(find.text('175 cm'), findsOneWidget);
      expect(api.reads, 1);
      expect(
        tester
            .widget<TextButton>(find.widgetWithText(TextButton, '复核此字段'))
            .onPressed,
        isNull,
      );
      api.conflict = false;
      await tap(tester, '重新读取字段状态');
      expect(api.reads, 2);
      expect(
        tester
            .widget<TextButton>(find.widgetWithText(TextButton, '复核此字段'))
            .onPressed,
        isNotNull,
      );
      await tester.pumpWidget(const SizedBox());
      api.close();
    },
  );

  testWidgets(
    'unknown legacy source and missing values stay explicit and outputs are read only',
    (tester) async {
      final api = FieldsApi();
      api.state['items'] = [
        field(source: 'legacy_unknown', canReview: false, value: null),
      ];
      (api.state['items'] as List).first['metadata']['effective_at'] = null;
      (api.state['calculation'] as Json)['fields'] = null;
      await tester.pumpWidget(host(api));
      await tester.pumpAndSettle();
      expect(find.text('来源：历史来源未记录'), findsOneWidget);
      expect(find.text('生效：未记录，不能推定'), findsOneWidget);
      expect(find.text('复核此字段'), findsNothing);
      await tap(tester, '当前目标的历史依据');
      expect(find.textContaining('此历史目标未记录逐字段来源'), findsOneWidget);
      expect(find.text('175 cm'), findsNothing);
      await tester.pumpWidget(const SizedBox());
      api.close();
    },
  );

  testWidgets(
    'invalid metadata is rejected before any review becomes available',
    (tester) async {
      final api = FieldsApi()..invalid = true;
      await tester.pumpWidget(host(api));
      await tester.pumpAndSettle();
      expect(find.textContaining('字段来源或版本无效'), findsOneWidget);
      expect(find.text('复核此字段'), findsNothing);
      expect(api.submitted, isNull);
      await tester.pumpWidget(const SizedBox());
      api.close();
    },
  );

  testWidgets(
    'history paginates and refuses mixed versions after a concurrent change',
    (tester) async {
      final api = HistoryApi();
      await tester.pumpWidget(
        host(
          api,
          child: const FieldHistoryPage(
            field: 'profile.height_cm',
            label: '身高',
          ),
        ),
      );
      await tester.pumpAndSettle();
      await tap(tester, '加载更多历史（20/21）');
      expect(find.text('加载更多历史（20/21）'), findsNothing);
      final list = find.byType(Scrollable).first;
      await tester.scrollUntilVisible(
        find.text('身高记录 20'),
        600,
        scrollable: list,
        maxScrolls: 50,
      );
      expect(find.text('身高记录 20'), findsOneWidget);
      await tap(tester, '重新读取历史');
      api.historyChanged = true;
      await tap(tester, '加载更多历史（20/21）');
      tester
          .state<ScrollableState>(find.byType(Scrollable).first)
          .position
          .jumpTo(0);
      await tester.pumpAndSettle();
      expect(find.textContaining('字段历史已变化'), findsOneWidget);
      expect(find.text('身高记录 20'), findsNothing);
      await tester.pumpWidget(const SizedBox());
      api.close();
    },
  );

  testWidgets('source details fit a narrow screen with enlarged text', (
    tester,
  ) async {
    tester.view.physicalSize = const Size(320, 1000);
    tester.view.devicePixelRatio = 1;
    addTearDown(tester.view.resetPhysicalSize);
    addTearDown(tester.view.resetDevicePixelRatio);
    final api = FieldsApi();
    await tester.pumpWidget(
      host(
        api,
        child: const MediaQuery(
          data: MediaQueryData(
            size: Size(320, 1000),
            textScaler: TextScaler.linear(1.5),
          ),
          child: ProvenancePage(),
        ),
      ),
    );
    await tester.pumpAndSettle();
    await tap(tester, '查看版本与来源标识');
    expect(tester.takeException(), isNull);
    await tap(tester, '复核此字段');
    expect(tester.takeException(), isNull);
    await tap(tester, '取消');
    await tester.pumpWidget(const SizedBox());
    api.close();
  });
}
