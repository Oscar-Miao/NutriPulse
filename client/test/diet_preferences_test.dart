import 'dart:convert';
import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:nutripulse/core/api.dart';
import 'package:nutripulse/core/app_scope.dart';
import 'package:nutripulse/core/data.dart';
import 'package:nutripulse/features/profile/diet_preferences_page.dart';
import 'package:nutripulse/ui/design.dart';
import 'app_test.dart' show MemoryDevice;

const fingerprint =
    'aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa';
Json clone(Json value) => object(jsonDecode(jsonEncode(value)));

class DietaryApi extends ApiClient {
  Json state = {
    'preferences_version': '1:1',
    'allergies': ['milk'],
    'allergy_severities': {'milk': 'severe'},
    'restrictions': [],
    'preferences': [
      {'category': 'dislike_food', 'value_code': 'tofu', 'weight': 1},
    ],
    'dining': {
      'max_cost_cny': 20,
      'max_cook_minutes': 30,
      'flavors': ['清淡'],
      'flavor_weights': {'清淡': 1},
      'preferred_scenario': 'self_cook',
    },
  };
  final catalog = <String, dynamic>{
    'allergens': {'peanut': '花生', 'milk': '牛奶/乳制品'},
    'severities': {
      'unknown': '未分级/不确定',
      'mild': '轻度（自报）',
      'moderate': '中度（自报）',
      'severe': '重度（自报）',
    },
    'restrictions': {'vegan': '纯素', 'no_beef': '不吃牛肉', 'halal': '清真认证要求'},
    'foods': {'rice': '米饭', 'beef': '瘦牛肉'},
    'flavors': ['清淡', '咸鲜', '甜口', '香辣'],
    'preference_categories': {
      'like_food': {
        'label': '喜欢食材',
        'values': {'tofu': '豆腐', 'chicken': '鸡胸肉'},
      },
      'dislike_food': {
        'label': '不喜欢食材（软偏好）',
        'values': {'tofu': '豆腐', 'chicken': '鸡胸肉'},
      },
      'cuisine': {
        'label': '菜系',
        'values': {'chinese_home': '中式家常', 'western': '西式简餐'},
      },
      'spice': {
        'label': '辣度',
        'values': {'none': '不辣', 'hot': '重辣'},
      },
      'scenario': {
        'label': '场景优先级',
        'values': {'takeout': '外卖', 'self_cook': '自己下厨'},
      },
    },
  };
  final previews = <Json>[], writes = <Json>[];
  bool invalidPreview = false, invalidState = false;
  int reads = 0;
  @override
  Future<Json> get(String path) async {
    if (path == '/preferences/catalog') return clone(catalog);
    if (path == '/profile') {
      reads++;
      final result = clone(state);
      if (invalidState) result['allergy_severities'] = {'milk': 'unsupported'};
      return result;
    }
    throw StateError('Unexpected GET $path');
  }

  @override
  Future<Json> post(String path, [Json? data, String? key]) async {
    if (path != '/preferences/preview') {
      throw StateError('Unexpected POST $path');
    }
    previews.add(clone(data!));
    if (data['version'] != state['preferences_version']) {
      throw ApiException('限制已变化，请重新读取', code: 'VERSION_CONFLICT', status: 409);
    }
    if ((data['restrictions'] as List).contains('未知词')) {
      throw ApiException('无法映射到支持的标签');
    }
    final values = clone(data);
    values['restrictions'] = [
      for (final raw in data['restrictions'] as List)
        raw == '米饭' ? 'rice' : raw,
    ];
    return {
      'values': values,
      'input_fingerprint': fingerprint,
      'mappings': [
        for (final raw in data['restrictions'] as List)
          {
            'kind': 'restriction',
            'raw': raw,
            'code': raw == '米饭' ? 'rice' : raw,
            'label': raw,
          },
      ],
      'warnings': invalidPreview ? null : ['所有等级均为硬约束；当前目录未核实餐厅交叉接触。'],
    };
  }

  @override
  Future<Json> put(String path, Json data) async {
    if (path != '/preferences') throw StateError('Unexpected PUT $path');
    writes.add(clone(data));
    if (data['version'] != state['preferences_version']) {
      throw ApiException('限制已变化，请重新读取', code: 'VERSION_CONFLICT', status: 409);
    }
    state = clone(data)..remove('preview_fingerprint');
    state['preferences_version'] = '1:2';
    return clone(state);
  }
}

