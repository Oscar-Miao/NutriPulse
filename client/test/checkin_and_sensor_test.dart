import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:nutripulse/core/api.dart';
import 'package:nutripulse/core/app_scope.dart';
import 'package:nutripulse/core/data.dart';
import 'package:nutripulse/core/device_ports.dart';
import 'package:nutripulse/core/native_device.dart';
import 'package:nutripulse/features/diet/checkin_panel.dart';
import 'package:nutripulse/features/diet/decision_card_panel.dart';

class _StubHardwareSensor implements HardwareSensorPort {
  final int steps;
  _StubHardwareSensor(this.steps);

  @override
  String get platformLabel => 'Mock 硬件计步';

  @override
  bool get supportsHardwarePedometer => true;

  @override
  Future<HardwareStepReading> readTodaySteps({
    required Future<String?> Function(String key) readBaseline,
    required Future<void> Function(String key, String? value) writeBaseline,
  }) async => HardwareStepReading(
    steps: steps,
    source: 'mock_hardware',
    capturedAt: DateTime.utc(2026, 12, 24, 7, 0),
  );
}

class _FakeApi extends ApiClient {
  final List<(String, String, Json?)> calls = [];
  Json? checkinResponse;
  Json? cardResponse;

  @override
  Future<Json> request(
    String method,
    String path, {
    Json? data,
    String? key,
  }) async {
    calls.add((method, path, data));
    if (method == 'GET' && path.startsWith('/checkins/today')) {
      return {
        'checkin': checkinResponse,
        'allowed_tags': ['熬夜', '加班', '膝盖不适'],
      };
    }
    if (method == 'POST' && path == '/checkins/today') {
      checkinResponse = {
        'local_date': today(),
        'energy_level': data?['energy_level'] ?? 1,
        'energy_label': '疲惫/低电量',
        'tags': data?['tags'] ?? [],
        'weather': {'city': '深圳', 'condition': '小雨', 'temperature_c': 20.5},
      };
      return {'checkin': checkinResponse, 'card': cardResponse};
    }
    if (method == 'GET' && path.startsWith('/decision-cards/today')) {
      return cardResponse ?? {};
    }
    if (method == 'POST' && path == '/devices') {
      return {'id': '0123456789abcdef0123456789abcdef'};
    }
    if (method == 'POST' && path.endsWith('/samples')) {
      return {'imported': 1};
    }
    return {};
  }
}

void main() {
  testWidgets('CheckinPanel submits 1-second energy check-in and syncs hardware steps', (
    tester,
  ) async {
    final api = _FakeApi();
    final device = NativeDevice(hardwareSensor: _StubHardwareSensor(4321));
    final controller = AppController(api, device);

    await tester.pumpWidget(
      AppScope(
        controller: controller,
        child: MaterialApp(
          home: Scaffold(body: SingleChildScrollView(child: CheckinPanel(date: today()))),
        ),
      ),
    );
    await tester.pumpAndSettle();

    expect(find.text('1 秒状态感知'), findsOneWidget);
    await tester.tap(find.text('😴 疲惫'));
    await tester.pumpAndSettle();
    expect(api.calls.any((c) => c.$1 == 'POST' && c.$2 == '/checkins/today'), isTrue);
    expect(find.textContaining('深圳 小雨'), findsOneWidget);

    await tester.tap(find.text('同步计步'));
    await tester.pumpAndSettle();
    expect(
      api.calls.any((c) => c.$1 == 'POST' && c.$2 == '/devices' && c.$3?['provider'] == 'phone_sensor'),
      isTrue,
    );
    expect(
      api.calls.any((c) => c.$1 == 'POST' && c.$2.endsWith('/samples')),
      isTrue,
    );
  });

  testWidgets('DecisionCardPanel displays R4 elastic card and expandable Agent trace', (
    tester,
  ) async {
    final api = _FakeApi()
      ..cardResponse = {
        'id': 'aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa',
        'local_date': today(),
        'rule_id': 'R4',
        'action': 'reschedule_session',
        'status': 'PENDING',
        'title': '今天低精力，建议把原定训练顺延',
        'reason': '保住恢复度就是赢',
        'params': {'session_id': 's1'},
        'evidence': [
          {'label': '今日状态', 'value': '低电量 / 疲惫'},
        ],
        'alternatives': [],
        'trace': {
          'latency_ms': 14,
          'rounds': 1,
          'steps': [
            {'agent': 'PerceptionAgent', 'summary': '感知当日精力=1/3', 'passed': true},
            {'agent': 'SafetyCriticAgent', 'summary': '安全红线校验通过', 'passed': true},
          ],
        },
      };
    final controller = AppController(api, NativeDevice());

    await tester.pumpWidget(
      AppScope(
        controller: controller,
        child: MaterialApp(
          home: Scaffold(body: SingleChildScrollView(child: DecisionCardPanel(date: today()))),
        ),
      ),
    );
    await tester.pumpAndSettle();

    expect(find.text('反断签 · 弹性止损'), findsOneWidget);
    expect(find.textContaining('Agent 思考与安全校验轨迹'), findsOneWidget);
    await tester.tap(find.textContaining('Agent 思考与安全校验轨迹'));
    await tester.pumpAndSettle();
    expect(find.textContaining('[PerceptionAgent]'), findsOneWidget);
    expect(find.textContaining('[SafetyCriticAgent]'), findsOneWidget);
  });
}
