import 'dart:convert';
import 'api.dart';
import 'data.dart';
import 'native_device.dart';

const bodyTypes = ['body_weight', 'body_fat'];

List<Json> bodySyncStates(Json context) {
  if (context['items'] is! List ||
      (context['items'] as List).any((row) => row is! Json)) {
    throw ApiException('身体同步进度响应无效', code: 'INVALID_RESPONSE');
  }
  final states = context.rows('items');
  if (states.length != 2 ||
      states.map((row) => row['record_type']).toSet().length != 2 ||
      states.any(
        (row) =>
            !bodyTypes.contains(row['record_type']) ||
            row['version'] is! String ||
            !RegExp(r'^[1-9][0-9]*:[0-9]+$').hasMatch(row['version']),
      )) {
    throw ApiException('身体同步进度字段无效', code: 'INVALID_RESPONSE');
  }
  for (final state in states) {
    validateBodyCursor(state['cursor']);
  }
  return states;
}

void validateBodyCursor(dynamic cursor) {
  if (cursor == null) return;
  if (cursor is! Json ||
      !['SNAPSHOT', 'CHANGES'].contains(cursor['phase']) ||
      !['all', 'recent'].contains(cursor['history_mode']) ||
      cursor['changes_token'] is! String ||
      (cursor['changes_token'] as String).isEmpty ||
      cursor['end_at'] is! String ||
      [
        'page_token',
        'run_id',
        'start_at',
      ].any((key) => cursor[key] != null && cursor[key] is! String)) {
    throw ApiException('身体同步游标格式无效，请核对后重新读取', code: 'INVALID_RESPONSE');
  }
}

/// Each page is encrypted before POST; only the server's committed cursor resumes a read.
class HealthBodySync {
  final ApiClient api;
  final NativeDevice device;
  final String connection;
  final void Function() checkCurrent;
  final void Function() onPage;
  HealthBodySync(
    this.api,
    this.device,
    this.connection,
    this.checkCurrent,
    this.onPage,
  );

  Future<void> run(List<String> types) async {
    final saved = await device.read('pending_body_sync');
    checkCurrent();
    if (saved != null) {
      final value = jsonDecode(saved);
      if (value is! Json ||
          value['key'] is! String ||
          !RegExp(r'^[0-9a-f]{32}$').hasMatch(value['key']) ||
          value['server_url'] is! String ||
          value['path'] != '/devices/$connection/samples' ||
          value['payload'] is! Json) {
        throw ApiException(
          '本机身体同步页格式无效或属于其他连接，请核对进度后清除',
          code: 'INVALID_RESPONSE',
        );
      }
      final page = (value['payload'] as Json)['sync_page'];
      if (page is! Json || !bodyTypes.contains(page['record_type'])) {
        throw ApiException('本机身体同步页缺少类型，请核对后清除', code: 'INVALID_RESPONSE');
      }
      if (!types.contains(page['record_type'])) {
        throw ApiException('待处理身体页的读取权限已撤销，请先核对授权或清除本机待处理页');
      }
      if (page['after_cursor'] == null) {
        throw ApiException('本机身体同步页缺少后续游标，请核对后清除', code: 'INVALID_RESPONSE');
      }
      validateBodyCursor(page['after_cursor']);
      await submit(PendingWrite.fromJson(value));
    }
    for (final kind in types) {
      bool complete;
      do {
        final context = await api.get('/devices/$connection/body-sync');
        checkCurrent();
        final states = bodySyncStates(context);
        final state = states.singleWhere((row) => row['record_type'] == kind);
        final read = await device.healthBodyPage(
          kind,
          state['cursor'] as Json?,
        );
        checkCurrent();
        if (read['samples'] is! List ||
            (read['samples'] as List).length > 1000 ||
            read['complete'] is! bool ||
            read['after_cursor'] == null) {
          throw ApiException('健康平台未返回完整的身体同步页', code: 'INVALID_RESPONSE');
        }
        validateBodyCursor(read['after_cursor']);
        final write = PendingWrite('/devices/$connection/samples', {
          'samples': read['samples'],
          'sync_page': {
            'record_type': kind,
            'version': state['version'],
            'before_cursor': state['cursor'],
            'after_cursor': read['after_cursor'],
            'complete': read['complete'],
          },
        }, serverUrl: api.baseUrl);
        await device.write('pending_body_sync', jsonEncode(write.toJson()));
        checkCurrent();
        await submit(write);
        complete = read['complete'] as bool;
      } while (!complete);
    }
  }

  Future<void> submit(PendingWrite write) async {
    final page = write.payload.obj('sync_page');
    await device.ensureHealthBodyAccess(
      page['record_type'] as String,
      page.obj('after_cursor')['history_mode'] as String,
    );
    checkCurrent();
    final result = await write.send(api);
    checkCurrent();
    if (result['sync_version'] is! String ||
        !RegExp(r'^[1-9][0-9]*:[0-9]+$').hasMatch(result['sync_version']) ||
        [
          'imported',
          'updated',
          'duplicates',
          'deleted',
          'obsolete',
          'unseen',
          'restored',
        ].any((key) => result[key] is! int || result[key] < 0)) {
      throw ApiException('身体页提交结果无效，请保留原页核对进度', code: 'INVALID_RESPONSE');
    }
    await device.write('pending_body_sync', null);
    checkCurrent();
    onPage();
  }
}