Widget host(DietaryApi api, {bool enlarged = false}) => AppScope(
  controller: AppController(api, MemoryDevice()),
  child: MaterialApp(
    theme: appTheme(),
    home: Builder(
      builder: (context) => Scaffold(
        body: TextButton(
          onPressed: () => Navigator.push(
            context,
            MaterialPageRoute(
              builder: (_) => enlarged
                  ? const MediaQuery(
                      data: MediaQueryData(
                        size: Size(320, 1000),
                        textScaler: TextScaler.linear(1.5),
                      ),
                      child: DietPreferencesPage(),
                    )
                  : const DietPreferencesPage(),
            ),
          ),
          child: const Text('打开饮食设置'),
        ),
      ),
    ),
  ),
);

Future<void> tap(WidgetTester tester, String label) async {
  final finder = find.text(label);
  if (finder.evaluate().isEmpty) {
    tester
        .state<ScrollableState>(find.byType(Scrollable).first)
        .position
        .jumpTo(0);
    await tester.pumpAndSettle();
    await tester.scrollUntilVisible(
      finder,
      500,
      maxScrolls: 50,
      scrollable: find.byType(Scrollable).first,
    );
  }
  await tester.ensureVisible(finder.last);
  await tester.pumpAndSettle();
  await tester.tap(finder.last);
  await tester.pumpAndSettle();
}

Future<void> open(
  WidgetTester tester,
  DietaryApi api, {
  bool enlarged = false,
}) async {
  await tester.pumpWidget(host(api, enlarged: enlarged));
  await tester.pumpAndSettle();
  await tap(tester, '打开饮食设置');
}

Future<void> enter(WidgetTester tester, String label, String text) async {
  final finder = find.widgetWithText(TextFormField, label);
  await tester.ensureVisible(finder);
  await tester.pumpAndSettle();
  await tester.enterText(finder, text);
  await tester.pumpAndSettle();
}

const restrictionsLabel = '忌口或模式，逗号分隔';

Future<void> choose(WidgetTester tester, String label, String option) async {
  final field = find
      .widgetWithText(DropdownButtonFormField<String>, label)
      .last;
  await tester.ensureVisible(field);
  await tester.pumpAndSettle();
  await tester.tap(field);
  await tester.pumpAndSettle();
  await tester.tap(find.text(option).last);
  await tester.pumpAndSettle();
}

