import 'dart:async';
import 'api.dart';
import 'data.dart';

class AgentCall {
  final ApiClient api;
  final PendingWrite? submission;
  final _started = Completer<void>();
  final _terminal = Completer<Json>();
  StreamSubscription<Json>? _events;
  Future<void>? _cancelling;
  String? id;
  Json? latest;
  bool cancelRequested = false;
  void Function(Json)? _onState;

  AgentCall(this.api, Json request)
    : submission = PendingWrite(
        '/agent/tasks',
        request,
        serverUrl: api.baseUrl,
      );

  AgentCall.observe(this.api, this.id) : submission = null;

  bool get terminal =>
      latest != null && !['QUEUED', 'PROCESSING'].contains(latest!['status']);

  void accept(Json task) {
    latest = task;
    _onState?.call(task);
    if (terminal && !_terminal.isCompleted) _terminal.complete(task);
  }

  Future<Json> run(void Function(Json) onState) async {
    _onState = onState;
    try {
      final task = submission != null
          ? await submission!.send(api)
          : await api.get('/agent/tasks/$id');
      id = task.s('id');
      accept(task);
      if (!_started.isCompleted) _started.complete();
      if (cancelRequested && !terminal) await cancel();
      if (!terminal) {
        _events = api
            .events('/agent/tasks/$id/events')
            .listen(
              accept,
              onError: (Object error, StackTrace trace) {
                if (!_terminal.isCompleted) {
                  _terminal.completeError(error, trace);
                }
              },
              onDone: () {
                if (!_terminal.isCompleted) {
                  _terminal.completeError(
                    ApiException(
                      '任务状态连接已结束，请查询结果',
                      code: 'CONNECTION_INTERRUPTED',
                    ),
                  );
                }
              },
            );
      }
      final completed = await _terminal.future;
      if (completed['status'] != 'SUCCEEDED') {
        throw ApiException(
          completed.s('error_message'),
          code: completed.s('error_code'),
        );
      }
      if (completed['result'] == null) {
        throw ApiException(
          completed.s('error_message'),
          code: completed.s('error_code'),
        );
      }
      return completed.obj('result');
    } finally {
      if (!_started.isCompleted) _started.complete();
      await _events?.cancel();
    }
  }

  Future<void> cancel() {
    cancelRequested = true;
    return _cancelling ??= cancelAfterStart();
  }

  Future<void> cancelAfterStart() async {
    try {
      await _started.future;
      if (id != null && !terminal) {
        accept(await api.post('/agent/tasks/$id/cancel'));
      }
    } finally {
      _cancelling = null;
    }
  }

  Future<Json> query() async {
    final task = await api.get('/agent/tasks/$id');
    accept(task);
    if (task['status'] == 'SUCCEEDED' && task['result'] != null) {
      return task.obj('result');
    }
    throw ApiException(
      task.s('error_message').isEmpty
          ? '任务仍在处理中，可稍后查询或取消'
          : task.s('error_message'),
      code: task.s('error_code'),
    );
  }

  void close() {
    _onState = null;
    api.close(force: true);
  }
}

const agentStatusLabels = {
  'QUEUED': '排队中',
  'PROCESSING': '正在生成',
  'SUCCEEDED': '已完成',
  'FAILED': '生成失败',
  'CANCELLED': '已取消',
  'TIMED_OUT': '已超时',
};
