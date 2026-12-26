import 'dart:async';
import 'dart:convert';
import 'package:flutter/services.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:nutripulse/core/api.dart';
import 'package:nutripulse/core/data.dart';
import 'package:nutripulse/core/health_body_sync.dart';
import 'package:nutripulse/core/native_device.dart';
import 'app_test.dart' show MemoryDevice;

const connection = 'cccccccccccccccccccccccccccccccc';
Json cursor({bool complete = false}) => {
  'phase': 'CHANGES',
  'changes_token': complete ? 'tail' : 'base',
  'page_token': null,
  'run_id': complete ? null : 'a' * 32,
  'start_at': null,
  'end_at': '2021-01-01T00:00:00Z',
  'history_mode': 'all',
};

class BodyApi extends ApiClient {
  final cursors = <String, Json?>{'body_weight': null, 'body_fat': null};
  final revisions = <String, int>{'body_weight': 0, 'body_fat': 0};
  final calls = <Json>[];
  final receipts = <String, Json>{};
  bool loseReply = false, invalidResult = false, badContext = false;
  @override
  Future<Json> get(String path) async => {
    'items': [
      for (final kind in bodyTypes)
        {
          'record_type': kind,
          'version': '1:${revisions[kind]}',
          'cursor': badContext ? {'phase': 'wrong'} : cursors[kind],
        },
    ],
  };
  @override
  Future<Json> post(String path, [Json? data, String? key]) async {
    calls.add({'path': path, 'data': jsonDecode(jsonEncode(data)), 'key': key});
    if (receipts.containsKey(key)) return receipts[key]!;
    final page = data!.obj('sync_page'), kind = page.s('record_type');
    cursors[kind] = page.obj('after_cursor');
    revisions[kind] = revisions[kind]! + 1;
    final result = <String, dynamic>{
      'sync_version': '1:${revisions[kind]}',
      'imported': (data['samples'] as List).length,
      'updated': 0,
      'duplicates': 0,
      'deleted': 0,
      'obsolete': 0,
      'unseen': 0,
      'restored': 0,
    };
    receipts[key!] = result;
    if (loseReply) {
      loseReply = false;
      throw ApiException('synthetic lost reply', code: 'CONNECTION_ERROR');
    }
    if (invalidResult) result.remove('sync_version');
    return result;
  }
}

class BodyDevice extends MemoryDevice {
  final reads = <Json?>[];
  final permissions = <String>[];
  bool deny = false,
      failWrite = false,
      failClear = false,
      badPage = false,
      failLater = false;
  Completer<Json>? deferred;
  @override
  Future<void> ensureHealthBodyAccess(String kind, String historyMode) async {
    permissions.add('$kind:$historyMode');
    if (deny) {
      throw PlatformException(
        code: 'HEALTH_PERMISSION_CHANGED',
        message: 'synthetic denied',
      );
    }
  }

  @override
  Future<Json> healthBodyPage(String kind, Json? prior) async {
    reads.add(prior);
    if (deferred != null) return deferred!.future;
    if (failLater && prior != null) {
      throw PlatformException(
        code: 'HEALTH_READ_FAILED',
        message: 'synthetic interrupted',
      );
    }
    if (badPage) return {'samples': [], 'complete': true};
    return {
      'samples': prior == null
          ? [
              {'external_id': 'hc-weight-one'},
            ]
          : [],
      'after_cursor': cursor(complete: prior != null),
      'complete': prior != null,
    };
  }

  @override
  Future<void> write(String key, String? value) async {
    if (key == 'pending_body_sync' &&
        (value != null && failWrite || value == null && failClear)) {
      throw PlatformException(
        code: 'PERSIST_FAILED',
        message: 'synthetic local failure',
      );
    }
    await super.write(key, value);
  }
}