void main() {
  testWidgets(
    'multiple typed priorities and precise flavor weights are reviewed and saved',
    (tester) async {
      final api = DietaryApi();
      await open(tester, api);
      await tap(tester, '添加加权偏好');
      await choose(tester, '偏好类别', '菜系');
      await choose(tester, '偏好标签', '西式简餐');
      final weight = find.widgetWithText(TextFormField, '优先权重（-1 至 1）').last;
      await tester.ensureVisible(weight);
      await tester.enterText(weight, '-0.625');
      await enter(tester, '清淡 · 口味权重', '0.375');
      await choose(tester, '默认用餐场景', '按偏好跨场景');
      await tap(tester, '预览限制并确认');
      expect(find.textContaining('菜系：西式简餐 · 权重 -0.625'), findsOneWidget);
      await tap(tester, '确认保存');
      expect((api.writes.single['preferences'] as List).last, {
        'category': 'cuisine',
        'value_code': 'western',
        'weight': -.625,
      });
      expect(api.writes.single.obj('dining')['flavor_weights'], {'清淡': .375});
      expect(api.writes.single.obj('dining')['preferred_scenario'], 'any');
      await tester.pumpWidget(const SizedBox());
      api.close();
    },
  );

  testWidgets(
    'incomplete new priority does not reach preview or get a silent default',
    (tester) async {
      final api = DietaryApi();
      await open(tester, api);
      await tap(tester, '添加加权偏好');
      await choose(tester, '偏好类别', '辣度');
      await tap(tester, '预览限制并确认');
      expect(api.previews, isEmpty);
      expect(api.writes, isEmpty);
      expect(find.text('请选择支持的偏好标签'), findsOneWidget);
      expect(find.text('请输入 -1 至 1 的有限数值'), findsOneWidget);
      await tester.pumpWidget(const SizedBox());
      api.close();
    },
  );

  testWidgets(
    'unsupported historical category stays visible until explicitly resolved',
    (tester) async {
      final api = DietaryApi();
      api.state['preferences'] = [
        {'category': 'old-category', 'value_code': 'old-code', 'weight': .375},
      ];
      await open(tester, api);
      await tap(tester, '预览限制并确认');
      expect(find.textContaining('原类别 old-category 未支持'), findsOneWidget);
      expect(api.previews, isEmpty);
      final remove = find.byTooltip('移除此条偏好');
      await tester.ensureVisible(remove);
      await tester.tap(remove);
      await tester.pumpAndSettle();
      await tap(tester, '预览限制并确认');
      expect(api.previews.single['preferences'], isEmpty);
      await tap(tester, '取消');
      expect(api.writes, isEmpty);
      await tester.pumpWidget(const SizedBox());
      api.close();
    },
  );

  testWidgets(
    'nonstandard fractional priority is preserved without rounding on reload',
    (tester) async {
      final api = DietaryApi();
      api.state['preferences'] = [
        {'category': 'cuisine', 'value_code': 'western', 'weight': .375},
      ];
      await open(tester, api);
      await tap(tester, '预览限制并确认');
      expect(
        (api.previews.single['preferences'] as List).single['weight'],
        .375,
      );
      await tap(tester, '取消');
      await tap(tester, '重新读取并替换表单');
      await tap(tester, '确认');
      await tap(tester, '预览限制并确认');
      expect((api.previews.last['preferences'] as List).single['weight'], .375);
      await tap(tester, '取消');
      await tester.pumpWidget(const SizedBox());
      api.close();
    },
  );

  testWidgets('newly selected flavor requires a declared weight', (
    tester,
  ) async {
    final api = DietaryApi();
    await open(tester, api);
    await tap(tester, '香辣');
    await tap(tester, '预览限制并确认');
    expect(api.previews, isEmpty);
    await enter(tester, '香辣 · 口味权重', '-0.25');
    await tap(tester, '预览限制并确认');
    expect(api.previews.single.obj('dining')['flavor_weights'], {
      '清淡': 1.0,
      '香辣': -.25,
    });
    await tap(tester, '取消');
    await tester.pumpWidget(const SizedBox());
    api.close();
  });
  testWidgets(
    'loaded grades are explicit and a new allergen is ungraded rather than mild',
    (tester) async {
      final api = DietaryApi();
      await open(tester, api);
      expect(find.text('重度（自报）'), findsOneWidget);
      await tap(tester, '花生');
      expect(find.text('未分级/不确定'), findsOneWidget);
      await tap(tester, '预览限制并确认');
      expect(api.previews.single['allergy_severities'], {
        'milk': 'severe',
        'peanut': 'unknown',
      });
      expect(find.textContaining('花生：未分级/不确定'), findsOneWidget);
      await tap(tester, '确认保存');
      expect(api.writes.single['preview_fingerprint'], fingerprint);
      expect(api.writes.single['allergy_severities'], {
        'milk': 'severe',
        'peanut': 'unknown',
      });
      expect(
        (api.writes.single['preferences'] as List).single['value_code'],
        'tofu',
      );
      expect(find.text('打开饮食设置'), findsOneWidget);
      await tester.pumpWidget(const SizedBox());
      api.close();
    },
  );

  testWidgets(
    'mapping cancellation preserves the typed draft and never writes',
    (tester) async {
      final api = DietaryApi();
      await open(tester, api);
      await enter(tester, restrictionsLabel, '米饭');
      await tap(tester, '预览限制并确认');
      expect(find.textContaining('忌口：米饭 → 米饭'), findsOneWidget);
      expect(api.writes, isEmpty);
      await tap(tester, '取消');
      expect(
        tester
            .widget<TextFormField>(
              find.widgetWithText(TextFormField, restrictionsLabel),
            )
            .controller!
            .text,
        '米饭',
      );
      expect(api.writes, isEmpty);
      expect(api.previews.length, 1);
      await tester.pumpWidget(const SizedBox());
      api.close();
    },
  );

  testWidgets(
    'a change during confirmation keeps the form and requires explicit reload',
    (tester) async {
      final api = DietaryApi();
      await open(tester, api);
      await enter(tester, restrictionsLabel, '米饭');
      await tap(tester, '预览限制并确认');
      api.state['preferences_version'] = '1:2';
      await tap(tester, '确认保存');
      expect(find.textContaining('限制已变化'), findsWidgets);
      expect(api.previews.length, 1);
      expect(api.writes.length, 1);
      expect(api.reads, 1);
      expect(
        tester
            .widget<TextFormField>(
              find.widgetWithText(TextFormField, restrictionsLabel),
            )
            .controller!
            .text,
        '米饭',
      );
      expect(
        tester
            .widget<FilledButton>(find.widgetWithText(FilledButton, '预览限制并确认'))
            .onPressed,
        isNull,
      );
      await tap(tester, '重新读取并替换表单');
      await tap(tester, '取消');
      expect(api.reads, 1);
      await tester.pumpWidget(const SizedBox());
      api.close();
    },
  );

  testWidgets(
    'explicit reload replaces grades and refreshes hidden ranking preferences',
    (tester) async {
      final api = DietaryApi();
      await open(tester, api);
      api.state = clone(api.state)
        ..addAll({
          'preferences_version': '1:2',
          'allergy_severities': {'milk': 'moderate'},
          'preferences': [
            {'category': 'like_food', 'value_code': 'chicken', 'weight': 1},
          ],
        });
      await tap(tester, '重新读取并替换表单');
      await tap(tester, '确认');
      expect(find.text('中度（自报）'), findsOneWidget);
      await tap(tester, '预览限制并确认');
      await tap(tester, '确认保存');
      expect(api.writes.single['version'], '1:2');
      expect(
        (api.writes.single['preferences'] as List).single['value_code'],
        'chicken',
      );
      expect(api.writes.single['allergy_severities'], {'milk': 'moderate'});
      await tester.pumpWidget(const SizedBox());
      api.close();
    },
  );

  testWidgets('malformed preview cannot become a confirmable mapping', (
    tester,
  ) async {
    final api = DietaryApi()..invalidPreview = true;
    await open(tester, api);
    await tap(tester, '预览限制并确认');
    expect(find.textContaining('限制映射预览无效'), findsWidgets);
    expect(find.text('确认保存'), findsNothing);
    expect(api.writes, isEmpty);
    await tester.pumpWidget(const SizedBox());
    api.close();
  });

  testWidgets(
    'unmapped restriction remains visible after rejection without automatic retry',
    (tester) async {
      final api = DietaryApi();
      await open(tester, api);
      await enter(tester, restrictionsLabel, '未知词');
      await tap(tester, '预览限制并确认');
      expect(find.textContaining('无法映射'), findsWidgets);
      expect(api.previews.length, 1);
      expect(api.writes, isEmpty);
      expect(
        tester
            .widget<TextFormField>(
              find.widgetWithText(TextFormField, restrictionsLabel),
            )
            .controller!
            .text,
        '未知词',
      );
      await tester.pumpWidget(const SizedBox());
      api.close();
    },
  );

  testWidgets('fractional cooking minutes fail before any preview request', (
    tester,
  ) async {
    final api = DietaryApi();
    await open(tester, api);
    await enter(tester, '最长烹饪分钟（可留空）', '8.5');
    await tap(tester, '预览限制并确认');
    expect(find.text('请输入 5–240 的整数分钟或留空'), findsOneWidget);
    expect(api.previews, isEmpty);
    await tester.pumpWidget(const SizedBox());
    api.close();
  });

  testWidgets(
    'invalid stored grade is an error and never silently converted to unknown',
    (tester) async {
      final api = DietaryApi()..invalidState = true;
      await open(tester, api);
      expect(find.textContaining('饮食限制或分级响应无效'), findsOneWidget);
      expect(find.text('预览限制并确认'), findsNothing);
      expect(api.previews, isEmpty);
      api.invalidState = false;
      await tap(tester, '重新读取并替换表单');
      expect(find.text('重度（自报）'), findsOneWidget);
      await tester.pumpWidget(const SizedBox());
      api.close();
    },
  );

  testWidgets('allergen grades and confirmation fit a narrow enlarged layout', (
    tester,
  ) async {
    tester.view.physicalSize = const Size(320, 1000);
    tester.view.devicePixelRatio = 1;
    addTearDown(tester.view.resetPhysicalSize);
    addTearDown(tester.view.resetDevicePixelRatio);
    final api = DietaryApi();
    await open(tester, api, enlarged: true);
    await tap(tester, '花生');
    await tap(tester, '预览限制并确认');
    expect(tester.takeException(), isNull);
    await tap(tester, '取消');
    expect(tester.takeException(), isNull);
    await tester.pumpWidget(const SizedBox());
    api.close();
  });
}
