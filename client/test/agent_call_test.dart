import 'dart:async';
import 'dart:convert';
import 'dart:io';
import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:nutripulse/core/agent_call.dart';
import 'package:nutripulse/core/api.dart';
import 'package:nutripulse/core/app_scope.dart';
import 'package:nutripulse/core/data.dart';
import 'package:nutripulse/core/native_device.dart';
import 'package:nutripulse/features/eat/chat_page.dart';
import 'package:nutripulse/ui/design.dart';

Json state(String status) => {
  'id': 'task1',
  'status': status,
  if (status == 'CANCELLED') ...{
    'error_code': 'CANCELLED',
    'error_message': '请求已取消',
  },
  if (status == 'SUCCEEDED') 'result': {'reply': '完成的建议', 'proposal': null},
};

class TaskApi extends ApiClient {
  final eventsController = StreamController<Json>();
  final started = Completer<void>();
  final submissionKeys = <String?>[];
  Completer<Json>? acknowledgement;
  int cancellations = 0;
  bool failFirst = false, completedBeforeCancel = false;
  @override
  Future<Json> post(String path, [Json? data, String? key]) async {
    if (path == '/agent/tasks') {
      submissionKeys.add(key);
      if (failFirst && submissionKeys.length == 1) throw ApiException('连接中断');
      return acknowledgement?.future ?? state('QUEUED');
    }
    cancellations++;
    return state(completedBeforeCancel ? 'SUCCEEDED' : 'CANCELLED');
  }

  @override
  Stream<Json> events(String path) {
    if (!started.isCompleted) started.complete();
    return eventsController.stream;
  }

  @override
  Future<Json> get(String path) async => state('SUCCEEDED');
  @override
  void close({bool force = false}) {
    eventsController.close();
    super.close(force: force);
  }
}

class ChatFixtureApi extends ApiClient {
  final TaskApi worker = TaskApi();
  @override
  ApiClient fork() => worker;
  @override
  Future<Json> get(String path) async => {
    'session': {'status': 'ACTIVE'},
    'messages': [],
    'history_retained': true,
  };
}

class RealHttp extends HttpOverrides {}

