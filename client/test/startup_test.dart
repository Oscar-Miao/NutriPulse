import 'dart:async';
import 'package:flutter/material.dart';
import 'package:flutter/services.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:nutripulse/core/data.dart';
import 'package:nutripulse/core/native_device.dart';
import 'package:nutripulse/main.dart';
import 'app_test.dart' show MemoryDevice;

class StartupDevice extends MemoryDevice {
  Object failure = PlatformException(
    code: 'CREDENTIALS_UNREADABLE',
    message: '本机访问凭据无法读取',
  );
  Completer<Json>? pending;
  int reads = 0, credentialClears = 0;
  @override
  Future<Json> settings() async {
    reads++;
    if (pending != null) return pending!.future;
    throw failure;
  }

  @override
  Future<void> clearCredentials() async {
    credentialClears++;
    pending = Completer<Json>();
  }
}

void main() {
  testWidgets('local startup failure is visible and only retries on request', (
    tester,
  ) async {
    final device = StartupDevice()
      ..failure = PlatformException(
        code: 'PLATFORM_ERROR',
        message: '本机设置读取失败',
      );
    await tester.pumpWidget(NutriPulseStart(device: device));
    await tester.pumpAndSettle();
    expect(find.text('本机设置读取失败'), findsOneWidget);
    expect(find.byType(HomeShell), findsNothing);
    expect(find.text('清除损坏的访问凭据'), findsNothing);
    await tester.pump(const Duration(seconds: 30));
    expect(device.reads, 1);
    await tester.tap(find.text('重新读取本机设置'));
    await tester.pumpAndSettle();
    expect(device.reads, 2);
    expect(device.credentialClears, 0);
    expect(tester.takeException(), isNull);
  });

  testWidgets(
    'credential recovery requires confirmation and preserves personal local data',
    (tester) async {
      final device = StartupDevice();
      device.values['read_snapshot:diet:qa'] = 'synthetic personal record';
      await tester.pumpWidget(NutriPulseStart(device: device));
      await tester.pumpAndSettle();
      await tester.tap(find.text('清除损坏的访问凭据'));
      await tester.pumpAndSettle();
      await tester.tap(find.text('取消'));
      await tester.pumpAndSettle();
      expect(device.credentialClears, 0);
      await tester.tap(find.text('清除损坏的访问凭据'));
      await tester.pumpAndSettle();
      await tester.tap(find.text('确认'));
      await tester.pump();
      expect(device.credentialClears, 1);
      expect(device.reads, 2);
      expect(device.cleared, isEmpty);
      expect(
        device.values['read_snapshot:diet:qa'],
        'synthetic personal record',
      );
      expect(find.byType(CircularProgressIndicator), findsOneWidget);
      expect(find.byType(HomeShell), findsNothing);
      await tester.pumpWidget(const SizedBox());
    },
  );

  testWidgets(
    'finishing initialization after disposal does not create an orphan controller',
    (tester) async {
      final device = StartupDevice()..pending = Completer<Json>();
      await tester.pumpWidget(NutriPulseStart(device: device));
      await tester.pump();
      await tester.pumpWidget(const SizedBox());
      device.pending!.complete({
        'url': 'http://127.0.0.1:8787',
        'token': 'test-token',
      });
      await tester.pump();
      expect(tester.takeException(), isNull);
    },
  );

  test(
    'platform settings reject malformed data at the native boundary',
    () async {
      final messenger =
          TestDefaultBinaryMessengerBinding.instance.defaultBinaryMessenger;
      messenger.setMockMethodCallHandler(
        NativeDevice.channel,
        (_) async => {'url': 123, 'token': ''},
      );
      addTearDown(
        () => messenger.setMockMethodCallHandler(NativeDevice.channel, null),
      );
      await expectLater(
        NativeDevice().settings(),
        throwsA(
          isA<PlatformException>().having(
            (error) => error.code,
            'code',
            'INVALID_LOCAL_SETTINGS',
          ),
        ),
      );
    },
  );
}
