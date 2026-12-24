import 'package:flutter/material.dart';
import 'package:flutter/services.dart';
import 'api.dart';
import 'data.dart';
import 'device_ports.dart';
import 'native_device.dart';
import 'health_body_sync.dart';

class AppController extends ChangeNotifier {
  final ApiClient api;
  final NativeDevice device;
  final VoidCallback? onSignedOut;
  int tab = 0;
  int revision = 0;
  int snapshotGeneration = 0;
  bool syncing = false;
  bool deleting = false;
  int healthGeneration = 0;
  bool _disposed = false;
  AppController(this.api, this.device, {this.onSignedOut});

  Future<void> signOut() async {
    try {
      await api.post('/auth/logout', {});
    } catch (_) {}
    await device.clearCredentials();
    api.token = '';
    onSignedOut?.call();
  }
  void refresh() {
    revision++;
    notifyListeners();
  }

  void navigate(int value) {
    tab = value;
    revision++;
    notifyListeners();
  }

  /// Sync today's steps directly from phone hardware sensor (Android TYPE_STEP_COUNTER / iOS CoreMotion).
  Future<HardwareStepReading> syncPhoneSteps({int? overrideSteps}) async {
    if (deleting) throw ApiException('正在清空个人数据，请完成后再同步传感器');
    final service = PhoneSensorSyncService(
      api: api,
      sensor: device.hardwareSensor,
      readStorage: device.read,
      writeStorage: device.write,
    );
    final reading = await service.syncTodaySteps(overrideSteps: overrideSteps);
    if (!_disposed) refresh();
    return reading;
  }

  Future<void> syncHealth({bool requestPermission = true}) async {
    if (deleting) throw ApiException('正在清空个人数据，请完成后再同步设备');
    if (syncing) return;
    syncing = true;
    final origin = api.baseUrl,
        generation = snapshotGeneration,
        healthRun = ++healthGeneration;
    void checkCurrent() {
      if (api.baseUrl != origin ||
          snapshotGeneration != generation ||
          deleting ||
          healthGeneration != healthRun) {
        throw ApiException('云端服务、隐私状态或同步启停已变化，未继续提交健康数据');
      }
    }

    try {
      final access = await device.healthAccess(
        requestPermission: requestPermission,
      );
      checkCurrent();
      if (access['scopes'] is! List ||
          (access['scopes'] as List).any((scope) => scope is! String) ||
          access['body_types'] is! List ||
          (access['body_types'] as List).any(
            (kind) => !bodyTypes.contains(kind),
          )) {
        throw ApiException('健康授权范围格式无效', code: 'INVALID_RESPONSE');
      }
      final connection = await api.post('/devices', {
        'provider': 'health_connect',
        'scopes': access['scopes'],
      });
      checkCurrent();
      if (connection['id'] is! String ||
          !RegExp(r'^[0-9a-f]{32}$').hasMatch(connection['id'])) {
        throw ApiException('健康连接标识无效', code: 'INVALID_RESPONSE');
      }
      await HealthBodySync(
        api,
        device,
        connection['id'],
        checkCurrent,
        refresh,
      ).run((access['body_types'] as List).cast<String>());
      final health = await device.healthSamples(requestPermission: false);
      checkCurrent();
      final samples = health.rows('samples');
      final energyAllowed = health['energy_allowed'] == true;
      // Server accepts at most 500 samples per call. Each sample keeps its stable external ID.
      final batch = operationKey(), anchor = userToday();
      final batches = ((samples.length + 499) ~/ 500).clamp(1, 100000);
      for (var index = 0; index < batches; index++) {
        checkCurrent();
        await api.post('/devices/${connection['id']}/samples', {
          'samples': samples.sublist(
            index * 500,
            ((index + 1) * 500).clamp(0, samples.length),
          ),
          if (energyAllowed) ...{
            'sync_batch_id': batch,
            'stage_active_energy': true,
            if (index == batches - 1)
              'activate_active_dates': List.generate(
                7,
                (i) => dayString(anchor.subtract(Duration(days: 6 - i))),
              ),
          },
        });
        checkCurrent();
      }
      await device.write('health_auto_sync', 'true');
      checkCurrent();
    } finally {
      syncing = false;
      if (!_disposed) refresh();
    }
  }

  void cancelHealthSync() {
    healthGeneration++;
  }

  Future<void> restartBodySync(String connection) async {
    if (syncing || deleting) throw ApiException('请先停止当前同步或完成数据清空');
    syncing = true;
    final origin = api.baseUrl,
        generation = snapshotGeneration,
        healthRun = ++healthGeneration;
    void checkCurrent() {
      if (api.baseUrl != origin ||
          snapshotGeneration != generation ||
          deleting ||
          healthGeneration != healthRun) {
        throw ApiException('连接、隐私状态或同步启停已变化，未继续重置身体同步进度');
      }
    }

    try {
      await device.write('pending_body_sync', null);
      checkCurrent();
      final states = bodySyncStates(
        await api.get('/devices/$connection/body-sync'),
      );
      checkCurrent();
      for (final state in states) {
        await api.post('/devices/$connection/body-sync/reset', {
          'record_type': state['record_type'],
          'version': state['version'],
        }, operationKey());
        checkCurrent();
      }
    } finally {
      syncing = false;
      if (!_disposed) refresh();
    }
    await syncHealth(requestPermission: false);
  }

  @override
  void dispose() {
    _disposed = true;
    healthGeneration++;
    super.dispose();
  }

  Future<void> deletePersonal(String category, String phrase) async {
    if (deleting ||
        (syncing && ['fitness', 'profile', 'all'].contains(category))) {
      throw ApiException('设备正在同步或数据清空中，请完成后再操作');
    }
    deleting = true;
    snapshotGeneration++;
    try {
      await api.post('/privacy/delete', {
        'category': category,
        'confirmation_phrase': phrase,
      });
      try {
        if (['fitness', 'profile', 'all'].contains(category)) {
          await device.write('health_auto_sync', null);
        }
        await device.clearLocal(category);
        if (category == 'all') {
          api.token = '';
          api.baseUrl = 'https://nutripulse.dorachan.top';
          onSignedOut?.call();
        }
        if (['fitness', 'profile', 'all'].contains(category)) {
          await device.revokeHealth();
        }
      } on PlatformException catch (e) {
        throw ApiException('服务器数据已清空，本机草稿或健康权限清理失败，请在系统中核对授权', cause: e);
      } finally {
        refresh();
      }
    } finally {
      deleting = false;
    }
  }
}

class AppScope extends InheritedNotifier<AppController> {
  const AppScope({
    super.key,
    required AppController controller,
    required super.child,
  }) : super(notifier: controller);
  static AppController of(BuildContext context) =>
      context.dependOnInheritedWidgetOfExactType<AppScope>()!.notifier!;
}
