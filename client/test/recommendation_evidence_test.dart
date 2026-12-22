import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:nutripulse/core/api.dart';
import 'package:nutripulse/core/data.dart';
import 'package:nutripulse/features/eat/recommendation_evidence.dart';
import 'package:nutripulse/ui/design.dart';

Json evidence() => {
  'ranking_version': 'recommend-v4-preferences-test',
  'scenario_mode': 'any',
  'recipe_features': {
    'cuisine_label': '西式简餐',
    'spice_label': null,
    'scenario_label': '自己下厨',
    'preference_metadata_source': 'synthetic-tags',
  },
  'score_components': {
    'macro': 50,
    'calorie': 80,
    'preference': 59.375,
    'stage': 70,
    'scenario': 50,
    'diversity': 100,
    'feedback': 100,
  },
  'scoring_weights': {
    'macro': .35,
    'calorie': .2,
    'preference': .15,
    'stage': .1,
    'scenario': .1,
    'diversity': .05,
    'feedback': .05,
  },
  'preference_evidence': [
    {
      'category': 'cuisine',
      'value_code': 'western',
      'label': '西式简餐',
      'weight': .375,
      'matched': true,
      'contribution': 9.375,
      'component': 'preference',
    },
    {
      'category': 'spice',
      'value_code': 'none',
      'label': '不辣',
      'weight': .5,
      'matched': null,
      'contribution': 0,
      'component': 'preference',
    },
  ],
};

Widget host(Json item, {bool enlarged = false}) => MaterialApp(
  theme: appTheme(),
  home: Scaffold(
    body: MediaQuery(
      data: MediaQueryData(
        size: const Size(320, 1000),
        textScaler: TextScaler.linear(enlarged ? 1.5 : 1),
      ),
      child: SingleChildScrollView(
        child: Padding(
          padding: const EdgeInsets.all(20),
          child: RecommendationEvidence(item: item),
        ),
      ),
    ),
  ),
);

void main() {
  testWidgets(
    'evidence displays frozen values and explicitly unknown recipe tags',
    (tester) async {
      final item = evidence();
      validateRecommendationEvidence([item]);
      await tester.pumpWidget(host(item));
      await tester.tap(find.text('匹配分与偏好依据'));
      await tester.pumpAndSettle();
      expect(find.textContaining('菜系：西式简餐 · 辣度：未记录'), findsOneWidget);
      expect(find.textContaining('标签未记录/未支持，未计分'), findsOneWidget);
      expect(find.textContaining('+9.375 分'), findsOneWidget);
      expect(
        find.textContaining('recommend-v4-preferences-test'),
        findsOneWidget,
      );
    },
  );
  testWidgets(
    'old recommendation does not invent metadata or zero-valued evidence',
    (tester) async {
      await tester.pumpWidget(
        host({
          'recipe_features': null,
          'preference_evidence': null,
          'score_components': null,
        }),
      );
      await tester.tap(find.text('匹配分与偏好依据'));
      await tester.pumpAndSettle();
      expect(find.textContaining('不能用当前目录补齐'), findsOneWidget);
      expect(find.textContaining('未记录逐项偏好匹配'), findsOneWidget);
      expect(find.textContaining('原始贡献'), findsNothing);
    },
  );
  test(
    'malformed external evidence cannot be shown as validated matching data',
    () {
      for (final bad in [
        evidence()..['preference_evidence'] = 'invalid',
        evidence()..['scoring_weights'] = {'macro': '0.35'},
        evidence()..['recipe_features'] = {'cuisine_label': 42},
      ]) {
        expect(
          () => validateRecommendationEvidence([bad]),
          throwsA(isA<ApiException>()),
        );
      }
    },
  );
  testWidgets('matching details fit a narrow screen with enlarged text', (
    tester,
  ) async {
    tester.view.physicalSize = const Size(320, 1000);
    tester.view.devicePixelRatio = 1;
    addTearDown(tester.view.resetPhysicalSize);
    addTearDown(tester.view.resetDevicePixelRatio);
    await tester.pumpWidget(host(evidence(), enlarged: true));
    await tester.tap(find.text('匹配分与偏好依据'));
    await tester.pumpAndSettle();
    expect(tester.takeException(), isNull);
  });
}
