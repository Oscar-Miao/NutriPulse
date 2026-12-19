import 'package:flutter/services.dart';
import 'data.dart';

/// Android capabilities stay behind one platform boundary; pages contain no Kotlin UI.
class NativeDevice {
  static const channel = MethodChannel('nutripulse/device');
  Future<Json> settings() async {
    final value = await channel.invokeMethod('settings');
    if (value is! Map || value['url'] is! String || value['token'] is! String) {
      throw PlatformException(
        code: 'INVALID_LOCAL_SETTINGS',
        message: '本机连接设置格式无效',
      );
    }
    return object(value);
  }

  Future<void> clearCredentials() => channel.invokeMethod('clearCredentials');
  Future<void> configure(String url, String token) =>
      channel.invokeMethod('configure', {'url': url, 'token': token});
  Future<String?> read(String key) =>
      channel.invokeMethod<String>('read', {'key': key});
  Future<void> write(String key, String? value) =>
      channel.invokeMethod('write', {'key': key, 'value': value});
  Future<Uint8List?> photo(bool camera) =>
      channel.invokeMethod<Uint8List>('photo', {'camera': camera});
  Future<Json?> photoDraft() async {
    final value = await channel.invokeMethod('photoDraft');
    return value == null ? null : object(value);
  }

  Future<void> savePhotoDraft(Uint8List bytes, String key) =>
      channel.invokeMethod('savePhotoDraft', {'bytes': bytes, 'key': key});
  Future<void> clearPhotoDraft() => channel.invokeMethod('clearPhotoDraft');
  Future<Json> photoPolicy() async =>
      object(await channel.invokeMethod('photoPolicy'));
  Future<void> setPhotoRetention(int days) =>
      channel.invokeMethod('setPhotoRetention', {'days': days});
  Future<Json> healthSamples({bool requestPermission = true}) async => object(
    await channel.invokeMethod('healthSamples', {
      'requestPermission': requestPermission,
    }),
  );
  Future<Json> healthAccess({bool requestPermission = true}) async {
    final value = await channel.invokeMethod('healthAccess', {
      'requestPermission': requestPermission,
    });
    if (value is! Map || value.keys.any((key) => key is! String)) {
      throw PlatformException(
        code: 'HEALTH_INVALID_RESPONSE',
        message: '健康授权响应格式无效',
      );
    }
    return object(value);
  }

  Future<Json> healthBodyPage(String kind, Json? cursor) async {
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
    return object(value);
  }

  Future<void> ensureHealthBodyAccess(String kind, String historyMode) =>
      channel.invokeMethod('healthBodyAccess', {
        'recordType': kind,
        'historyMode': historyMode,
      });
  Future<void> revokeHealth() => channel.invokeMethod('revokeHealth');
  Future<bool> restReminder(int? deadline) async => (await channel
      .invokeMethod<bool>('restReminder', {'deadline': deadline}))!;
  Future<Json> restPermissions() async =>
      object(await channel.invokeMethod('restPermissions'));
  Future<void> requestRestNotifications() =>
      channel.invokeMethod('requestRestNotifications');
  Future<void> openRestAlarmSettings() =>
      channel.invokeMethod('openRestAlarmSettings');
  Future<bool> saveFile(String name, Uint8List bytes, String mime) async =>
      await channel.invokeMethod<bool>('saveFile', {
        'name': name,
        'bytes': bytes,
        'mime': mime,
      }) ??
      false;
  Future<void> openUrl(String url) =>
      channel.invokeMethod('openUrl', {'url': url});
  Future<void> clearLocal(String category) =>
      channel.invokeMethod('clearLocal', {'category': category});
}
