import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:nutripulse/core/api.dart';
import 'package:nutripulse/core/app_scope.dart';
import 'package:nutripulse/core/data.dart';
import 'package:nutripulse/features/diet/diet_page.dart';
import 'package:nutripulse/features/diet/meal_editor.dart';
import 'package:nutripulse/ui/design.dart';
import 'package:nutripulse/ui/forms.dart';
import 'app_test.dart' show FixtureApi, MemoryDevice;

class LedgerApi extends FixtureApi {
  int waterMl = 0, waterRevision = 0, edits = 0, mealReads = 0;
  bool failReload = false;
  Json mealCopy() => {
    ...meal,
    'items': meal.rows('items').map((item) => {...item}).toList(),
  };
  @override
  Future<Json> request(
    String method,
    String path, {
    Json? data,
    String? key,
  }) async {
    if (path == '/meals/meal1') {
      calls.add({'method': method, 'path': path, 'data': data});
      if (method == 'GET') {
        mealReads++;
        if (failReload) throw ApiException('电脑连接中断', code: 'CONNECTION_ERROR');
        return mealCopy();
      }
      edits++;
      if (data!['version'] != meal['version']) {
        throw ApiException(
          '餐食已变化，请读取最新记录',
          code: 'VERSION_CONFLICT',
          status: 409,
        );
      }
      meal.addAll(data);
      meal['version'] = '1:${int.parse(meal.s('version').split(':').last) + 1}';
      return mealCopy();
    }
    if (path.startsWith('/water-logs/days/')) {
      calls.add({'method': method, 'path': path, 'data': data});
      if (method == 'PUT') {
        if (data!['version'] != '1:$waterRevision') {
          throw ApiException(
            '当日饮水已变化，请读取最新总量',
            code: 'VERSION_CONFLICT',
            status: 409,
          );
        }
        waterMl = data['total_ml'] as int;
        waterRevision++;
      }
      return {'total_ml': waterMl, 'version': '1:$waterRevision'};
    }
    final result = await super.request(method, path, data: data, key: key);
    if (path.startsWith('/nutrition/days/')) {
      result['summary'] = {
        ...result.obj('summary'),
        'water_ml': waterMl,
        'water_version': '1:$waterRevision',
      };
      result['meals'] = [mealCopy()];
    }
    return result;
  }
}

Widget host(AppController app, Widget child) => AppScope(
  controller: app,
  child: MaterialApp(
    theme: appTheme(),
    home: Scaffold(body: child),
  ),
);

Finder foodName() => find.widgetWithText(TextFormField, '食物名称');