void main() {
  test(
    'history and catchup resume solely from committed server cursors',
    () async {
      final api = BodyApi(), device = BodyDevice();
      var pages = 0;
      await HealthBodySync(api, device, connection, () {}, () {
        pages++;
      }).run(['body_weight']);
      expect(device.reads.first, isNull);
      expect(device.reads.last!['changes_token'], 'base');
      expect(api.revisions['body_weight'], 2);
      expect(device.values['pending_body_sync'], isNull);
      expect(pages, 2);
      api.close();
    },
  );
  test(
    'uncertain POST is frozen across reopening and reuses its key and body',
    () async {
      final api = BodyApi()..loseReply = true;
      final device = BodyDevice();
      await expectLater(
        HealthBodySync(
          api,
          device,
          connection,
          () {},
          () {},
        ).run(['body_weight']),
        throwsA(isA<ApiException>()),
      );
      final saved = device.values['pending_body_sync'];
      expect(saved, isNotNull);
      await HealthBodySync(
        api,
        device,
        connection,
        () {},
        () {},
      ).run(['body_weight']);
      expect(api.calls[0], api.calls[1]);
      expect(api.revisions['body_weight'], 2);
      expect(device.values['pending_body_sync'], isNull);
      api.close();
    },
  );
  test(
    'persist failure stops before POST and cleanup failure keeps the frozen request',
    () async {
      final api = BodyApi(), device = BodyDevice()..failWrite = true;
      await expectLater(
        HealthBodySync(
          api,
          device,
          connection,
          () {},
          () {},
        ).run(['body_weight']),
        throwsA(isA<PlatformException>()),
      );
      expect(api.calls, isEmpty);
      device
        ..failWrite = false
        ..failClear = true;
      await expectLater(
        HealthBodySync(
          api,
          device,
          connection,
          () {},
          () {},
        ).run(['body_weight']),
        throwsA(isA<PlatformException>()),
      );
      expect(device.values['pending_body_sync'], isNotNull);
      device.failClear = false;
      await HealthBodySync(
        api,
        device,
        connection,
        () {},
        () {},
      ).run(['body_weight']);
      expect(api.calls[0], api.calls[1]);
      api.close();
    },
  );
  test(
    'source interruption retains progress and does not silently restart a snapshot',
    () async {
      final api = BodyApi(), device = BodyDevice()..failLater = true;
      await expectLater(
        HealthBodySync(
          api,
          device,
          connection,
          () {},
          () {},
        ).run(['body_weight']),
        throwsA(isA<PlatformException>()),
      );
      expect(api.revisions['body_weight'], 1);
      expect(device.values['pending_body_sync'], isNull);
      device.failLater = false;
      await HealthBodySync(
        api,
        device,
        connection,
        () {},
        () {},
      ).run(['body_weight']);
      expect(device.reads.last, isNotNull);
      expect(api.revisions['body_weight'], 2);
      api.close();
    },
  );
  test(
    'revoked permission prevents upload even after a page has been read',
    () async {
      final api = BodyApi(), device = BodyDevice()..deny = true;
      await expectLater(
        HealthBodySync(
          api,
          device,
          connection,
          () {},
          () {},
        ).run(['body_weight']),
        throwsA(isA<PlatformException>()),
      );
      expect(api.calls, isEmpty);
      expect(device.values['pending_body_sync'], isNotNull);
      api.close();
    },
  );
  test(
    'cancel or privacy generation change stops late read before persistence or POST',
    () async {
      final api = BodyApi(),
          device = BodyDevice()..deferred = Completer<Json>();
      var current = true;
      final future = HealthBodySync(api, device, connection, () {
        if (!current) throw ApiException('stopped');
      }, () {}).run(['body_weight']);
      final failure = expectLater(future, throwsA(isA<ApiException>()));
      await Future<void>.delayed(Duration.zero);
      current = false;
      device.deferred!.complete({
        'samples': [],
        'after_cursor': cursor(),
        'complete': false,
      });
      await failure;
      expect(api.calls, isEmpty);
      expect(device.values['pending_body_sync'], isNull);
      api.close();
    },
  );
  test(
    'malformed progress or native page fails before writing an invented cursor',
    () async {
      final api = BodyApi()..badContext = true;
      final device = BodyDevice();
      await expectLater(
        HealthBodySync(
          api,
          device,
          connection,
          () {},
          () {},
        ).run(['body_weight']),
        throwsA(isA<ApiException>()),
      );
      expect(device.reads, isEmpty);
      api.badContext = false;
      device.badPage = true;
      await expectLater(
        HealthBodySync(
          api,
          device,
          connection,
          () {},
          () {},
        ).run(['body_weight']),
        throwsA(isA<ApiException>()),
      );
      expect(api.calls, isEmpty);
      expect(device.values['pending_body_sync'], isNull);
      api.close();
    },
  );
  test(
    'invalid successful response retains the page for explicit reconciliation',
    () async {
      final api = BodyApi()..invalidResult = true;
      final device = BodyDevice();
      await expectLater(
        HealthBodySync(
          api,
          device,
          connection,
          () {},
          () {},
        ).run(['body_weight']),
        throwsA(isA<ApiException>()),
      );
      expect(device.values['pending_body_sync'], isNotNull);
      api.close();
    },
  );
  test(
    'a pending page cannot be rebased to another server or silently discarded when malformed',
    () async {
      final api = BodyApi()..loseReply = true;
      final device = BodyDevice();
      await expectLater(
        HealthBodySync(
          api,
          device,
          connection,
          () {},
          () {},
        ).run(['body_weight']),
        throwsA(isA<ApiException>()),
      );
      final saved = device.values['pending_body_sync'];
      final count = api.calls.length;
      api.baseUrl = 'http://127.0.0.1:9999';
      await expectLater(
        HealthBodySync(
          api,
          device,
          connection,
          () {},
          () {},
        ).run(['body_weight']),
        throwsA(isA<ApiException>()),
      );
      expect(api.calls.length, count);
      expect(device.values['pending_body_sync'], saved);
      device.values['pending_body_sync'] = '{}';
      await expectLater(
        HealthBodySync(
          api,
          device,
          connection,
          () {},
          () {},
        ).run(['body_weight']),
        throwsA(isA<ApiException>()),
      );
      expect(device.values['pending_body_sync'], '{}');
      api.close();
    },
  );
  test(
    'NativeDevice.healthBodyPage deeply normalizes nested MethodChannel maps for cursor validation',
    () async {
      TestWidgetsFlutterBinding.ensureInitialized();
      TestDefaultBinaryMessengerBinding.instance.defaultBinaryMessenger
          .setMockMethodCallHandler(NativeDevice.channel, (call) async {
            if (call.method == 'healthBodyPage') {
              return <Object?, Object?>{
                'samples': <Object?>[
                  <Object?, Object?>{
                    'external_id': 'hc-weight-1',
                    'sample_type': 'body_weight',
                    'value': 70.5,
                  },
                ],
                'after_cursor': <Object?, Object?>{
                  'phase': 'CHANGES',
                  'changes_token': 'tok-1',
                  'page_token': null,
                  'run_id': '11111111111111111111111111111111',
                  'start_at': null,
                  'end_at': '2026-12-26T15:00:00Z',
                  'history_mode': 'all',
                },
                'complete': false,
              };
            }
            return null;
          });
      addTearDown(
        () => TestDefaultBinaryMessengerBinding.instance.defaultBinaryMessenger
            .setMockMethodCallHandler(NativeDevice.channel, null),
      );
      final page = await NativeDevice().healthBodyPage('body_weight', null);
      expect(page['after_cursor'], isA<Json>());
      expect((page['samples'] as List).first, isA<Json>());
      expect(() => validateBodyCursor(page['after_cursor']), returnsNormally);
    },
  );
}
