import 'package:flutter/foundation.dart';
import 'package:flutter/services.dart';
import 'package:image_picker/image_picker.dart';
import 'data.dart';
import 'device_ports.dart';

/// Recursively converts Flutter MethodChannel `Map<Object?, Object?>` / `List<Object?>`
/// payloads into typed `Map<String, dynamic>` (`Json`) structures so nested `is Json`
/// checks and `jsonEncode` work reliably on real Android devices.
dynamic _deepNormalizePlatformValue(dynamic value) {
  if (value is Map) {
    final result = <String, dynamic>{};
    for (final entry in value.entries) {
      if (entry.key is! String) {
        throw PlatformException(
          code: 'HEALTH_INVALID_RESPONSE',
          message: '平台响应包含非字符串键',
        );
      }
      result[entry.key as String] = _deepNormalizePlatformValue(entry.value);
    }
    return result;
  }
  if (value is List) {
    return value.map(_deepNormalizePlatformValue).toList();
  }
  return value;
}

/// Unified cross-platform device boundary (Ports & Adapters).
/// - Android: delegates secure storage, Health Connect, reminders, and files to Kotlin MethodChannel.
/// - iOS / Web / Desktop: provides safe cross-platform fallbacks (CoreMotion pedometer, image_picker, cloud config).
class NativeDevice implements HealthPlatformPort {
  static const channel = MethodChannel('nutripulse/device');
  final HardwareSensorPort hardwareSensor;
  final Map<String, String> _fallbackStorage = {};
  String _fallbackUrl;
  String _fallbackToken;

  NativeDevice({
    HardwareSensorPort? hardwareSensor,
    String? initialUrl,
    String? initialToken,
  }) : hardwareSensor = hardwareSensor ?? PedometerSensorAdapter(),
       _fallbackUrl =
           initialUrl ??
           (kIsWeb
               ? (Uri.base.queryParameters['api'] ??
                     'https://nutripulse.dorachan.top')
               : 'https://nutripulse.dorachan.top'),
       _fallbackToken =
           initialToken ??
           (kIsWeb ? (Uri.base.queryParameters['token'] ?? '') : '');

  bool get _useAndroidChannel =>
      !kIsWeb && defaultTargetPlatform == TargetPlatform.android;

  @override
  bool get supportsHealthHistory => _useAndroidChannel;

  @override
  String get platformLabel {
    if (kIsWeb) return 'Web 浏览器端（调试与展示）';
    if (defaultTargetPlatform == TargetPlatform.android) {
      return 'Android (Health Connect + 硬件计步)';
    }
    if (defaultTargetPlatform == TargetPlatform.iOS) {
      return 'iOS (CoreMotion 实时计步；HealthKit 需付费开发者账号)';
    }
    return '桌面端';
  }

  Future<Json> settings() async {
    if (!_useAndroidChannel) {
      return {'url': _fallbackUrl, 'token': _fallbackToken};
    }
    final value = await channel.invokeMethod('settings');
    if (value is! Map || value['url'] is! String || value['token'] is! String) {
      throw PlatformException(
        code: 'INVALID_LOCAL_SETTINGS',
        message: '本机配置格式无效',
      );
    }
    return object(value);
  }

  Future<void> clearCredentials() async {
    if (!_useAndroidChannel) {
      _fallbackToken = '';
      return;
    }
    await channel.invokeMethod('clearCredentials');
  }

  Future<void> configure(String url, String token) async {
    if (!_useAndroidChannel) {
      _fallbackUrl = url;
      _fallbackToken = token;
      return;
    }
    await channel.invokeMethod('configure', {'url': url, 'token': token});
  }

  Future<String?> read(String key) async {
    if (!_useAndroidChannel) return _fallbackStorage[key];
    return channel.invokeMethod<String>('read', {'key': key});
  }

  Future<void> write(String key, String? value) async {
    if (!_useAndroidChannel) {
      if (value == null) {
        _fallbackStorage.remove(key);
      } else {
        _fallbackStorage[key] = value;
      }
      return;
    }
    await channel.invokeMethod('write', {'key': key, 'value': value});
  }

  Future<Uint8List?> photo(bool camera) async {
    if (!_useAndroidChannel) {
      final picker = ImagePicker();
      final picked = await picker.pickImage(
        source: camera && !kIsWeb ? ImageSource.camera : ImageSource.gallery,
        maxWidth: 1600,
        maxHeight: 1600,
        imageQuality: 85,
      );
      return picked?.readAsBytes();
    }
    return channel.invokeMethod<Uint8List>('photo', {'camera': camera});
  }