void main() {
  testWidgets(
    'meal conflict preserves input; confirmed reload uses the latest fields and version',
    (tester) async {
      final api = LedgerApi();
      final app = AppController(api, MemoryDevice());
      await tester.pumpWidget(
        host(
          app,
          MealEditor(
            date: today(),
            mealType: 'breakfast',
            original: api.mealCopy(),
          ),
        ),
      );
      await tester.enterText(foodName(), '尚未保存的输入');
      api.meal['items'] = [
        {'display_name': '另一台设备的新餐食', 'amount': 2, 'unit': '份', 'kcal': 500},
      ];
      api.meal['status'] = 'CONSUMED';
      api.meal['version'] = '1:2';
      await tester.tap(find.text('确认并保存'));
      await tester.pumpAndSettle();
      expect(api.edits, 1);
      expect(find.text('尚未保存的输入'), findsOneWidget);
      await tester.tap(find.text('重新读取并替换表单'));
      await tester.pumpAndSettle();
      await tester.tap(find.text('取消'));
      await tester.pumpAndSettle();
      expect(api.mealReads, 0);
      expect(find.text('尚未保存的输入'), findsOneWidget);
      await tester.tap(find.text('重新读取并替换表单'));
      await tester.pumpAndSettle();
      await tester.tap(find.text('确认'));
      await tester.pumpAndSettle();
      expect(find.text('另一台设备的新餐食'), findsOneWidget);
      expect(find.text('已吃过'), findsOneWidget);
      expect(find.text('份'), findsOneWidget);
      expect(api.edits, 1);
      await tester.tap(find.text('确认并保存'));
      await tester.pumpAndSettle();
      expect(api.edits, 2);
      expect(api.calls.last['data']['version'], '1:2');
      expect(api.meal.rows('items').first['display_name'], '另一台设备的新餐食');
      await tester.pumpWidget(const SizedBox());
      api.close();
    },
  );

  testWidgets(
    'failed meal reload retains the draft and never retries a rejected write',
    (tester) async {
      final api = LedgerApi();
      final app = AppController(api, MemoryDevice());
      await tester.pumpWidget(
        host(
          app,
          MealEditor(
            date: today(),
            mealType: 'breakfast',
            original: api.mealCopy(),
          ),
        ),
      );
      await tester.enterText(foodName(), '保留的草稿');
      api.meal['version'] = '1:2';
      await tester.tap(find.text('确认并保存'));
      await tester.pumpAndSettle();
      api.failReload = true;
      await tester.tap(find.text('重新读取并替换表单'));
      await tester.pumpAndSettle();
      await tester.tap(find.text('确认'));
      await tester.pumpAndSettle();
      expect(find.text('保留的草稿'), findsOneWidget);
      expect(find.text('电脑连接中断'), findsOneWidget);
      await tester.pump(const Duration(seconds: 30));
      expect(api.edits, 1);
      expect(tester.takeException(), isNull);
      await tester.pumpWidget(const SizedBox());
      api.close();
    },
  );

  testWidgets(
    'water correction cannot replace a newer addition until the user reloads',
    (tester) async {
      final api = LedgerApi();
      final app = AppController(api, MemoryDevice());
      await tester.pumpWidget(host(app, const DietPage()));
      await tester.pumpAndSettle();
      await tester.scrollUntilVisible(find.text('修正总量'), 250);
      await tester.pumpAndSettle();
      await tester.tap(find.text('修正总量'));
      await tester.pumpAndSettle();
      final field = find.widgetWithText(TextFormField, '当日总量 ml');
      await tester.enterText(field, '100');
      api.waterMl = 500;
      api.waterRevision = 1;
      await tester.tap(find.text('保存').last);
      await tester.pumpAndSettle();
      expect(api.waterMl, 500);
      expect(find.text('100'), findsOneWidget);
      await tester.tap(find.text('重新读取并替换表单'));
      await tester.pumpAndSettle();
      await tester.tap(find.text('确认'));
      await tester.pumpAndSettle();
      expect(tester.widget<TextFormField>(field).controller!.text, '500');
      await tester.enterText(field, '550');
      await tester.tap(find.text('保存').last);
      await tester.pumpAndSettle();
      expect(api.waterMl, 550);
      final writes = api.calls
          .where((call) => call['method'] == 'PUT')
          .toList();
      expect(writes.length, 2);
      expect(writes.first['data']['version'], '1:0');
      expect(writes.last['data']['version'], '1:1');
      await tester.pumpWidget(const SizedBox());
      api.close();
    },
  );

  testWidgets(
    'quick meal confirmation offers a refresh without resending a stale write',
    (tester) async {
      final api = LedgerApi();
      final app = AppController(api, MemoryDevice());
      await tester.pumpWidget(host(app, const DietPage()));
      await tester.pumpAndSettle();
      api.meal['status'] = 'CONSUMED';
      api.meal['version'] = '1:2';
      await tester.scrollUntilVisible(find.text('确认吃过'), 250);
      await tester.ensureVisible(find.text('确认吃过'));
      await tester.pumpAndSettle();
      await tester.tap(find.text('确认吃过'));
      await tester.pumpAndSettle();
      expect(api.edits, 1);
      expect(find.text('读取最新数据'), findsOneWidget);
      await tester.tap(find.text('读取最新数据'));
      await tester.pumpAndSettle();
      expect(api.edits, 1);
      expect(find.text('确认吃过'), findsNothing);
      await tester.pumpWidget(const SizedBox());
      api.close();
    },
  );

  testWidgets(
    'meal conflict controls fit a narrow display with enlarged text',
    (tester) async {
      tester.view.physicalSize = const Size(320, 800);
      tester.view.devicePixelRatio = 1;
      addTearDown(tester.view.resetPhysicalSize);
      addTearDown(tester.view.resetDevicePixelRatio);
      final api = LedgerApi();
      final app = AppController(api, MemoryDevice());
      await tester.pumpWidget(
        host(
          app,
          MediaQuery(
            data: const MediaQueryData(
              size: Size(320, 800),
              textScaler: TextScaler.linear(1.4),
            ),
            child: MealEditor(
              date: today(),
              mealType: 'breakfast',
              original: api.mealCopy(),
            ),
          ),
        ),
      );
      api.meal['version'] = '1:2';
      await tester.tap(find.text('确认并保存'));
      await tester.pumpAndSettle();
      expect(find.text('重新读取并替换表单'), findsOneWidget);
      expect(tester.takeException(), isNull);
      await tester.pumpWidget(const SizedBox());
      api.close();
    },
  );

  testWidgets(
    'reloading a conflicted choice field updates its visible selection',
    (tester) async {
      var reject = true;
      String? saved;
      await tester.pumpWidget(
        MaterialApp(
          home: Scaffold(
            body: EditorSheet(
              title: '编辑选择',
              button: '保存选择',
              fields: const [
                Field(
                  'choice',
                  '选择',
                  value: 'a',
                  choices: {'a': '原选择', 'b': '新选择'},
                ),
              ],
              save: (body) async {
                if (reject) {
                  throw ApiException(
                    '选择已改变',
                    code: 'VERSION_CONFLICT',
                    status: 409,
                  );
                }
                saved = body['choice'] as String;
              },
              reload: () async {
                reject = false;
                return {'choice': 'b'};
              },
            ),
          ),
        ),
      );
      await tester.tap(find.text('保存选择'));
      await tester.pumpAndSettle();
      await tester.tap(find.text('重新读取并替换表单'));
      await tester.pumpAndSettle();
      await tester.tap(find.text('确认'));
      await tester.pumpAndSettle();
      expect(find.text('新选择'), findsOneWidget);
      await tester.tap(find.text('保存选择'));
      await tester.pumpAndSettle();
      expect(saved, 'b');
    },
  );
}
