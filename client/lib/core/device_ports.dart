import 'dart:async';
import 'package:flutter/foundation.dart';
import 'package:pedometer/pedometer.dart';
import 'package:permission_handler/permission_handler.dart';
import 'api.dart';
import 'data.dart';

/// Port 1: Real-time hardware motion sensor (Android TYPE_STEP_COUNTER / iOS CoreMotion CMPedometer).
abstract class HardwareSensorPort {
  String get platformLabel;
  bool get supportsHardwarePedometer;

  /// Returns today's steps and raw sensor metadata.
  Future<HardwareStepReading> readTodaySteps({
    required Future<String?> Function(String key) readBaseline,
    required Future<void> Function(String key, String? value) writeBaseline,
  });
}

class HardwareStepReading {
  final int steps;
  final String source;
  final DateTime capturedAt;
  final String note;

  const HardwareStepReading({
    required this.steps,
    required this.source,
    required this.capturedAt,
    this.note = '',
  });
}

/// Port 2: OS-level health history store (Android Health Connect; iOS HealthKit requires paid cert).
abstract class HealthPlatformPort {
  String get platformLabel;
  bool get supportsHealthHistory;
}

/// Concrete hardware sensor adapter backed by `pedometer` (works on Android & free-account iOS).
class PedometerSensorAdapter implements HardwareSensorPort {
  @override
  bool get supportsHardwarePedometer =>
      !kIsWeb &&
      (defaultTargetPlatform == TargetPlatform.android ||
          defaultTargetPlatform == TargetPlatform.iOS);

  @override
  String get platformLabel {
    if (kIsWeb) return 'Web 调试模式';
    if (defaultTargetPlatform == TargetPlatform.iOS) {
      return 'iOS CoreMotion (CMPedometer)';
    }
    if (defaultTargetPlatform == TargetPlatform.android) {
      return 'Android 硬件计步传感器';
    }
    return '桌面调试模式';
  }

  @override
  Future<HardwareStepReading> readTodaySteps({
    required Future<String?> Function(String key) readBaseline,
    required Future<void> Function(String key, String? value) writeBaseline,
  }) async {
    final day = today();
    if (!supportsHardwarePedometer) {
      final saved = int.tryParse(await readBaseline('web_debug_steps_$day') ?? '');
      return HardwareStepReading(
        steps: saved ?? 0,
        source: 'web_debug_sensor',
        capturedAt: DateTime.now().toUtc(),
        note: '当前非移动端硬件，使用本机调试步数缓存',
      );
    }

    if (defaultTargetPlatform == TargetPlatform.android) {
      final status = await Permission.activityRecognition.request();
      if (!status.isGranted) {
        throw ApiException(
          '需要授予“健身运动 / 身体活动”权限才能读取手机硬件计步传感器',
          code: 'SENSOR_PERMISSION_DENIED',
        );
      }
    }

    try {
      final event = await Pedometer.stepCountStream.first.timeout(
        const Duration(seconds: 6),
      );
      final rawSteps = event.steps;
      final baseKey = 'pedometer_baseline_$day';
      final savedBase = int.tryParse(await readBaseline(baseKey) ?? '');
      int baseline;
      if (savedBase == null || rawSteps < savedBase) {
        // Device rebooted or first read today: anchor today's baseline.
        baseline = rawSteps;
        await writeBaseline(baseKey, '$baseline');
      } else {
        baseline = savedBase;
      }
      final todaySteps = (rawSteps - baseline).clamp(0, 200000);
      return HardwareStepReading(
        steps: todaySteps,
        source: defaultTargetPlatform == TargetPlatform.iOS
            ? 'ios_coremotion'
            : 'android_step_sensor',
        capturedAt: event.timeStamp.toUtc(),
        note: '传感器累计读数 $rawSteps 步，今日增量 $todaySteps 步',
      );
    } on TimeoutException {
      throw ApiException(
        '硬件计步传感器暂无新事件（请手持手机走动几步后重试，或使用 Health Connect 同步）',
        code: 'SENSOR_NO_EVENT',
      );
    }
  }
}

/// Application service bridging HardwareSensorPort readings into backend `/devices/{id}/samples`.
class PhoneSensorSyncService {
  final ApiClient api;
  final HardwareSensorPort sensor;
  final Future<String?> Function(String key) readStorage;
  final Future<void> Function(String key, String? value) writeStorage;

  PhoneSensorSyncService({
    required this.api,
    required this.sensor,
    required this.readStorage,
    required this.writeStorage,
  });

  Future<HardwareStepReading> syncTodaySteps({int? overrideSteps}) async {
    final reading = overrideSteps != null
        ? HardwareStepReading(
            steps: overrideSteps,
            source: 'manual_sensor_debug',
            capturedAt: DateTime.now().toUtc(),
            note: '调试写入今日步数 $overrideSteps',
          )
        : await sensor.readTodaySteps(
            readBaseline: readStorage,
            writeBaseline: writeStorage,
          );

    final day = today();
    if (overrideSteps != null) {
      await writeStorage('web_debug_steps_$day', '$overrideSteps');
    }

    final connection = await api.post('/devices', {
      'provider': 'phone_sensor',
      'scopes': ['steps'],
    });
    final connectionId = connection.s('id');
    await api.post('/devices/$connectionId/samples', {
      'samples': [
        {
          'external_id': 'phone-steps-$day',
          'sample_type': 'steps',
          'local_date': day,
          'value_num': reading.steps.toDouble(),
          'recorded_at': reading.capturedAt.toIso8601String(),
        },
      ],
    });
    return reading;
  }
}
