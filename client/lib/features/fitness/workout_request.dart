import 'dart:convert';
import 'package:flutter/material.dart';
import '../../core/api.dart';
import '../../core/app_scope.dart';
import '../../core/data.dart';
import '../../ui/design.dart';

/// An unsent draft acquires its privacy version once, before the first POST.
/// A prepared request always keeps that version, body, key and server.
class WorkoutRequest {
  PendingWrite write;
  bool prepared;
  WorkoutRequest(Json payload)
    : write = PendingWrite('/workouts', payload),
      prepared = false;
  WorkoutRequest.fromJson(Json value)
    : write = PendingWrite.fromJson(value),
      // Old pending requests already attempted a POST; never rebase them.
      prepared = value['draft'] != true {
    if (write.path != '/workouts' ||
        write.key.isEmpty ||
        write.serverUrl == null ||
        value['draft'] != null && value['draft'] is! bool) {
      throw ApiException('本机运动草稿格式无效，请核对后清除', code: 'INVALID_RESPONSE');
    }
  }
  Json toJson() => {...write.toJson(), 'draft': !prepared};

  Future<Json> submit(AppController app) async {
    final generation = app.snapshotGeneration;
    write.serverUrl ??= app.api.baseUrl;
    void checkCurrent() {
      if (app.deleting || generation != app.snapshotGeneration) {
        throw ApiException('个人数据清理状态已变化，请核对运动账本后再操作');
      }
      if (write.serverUrl != app.api.baseUrl) {
        throw ApiException('此运动草稿属于 ${write.serverUrl}，请切回对应云端服务');
      }
    }

    checkCurrent();
    final stored = await app.device.read('pending_workout');
    checkCurrent();
    if (stored != null) {
      final saved = WorkoutRequest.fromJson(object(jsonDecode(stored)));
      if (saved.write.key != write.key) {
        throw ApiException('有一条运动草稿或未确认请求，请先在健身页处理它');
      }
      if (saved.prepared &&
          (!prepared || saved.write.encoded != write.encoded)) {
        throw ApiException('本机运动请求已进入发送状态，请在健身页按已保存的原请求重试');
      }
    }
    await app.device.write('pending_workout', jsonEncode(toJson()));
    checkCurrent();
    if (!prepared) {
      final context = await app.api.get('/workouts/context');
      checkCurrent();
      final version = context['version'];
      if (version is! String ||
          !RegExp(
            r'^[1-9][0-9]{0,18}:(0|[1-9][0-9]{0,18})$',
          ).hasMatch(version)) {
        throw ApiException('运动保存版本响应无效', code: 'INVALID_RESPONSE');
      }
      write = PendingWrite(
        '/workouts',
        {...write.payload, 'version': version},
        key: write.key,
        serverUrl: write.serverUrl,
      );
      prepared = true;
      await app.device.write('pending_workout', jsonEncode(toJson()));
      checkCurrent();
    }
    final result = await write.send(app.api);
    checkCurrent();
    // Keep the frozen request when response validation or local cleanup fails.
    if (result['id'] is! String || (result['id'] as String).isEmpty) {
      throw ApiException('运动保存结果无效，请保留原请求核对账本', code: 'INVALID_RESPONSE');
    }
    try {
      await app.device.write('pending_workout', null);
    } finally {
      app.refresh();
    }
    return result;
  }
}

class WorkoutPendingBanner extends StatelessWidget {
  const WorkoutPendingBanner({super.key});
  @override
  Widget build(BuildContext context) {
    final app = AppScope.of(context);
    return FutureBuilder<WorkoutRequest?>(
      future: app.device
          .read('pending_workout')
          .then(
            (raw) => raw == null
                ? null
                : WorkoutRequest.fromJson(object(jsonDecode(raw))),
          ),
      builder: (context, state) {
        if (state.hasError) {
          return Panel(
            child: Column(
              children: [
                Text('运动待处理内容无法读取：${state.error}'),
                action(
                  '清除损坏的本机待处理内容',
                  () => runTask(context, () async {
                    if (await confirm(
                      context,
                      '清除本机运动待处理内容？',
                      '内容无法读取。请求可能已在云端保存，请先核对运动账本；清除只影响本机。',
                    )) {
                      await app.device.write('pending_workout', null);
                      app.refresh();
                    }
                  }),
                ),
              ],
            ),
          );
        }
        if (!state.hasData) return const SizedBox.shrink();
        final request = state.data!;
        return Panel(
          color: const Color(0xFFFFF6E3),
          child: Column(
            crossAxisAlignment: CrossAxisAlignment.start,
            children: [
              Text(request.prepared ? '有一条运动保存请求的结果尚未确认' : '有一份尚未发送的运动草稿'),
              note(
                '日期 ${request.write.payload['local_date']} · ${request.write.serverUrl}',
              ),
              Wrap(
                spacing: 8,
                children: [
                  pill(
                    request.prepared ? '使用原内容重试' : '查看并提交本机草稿',
                    onTap: () => runTask(context, () async {
                      if (!request.prepared &&
                          !await confirm(
                            context,
                            '提交这份运动草稿？',
                            const JsonEncoder.withIndent(
                              '  ',
                            ).convert(request.write.payload),
                            label: '提交草稿',
                          )) {
                        return;
                      }
                      await request.submit(app);
                    }),
                  ),
                  pill(
                    '查看内容 / 放弃重试',
                    onTap: () => runTask(context, () async {
                      if (await confirm(
                        context,
                        '删除本机运动待处理内容？',
                        '${const JsonEncoder.withIndent('  ').convert(request.write.payload)}\n\n'
                            '${request.prepared ? '请求可能已在云端保存，请先核对账本。' : '草稿尚未发送。'}删除只影响本机待处理内容。',
                        label: '删除本机内容',
                      )) {
                        await app.device.write('pending_workout', null);
                        app.refresh();
                      }
                    }),
                  ),
                ],
              ),
            ],
          ),
        );
      },
    );
  }
}