void main() {
  test('observing a persisted task never submits the prompt again', () async {
    final api = TaskApi();
    final call = AgentCall.observe(api, 'task1');
    expect((await call.run((_) {}))['reply'], '完成的建议');
    expect(api.submissionKeys, isEmpty);
    call.close();
  });
  test(
    'cancel before task acknowledgement is sent once and never returns a proposal',
    () async {
      final api = TaskApi()..acknowledgement = Completer<Json>();
      final call = AgentCall(api, {'kind': 'food_chat'});
      final completed = expectLater(
        call.run((_) {}),
        throwsA(isA<ApiException>().having((e) => e.code, 'code', 'CANCELLED')),
      );
      final cancelling = call.cancel();
      api.acknowledgement!.complete(state('QUEUED'));
      await cancelling;
      await completed;
      expect(api.cancellations, 1);
      expect(call.latest!['status'], 'CANCELLED');
      call.close();
    },
  );

  test(
    'cancellation acknowledges an already committed result instead of hiding it',
    () async {
      final api = TaskApi()..completedBeforeCancel = true;
      final call = AgentCall(api, {});
      final result = call.run((_) {});
      await api.started.future;
      await call.cancel();
      expect((await result)['reply'], '完成的建议');
      call.close();
    },
  );

  test(
    'a successful task whose content was erased is not an empty proposal',
    () async {
      final api = TaskApi();
      final call = AgentCall(api, {'kind': 'food_chat'});
      final finished = expectLater(
        call.run((_) {}),
        throwsA(
          isA<ApiException>().having(
            (e) => e.code,
            'code',
            'CONTENT_NOT_RETAINED',
          ),
        ),
      );
      await api.started.future;
      api.eventsController.add({
        ...state('SUCCEEDED'),
        'result': null,
        'error_code': 'CONTENT_NOT_RETAINED',
        'error_message': '此对话内容未保留或已清除，请新建对话',
      });
      await finished;
      expect(api.submissionKeys.length, 1);
      call.close();
    },
  );

  test(
    'uncertain submission retries the frozen request and idempotency key',
    () async {
      final api = TaskApi()..failFirst = true;
      final call = AgentCall(api, {'kind': 'food_chat'});
      await expectLater(call.run((_) {}), throwsA(isA<ApiException>()));
      final result = call.run((_) {});
      await api.started.future;
      api.eventsController.add(state('SUCCEEDED'));
      expect((await result)['reply'], '完成的建议');
      expect(api.submissionKeys[0], api.submissionKeys[1]);
      call.close();
    },
  );

  test(
    'broken event stream retains task id for explicit status query',
    () async {
      final call = AgentCall(TaskApi(), {});
      final worker = call.api as TaskApi;
      final result = expectLater(
        call.run((_) {}),
        throwsA(isA<ApiException>()),
      );
      await worker.started.future;
      worker.eventsController.addError(ApiException('断开'));
      await result;
      expect(call.id, 'task1');
      expect((await call.query())['reply'], '完成的建议');
      expect(worker.submissionKeys.length, 1);
      call.close();
    },
  );

  test(
    'SSE decoder preserves Chinese across byte boundaries and ignores heartbeats',
    () => HttpOverrides.runWithHttpOverrides(() async {
      final server = await HttpServer.bind(InternetAddress.loopbackIPv4, 0);
      final served = Completer<void>();
      server.listen((request) async {
        expect(request.headers.value('Authorization'), 'Bearer test-token');
        request.response.headers.set(
          'Content-Type',
          'text/event-stream; charset=utf-8',
        );
        request.response.bufferOutput = false;
        final bytes = utf8.encode(
          ': heartbeat\n\nevent: state\ndata: {"status":"PROCESSING"}\n\nevent: result\ndata: {"status":"SUCCEEDED","result":{"reply":"清淡的晚餐"}}\n\n',
        );
        for (var i = 0; i < bytes.length; i += 2) {
          request.response.add(
            bytes.sublist(i, (i + 2).clamp(0, bytes.length)),
          );
          await request.response.flush();
        }
        await request.response.close();
        served.complete();
      });
      final api = ApiClient(
        baseUrl: 'http://127.0.0.1:${server.port}',
        token: 'test-token',
      );
      final frames = await api.events('/agent/tasks/task1/events').toList();
      expect(frames.length, 2);
      expect(frames.last.obj('result')['reply'], '清淡的晚餐');
      await served.future;
      api.close(force: true);
      await server.close(force: true);
    }, RealHttp()),
  );

  testWidgets(
    'chat cancels generation, preserves input and can leave the page',
    (tester) async {
      final app = AppController(ChatFixtureApi(), NativeDevice());
      final fixture = app.api as ChatFixtureApi;
      await tester.pumpWidget(
        AppScope(
          controller: app,
          child: MaterialApp(
            theme: appTheme(),
            home: Builder(
              builder: (context) => Scaffold(
                body: TextButton(
                  onPressed: () => Navigator.push(
                    context,
                    MaterialPageRoute(
                      builder: (_) => const ChatPage(id: 'chat1'),
                    ),
                  ),
                  child: const Text('打开对话'),
                ),
              ),
            ),
          ),
        ),
      );
      await tester.tap(find.text('打开对话'));
      await tester.pumpAndSettle();
      await tester.enterText(find.byType(TextField), '请推荐晚餐');
      await tester.tap(find.byIcon(Icons.send_rounded));
      await tester.pump();
      await tester.tap(find.text('取消生成'));
      // Subscription cleanup completes on the real async queue.
      await tester.runAsync(() => Future<void>.delayed(Duration.zero));
      await tester.pumpAndSettle();
      expect(find.text('已取消'), findsOneWidget);
      expect(
        tester.widget<TextField>(find.byType(TextField)).controller!.text,
        '请推荐晚餐',
      );
      expect(find.text('待确认方案'), findsNothing);
      expect(fixture.worker.cancellations, 1);
      await tester.pageBack();
      await tester.pumpAndSettle();
      expect(find.text('打开对话'), findsOneWidget);
      expect(tester.takeException(), isNull);
      await tester.pumpWidget(const SizedBox());
      app.api.close();
    },
  );
}