  Future<Json?> photoDraft() async {
    if (!_useAndroidChannel) return null;
    final value = await channel.invokeMethod('photoDraft');
    return value == null ? null : object(value);
  }

  Future<void> savePhotoDraft(Uint8List bytes, String key) async {
    if (!_useAndroidChannel) return;
    await channel.invokeMethod('savePhotoDraft', {'bytes': bytes, 'key': key});
  }

  Future<void> clearPhotoDraft() async {
    if (!_useAndroidChannel) return;
    await channel.invokeMethod('clearPhotoDraft');
  }

  Future<Json> photoPolicy() async {
    if (!_useAndroidChannel) return {'retention_days': 0};
    return object(await channel.invokeMethod('photoPolicy'));
  }

  Future<void> setPhotoRetention(int days) async {
    if (!_useAndroidChannel) return;
    await channel.invokeMethod('setPhotoRetention', {'days': days});
  }

  Future<Json> healthSamples({bool requestPermission = true}) async {
    if (!_useAndroidChannel) {
      return {'samples': <Json>[], 'energy_allowed': false};
    }
    final value = await channel.invokeMethod('healthSamples', {
      'requestPermission': requestPermission,
    });
    if (value is! Map || value.keys.any((key) => key is! String)) {
      throw PlatformException(
        code: 'HEALTH_INVALID_RESPONSE',
        message: '健康样本响应格式无效',
      );
    }
    return _deepNormalizePlatformValue(value) as Json;
  }

  Future<Json> healthAccess({bool requestPermission = true}) async {
    if (!_useAndroidChannel) {
      throw PlatformException(
        code: 'HEALTH_UNSUPPORTED_PLATFORM',
        message: '当前平台请使用首页“同步手机计步”（Health Connect 仅支持 Android；iOS HealthKit 需付费开发者证书）',
      );
    }
    final value = await channel.invokeMethod('healthAccess', {
      'requestPermission': requestPermission,
    });
    if (value is! Map || value.keys.any((key) => key is! String)) {
      throw PlatformException(
        code: 'HEALTH_INVALID_RESPONSE',
        message: '健康授权响应格式无效',
      );
    }
    return _deepNormalizePlatformValue(value) as Json;
  }

  Future<Json> healthBodyPage(String kind, Json? cursor) async {
    if (!_useAndroidChannel) {
      return {'samples': <Json>[], 'next_cursor': null, 'has_more': false};
    }
    final value = await channel.invokeMethod('healthBodyPage', {
      'recordType': kind,
      'cursor': cursor,
    });
    if (value is! Map || value.keys.any((key) => key is! String)) {
      throw PlatformException(
        code: 'HEALTH_INVALID_RESPONSE',
        message: '健康同步页响应格式无效',
      );
    }
    return _deepNormalizePlatformValue(value) as Json;
  }

  Future<void> ensureHealthBodyAccess(String kind, String historyMode) async {
    if (!_useAndroidChannel) return;
    await channel.invokeMethod('healthBodyAccess', {
      'recordType': kind,
      'historyMode': historyMode,
    });
  }

  Future<void> revokeHealth() async {
    if (!_useAndroidChannel) return;
    await channel.invokeMethod('revokeHealth');
  }

  Future<bool> restReminder(int? deadline) async {
    if (!_useAndroidChannel) return false;
    return (await channel.invokeMethod<bool>('restReminder', {
      'deadline': deadline,
    }))!;
  }

  Future<Json> restPermissions() async {
    if (!_useAndroidChannel) {
      return {'notifications': false, 'exact_alarms': false};
    }
    return object(await channel.invokeMethod('restPermissions'));
  }

  Future<void> requestRestNotifications() async {
    if (!_useAndroidChannel) return;
    await channel.invokeMethod('requestRestNotifications');
  }

  Future<void> openRestAlarmSettings() async {
    if (!_useAndroidChannel) return;
    await channel.invokeMethod('openRestAlarmSettings');
  }

  Future<bool> saveFile(String name, Uint8List bytes, String mime) async {
    if (!_useAndroidChannel) return false;
    return await channel.invokeMethod<bool>('saveFile', {
          'name': name,
          'bytes': bytes,
          'mime': mime,
        }) ??
        false;
  }

  Future<void> openUrl(String url) async {
    if (!_useAndroidChannel) return;
    await channel.invokeMethod('openUrl', {'url': url});
  }

  Future<void> clearLocal(String category) async {
    if (!_useAndroidChannel) {
      if (category == 'all') {
        _fallbackStorage.clear();
        _fallbackToken = '';
      }
      return;
    }
    await channel.invokeMethod('clearLocal', {'category': category});
  }
}
