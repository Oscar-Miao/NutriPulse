import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:nutripulse/core/api.dart';
import 'package:nutripulse/core/app_scope.dart';
import 'package:nutripulse/features/profile/profile_page.dart';
import 'package:nutripulse/ui/design.dart';
import 'app_test.dart' show MemoryDevice;
import 'profile_conflict_test.dart' show ProfileApi, host, click;

Future<void> openHeight(
  WidgetTester tester,
  ProfileApi api,
  String value,
) async {
  await tester.pumpWidget(
    host(
      AppController(api, MemoryDevice()),
      (context) => editProfile(context, api.copy()),
    ),
  );
  await tester.tap(find.text('打开设置'));
  await tester.pumpAndSettle();
  final field = find.widgetWithText(TextFormField, '身高 cm');
  await tester.ensureVisible(field);
  await tester.enterText(field, value);
  await click(tester, '保存');
}

void main() {
  testWidgets(
    'canceling height review keeps the edited form and sends nothing',
    (tester) async {
      final api = ProfileApi();
      await openHeight(tester, api, '180');
      expect(find.text('请核对身高改动'), findsOneWidget);
      expect(find.textContaining('175 cm'), findsOneWidget);
      expect(find.textContaining('180.0 cm'), findsOneWidget);
      expect(api.writes, isEmpty);
      await tester.tap(find.text('取消'));
      await tester.pumpAndSettle();
      expect(find.text('身体基础信息'), findsOneWidget);
      expect(find.widgetWithText(TextFormField, '180'), findsOneWidget);
      await tester.pumpWidget(const SizedBox());
      api.close();
    },
  );

  testWidgets(
    'height review confirms the exact value without field verification claims',
    (tester) async {
      final api = ProfileApi();
      await openHeight(tester, api, '180.25');
      await tester.tap(find.text('已核对，保存原值'));
      await tester.pumpAndSettle();
      expect(api.writes.single['data']['height_cm'], 180.25);
      expect(api.writes.single['data']['height_reviewed'], true);
      expect(api.writes.single['data']['version'], '1:1');
      expect(api.profile.containsKey('height_reviewed'), false);
      await tester.pumpWidget(const SizedBox());
      api.close();
    },
  );

  testWidgets(
    'reload uses the latest original height and never carries over acknowledgment',
    (tester) async {
      final api = ProfileApi();
      await openHeight(tester, api, '180');
      api.profile.addAll({'height_cm': 190, 'version': '1:2'});
      await tester.tap(find.text('已核对，保存原值'));
      await tester.pumpAndSettle();
      expect(find.textContaining('其他位置变化'), findsOneWidget);
      await click(tester, '重新读取并替换表单');
      await tester.tap(find.text('确认'));
      await tester.pumpAndSettle();
      final field = find.widgetWithText(TextFormField, '身高 cm');
      await tester.ensureVisible(field);
      await tester.enterText(field, '185');
      await click(tester, '保存');
      expect(find.textContaining('190 cm'), findsOneWidget);
      expect(api.writes.length, 1);
      await tester.tap(find.text('已核对，保存原值'));
      await tester.pumpAndSettle();
      expect(api.writes.last['data']['version'], '1:2');
      expect(api.writes.last['data']['height_cm'], 185);
      await tester.pumpWidget(const SizedBox());
      api.close();
    },
  );

  testWidgets('height review stays scrollable at 320dp with enlarged text', (
    tester,
  ) async {
    tester.view.physicalSize = const Size(320, 800);
    tester.view.devicePixelRatio = 1;
    addTearDown(tester.view.resetPhysicalSize);
    addTearDown(tester.view.resetDevicePixelRatio);
    final api = ProfileApi();
    await tester.pumpWidget(
      AppScope(
        controller: AppController(api, MemoryDevice()),
        child: MaterialApp(
          theme: appTheme(),
          builder: (context, child) => MediaQuery(
            data: MediaQuery.of(
              context,
            ).copyWith(textScaler: const TextScaler.linear(1.5)),
            child: child!,
          ),
          home: Builder(
            builder: (context) => Scaffold(
              body: TextButton(
                onPressed: () => editProfile(context, api.copy()),
                child: const Text('打开设置'),
              ),
            ),
          ),
        ),
      ),
    );
    await tester.tap(find.text('打开设置'));
    await tester.pumpAndSettle();
    final field = find.widgetWithText(TextFormField, '身高 cm');
    await tester.ensureVisible(field);
    await tester.enterText(field, '180');
    await click(tester, '保存');
    expect(find.text('请核对身高改动'), findsOneWidget);
    expect(tester.takeException(), isNull);
    await tester.tap(find.text('取消'));
    await tester.pumpAndSettle();
    expect(api.writes, isEmpty);
    await tester.pumpWidget(const SizedBox());
    api.close();
  });

  test('height rule response must be explicit and usable', () {
    final api = ProfileApi();
    final invalid = api.copy()..remove('height_review_rule');
    expect(() => validateHeightReview(invalid), throwsA(isA<ApiException>()));
    final bad = api.copy();
    bad['height_review_rule']['difference_cm'] = true;
    expect(() => validateHeightReview(bad), throwsA(isA<ApiException>()));
    api.close();
  });
}
