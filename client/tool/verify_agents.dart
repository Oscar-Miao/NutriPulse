import 'dart:convert';
import 'dart:io';
import 'package:nutripulse/core/api.dart';
import 'package:nutripulse/core/agent_call.dart';
import 'package:nutripulse/core/data.dart';

void check(bool ok, String text) {
  if (!ok) throw StateError(text);
  stdout.writeln('PASS $text');
}

Future<void> main(List<String> args) async {
  if (!(args.length == 2 ||
      (args.length == 3 && args[2] == '--privacy-policy'))) {
    throw ArgumentError(
      'Usage: dart run tool/verify_agents.dart QA_SERVER_URL TEST_JPEG [--privacy-policy]\n'
      '--privacy-policy clears chat history and changes consent; use only an isolated synthetic database.',
    );
  }
  final api = ApiClient(baseUrl: args[0]);
  Future<Json> runAgent(Json request) async {
    final call = AgentCall(api.fork(), request);
    try {
      return await call.run((state) {
        stdout.writeln('TASK ${state['kind']} ${state['status']}');
      });
    } finally {
      call.close();
    }
  }

  try {
    final result = await runAgent({
      'kind': 'food_vision',
      'scan_operation_key': operationKey(),
      'payload': {
        'image_base64': base64Encode(await File(args[1]).readAsBytes()),
        'mime_type': 'image/jpeg',
      },
    });
    check(
      result['status'] == 'REVIEW_REQUIRED' &&
          result.obj('result').rows('items').isNotEmpty,
      'vision response enters human review',
    );
    final item = result.obj('result').rows('items').first;
    final reviewed = {
      'local_date': today(),
      'meal_type': 'snack',
      'items': [
        {
          'display_name': item['name'],
          'amount': 120,
          'grams': 120,
          'unit': 'g',
          'kcal': 139.2,
          'carb_g': 31.1,
          'protein_g': 3.1,
          'fat_g': .4,
          'user_edited': true,
        },
      ],
    };
    final meal = await api.post(
      '/food-scans/${result['id']}/confirm',
      reviewed,
    );
    final again = await api.post(
      '/food-scans/${result['id']}/confirm',
      reviewed,
    );
    check(
      meal['id'] == again['id'] && meal['status'] == 'CONSUMED',
      'reviewed photo confirms exactly one consumed meal',
    );
    check(
      meal.rows('items').first.n('grams') == 120,
      'manual photo correction is preserved',
    );
    final chat = await api.post('/agent/chats');
    await runAgent({
      'kind': 'food_chat',
      'chat_id': chat['id'],
      'payload': {'content': '今天想吃清淡一点'},
    });
    final reply = await runAgent({
      'kind': 'food_chat',
      'chat_id': chat['id'],
      'payload': {'content': '请给我一份晚餐方案'},
    });
    check(
      reply.obj('proposal').rows('items').isNotEmpty,
      'multi-turn chat returns a server-validated proposal',
    );
    final history = await api.get('/agent/chats/${chat['id']}');
    check(
      history.rows('messages').length == 4 &&
          history
              .rows('messages')
              .every((m) => m.s('content_redacted').isNotEmpty),
      'conversation can reopen with full visible message history',
    );
    final accepted = await api.post('/agent/chats/${chat['id']}/accept');
    final acceptedAgain = await api.post('/agent/chats/${chat['id']}/accept');
    check(
      accepted['meal_id'] == acceptedAgain['meal_id'] &&
          accepted['status'] == 'PLANNED',
      'confirmed chat proposal creates one planned meal',
    );
    if (args.length == 3) {
      final original = await api.get('/privacy/settings');
      final policy = await api.put('/privacy/settings', {
        'agent_sharing_enabled': true,
        'chat_retention_days': 0,
        'photo_retention_days': 7,
        'version': original['version'],
      });
      final cleared = await api.get('/agent/chats/${chat['id']}');
      check(
        cleared.rows('messages').isEmpty,
        'disabling history clears old chat content',
      );
      final unsaved = await api.post('/agent/chats');
      for (final text in ['今天想吃清淡一点', '请给我一份晚餐方案']) {
        await runAgent({
          'kind': 'food_chat',
          'chat_id': unsaved['id'],
          'payload': {'content': text},
        });
      }
      final active = await api.get('/agent/chats/${unsaved['id']}');
      check(
        active['history_retained'] == false &&
            active.rows('messages').length == 4,
        'unsaved conversation keeps multiple turns only in live context',
      );
      await api.post('/agent/chats/${unsaved['id']}/close');
      final closed = await api.get('/agent/chats/${unsaved['id']}');
      check(
        closed['session']['status'] == 'CLOSED' &&
            closed.rows('messages').isEmpty,
        'closing unsaved conversation removes its live content',
      );
      final disabled = await api.put('/privacy/settings', {
        'agent_sharing_enabled': false,
        'chat_retention_days': 0,
        'photo_retention_days': 7,
        'version': policy['version'],
      });
      check(
        disabled['agent_sharing_enabled'] == false,
        'sharing can be revoked',
      );
      final blocked = await api.post('/agent/chats');
      try {
        await runAgent({
          'kind': 'food_chat',
          'chat_id': blocked['id'],
          'payload': {'content': '不得外发'},
        });
        throw StateError('Sharing off must reject task submission');
      } on ApiException catch (error) {
        check(
          error.code == 'AGENT_SHARING_DISABLED',
          'sharing off rejects new model tasks',
        );
      }
    }
  } finally {
    api.close();
  }
}
