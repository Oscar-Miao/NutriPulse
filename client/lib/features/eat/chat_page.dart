import 'package:flutter/material.dart';
import '../../core/app_scope.dart';
import '../../core/api.dart';
import '../../core/agent_call.dart';
import '../../core/data.dart';
import '../../ui/design.dart';

Future<void> openChat(BuildContext context, {String? initialPrompt}) async {
  final app = AppScope.of(context);
  final saved = await app.device.read('chat:${app.api.baseUrl}');
  String id;
  if (saved != null &&
      context.mounted &&
      await confirm(context, '继续上次饮食对话？', '可以接着描述口味、食材和用餐需求。', label: '继续对话')) {
    id = saved;
  } else {
    id = (await app.api.post('/agent/chats')).s('id');
    await app.device.write('chat:${app.api.baseUrl}', id);
  }
  if (context.mounted) {
    await Navigator.push(
      context,
      MaterialPageRoute(
        builder: (_) => ChatPage(id: id, initialPrompt: initialPrompt),
      ),
    );
  }
}

class ChatPage extends StatefulWidget {
  final String id;
  final String? initialPrompt;
  const ChatPage({super.key, required this.id, this.initialPrompt});
  @override
  State<ChatPage> createState() => _ChatPageState();
}

class _ChatPageState extends State<ChatPage> {
  final input = TextEditingController();
  List<Json> messages = [];
  Json? proposal;
  bool busy = false, started = false, ended = false;
  String? error;
  AgentCall? call;
  String? pendingContent, taskStatus;
  bool allowExit = false, exiting = false;
  bool observing = false;
  bool _autoSentInitial = false;
  bool? historyRetained;
  @override
  void initState() {
    super.initState();
    final seed = widget.initialPrompt?.trim();
    if (seed != null && seed.isNotEmpty) {
      input.text = seed;
    }
  }

  @override
  void didChangeDependencies() {
    super.didChangeDependencies();
    if (!started) {
      started = true;
      load();
    }
  }

  Future<void> load() async {
    final app = AppScope.of(context);
    setState(() => busy = true);
    try {
      await runTask(context, () async {
        final chat = await app.api.get('/agent/chats/${widget.id}');
        if (mounted) {
          setState(() {
            messages = chat
                .rows('messages')
                .map((m) => {...m, 'content': m['content_redacted']})
                .toList();
            ended =
                chat.obj('session')['status'] != 'ACTIVE' ||
                chat['context_expired'] == true;
            historyRetained = chat['history_retained'] as bool;
            proposal = messages
                .where(
                  (m) =>
                      m['role'] == 'assistant' &&
                      m['structured_payload'] != null,
                )
                .lastOrNull
                ?.obj('structured_payload');
          });
          final pending = chat.obj('pending_task');
          if (call == null && pending.isNotEmpty) {
            call = AgentCall.observe(app.api.fork(), pending.s('id'));
            setState(() {
              busy = true;
              observing = true;
            });
            try {
              await call!.run((state) {
                if (mounted) setState(() => taskStatus = state.s('status'));
              });
              if (mounted) {
                observing = false;
                await load();
              }
            } on ApiException catch (e) {
              if (mounted) setState(() => error = e.toString());
            } finally {
              if (mounted) setState(() => busy = false);
            }
          }
        }
      });
    } finally {
      if (mounted) setState(() => busy = false);
    }
    final seed = widget.initialPrompt?.trim();
    if (mounted &&
        !_autoSentInitial &&
        seed != null &&
        seed.isNotEmpty &&
        !ended &&
        call == null) {
      _autoSentInitial = true;
      input.text = seed;
      await send();
    }
  }

  Future<void> send() async {
    final content = call == null || call!.terminal
        ? input.text.trim()
        : pendingContent!;
    if (content.isEmpty || content.length > 1000) {
      message(context, '请输入1–1000字的需求');
      return;
    }
    setState(() {
      busy = true;
      error = null;
    });
    try {
      if (call == null || call!.terminal) {
        call?.close();
        observing = false;
        pendingContent = content;
        call = AgentCall(AppScope.of(context).api.fork(), {
          'kind': 'food_chat',
          'chat_id': widget.id,
          'payload': {'content': content},
        });
      }
      final reply = await call!.run((state) {
        if (mounted) setState(() => taskStatus = state.s('status'));
      });
      if (!mounted) return;
      applyReply(reply);
    } on Exception catch (e) {
      if (mounted) setState(() => error = e.toString());
    } finally {
      if (mounted) setState(() => busy = false);
    }
    final seed = widget.initialPrompt?.trim();
    if (mounted &&
        !_autoSentInitial &&
        seed != null &&
        seed.isNotEmpty &&
        !ended &&
        call == null) {
      _autoSentInitial = true;
      input.text = seed;
      await send();
    }
  }

  void applyReply(Json reply) => setState(() {
    messages.add({'role': 'user', 'content': pendingContent});
    messages.add({'role': 'assistant', 'content': reply['reply']});
    proposal = reply['proposal'] == null ? null : reply.obj('proposal');
    input.clear();
    pendingContent = null;
    error = null;
  });

  Future<void> query() async {
    setState(() => busy = true);
    try {
      final reply = await call!.query();
      if (mounted) {
        if (observing) {
          observing = false;
          await load();
        } else {
          applyReply(reply);
        }
      }
    } on ApiException catch (e) {
      if (mounted) setState(() => error = e.toString());
    } finally {
      if (mounted) setState(() => busy = false);
    }
    final seed = widget.initialPrompt?.trim();
    if (mounted &&
        !_autoSentInitial &&
        seed != null &&
        seed.isNotEmpty &&
        !ended &&
        call == null) {
      _autoSentInitial = true;
      input.text = seed;
      await send();
    }
  }

  Future<void> cancel() async {
    await call?.cancel();
    if (mounted) {
      setState(() {
        taskStatus = call?.latest?.s('status');
        if (taskStatus == 'CANCELLED' || taskStatus == 'TIMED_OUT') {
          pendingContent = null;
        }
      });
    }
  }

  Future<void> leave() async {
    if (exiting) return;
    final app = AppScope.of(context);
    setState(() => exiting = true);
    try {
      try {
        await cancel();
        if (historyRetained == false) {
          final closed = await app.api.post('/agent/chats/${widget.id}/close');
          if (closed['history_retained'] == false) {
            await app.device.write('chat:${app.api.baseUrl}', null);
          }
        }
      } on ApiException catch (e) {
        if (!mounted ||
            !await confirm(
              context,
              '未能确认关闭对话',
              '$e\n云端任务最多运行 60 秒，仍然离开？',
              label: '离开',
            )) {
          return;
        }
      }
      if (!mounted) return;
      setState(() => allowExit = true);
      await WidgetsBinding.instance.endOfFrame;
      if (mounted) Navigator.pop(context);
    } finally {
      if (mounted) setState(() => exiting = false);
    }
  }

  @override
  void dispose() {
    call?.close();
    input.dispose();
    super.dispose();
  }

  @override
  Widget build(BuildContext context) {
    final app = AppScope.of(context);
    return PopScope(
      canPop:
          allowExit ||
          (!busy &&
              (call == null || call!.terminal) &&
              historyRetained != false),
      onPopInvokedWithResult: (didPop, _) {
        if (!didPop) runTask(context, leave);
      },
      child: Scaffold(
        appBar: AppBar(title: const Text('AI 饮食顾问')),
        body: SafeArea(
          child: Column(
            children: [
              if (historyRetained == false)
                note('本次对话不保存到历史；退出或确认后清除云端会话上下文，闲置 30 分钟后失效。'),
              Expanded(
                child: ListView(
                  padding: const EdgeInsets.all(20),
                  children: [
                    Panel(
                      color: P.softGreen,
                      child: note('告诉我你想吃什么、有什么食材或准备在哪用餐。方案只会在你确认后预记入饮食页。'),
                    ),
                    for (final m in messages)
                      Align(
                        alignment: m['role'] == 'user'
                            ? Alignment.centerRight
                            : Alignment.centerLeft,
                        child: Container(
                          constraints: const BoxConstraints(maxWidth: 340),
                          margin: const EdgeInsets.only(bottom: 12),
                          child: Panel(
                            color: m['role'] == 'user'
                                ? P.softGreen
                                : Colors.white,
                            child: Text(m.s('content')),
                          ),
                        ),
                      ),
                    if (busy &&
                        pendingContent != null &&
                        pendingContent!.isNotEmpty) ...[
                      Align(
                        alignment: Alignment.centerRight,
                        child: Container(
                          constraints: const BoxConstraints(maxWidth: 340),
                          margin: const EdgeInsets.only(bottom: 12),
                          child: Panel(
                            color: P.softGreen,
                            child: Text(pendingContent!),
                          ),
                        ),
                      ),
                      Align(
                        alignment: Alignment.centerLeft,
                        child: Container(
                          constraints: const BoxConstraints(maxWidth: 340),
                          margin: const EdgeInsets.only(bottom: 12),
                          child: Panel(
                            color: Colors.white,
                            child: Row(
                              mainAxisSize: MainAxisSize.min,
                              children: [
                                const SizedBox(
                                  width: 16,
                                  height: 16,
                                  child: CircularProgressIndicator(
                                    strokeWidth: 2,
                                    color: P.blue,
                                  ),
                                ),
                                const SizedBox(width: 10),
                                Flexible(
                                  child: Text(
                                    'AI 顾问正在结合你的热量预算、忌口与菜谱思考中（${agentStatusLabels[taskStatus] ?? '生成中'}，约需 10–25 秒）…',
                                    style: const TextStyle(
                                      fontSize: 13,
                                      color: P.secondary,
                                    ),
                                  ),
                                ),
                              ],
                            ),
                          ),
                        ),
                      ),
                    ],
                    if (proposal != null)
                      Panel(
                        color: const Color(0xFFF0F8FD),
                        child: Column(
                          crossAxisAlignment: CrossAxisAlignment.start,
                          children: [
                            section('待确认方案'),
                            if (proposal!['recipe_name'] != null)
                              Text(
                                proposal!.s('recipe_name'),
                                style: const TextStyle(
                                  fontWeight: FontWeight.w700,
                                ),
                              ),
                            for (final item in proposal!.rows('items'))
                              ListTile(
                                contentPadding: EdgeInsets.zero,
                                title: Text(item.s('name')),
                                subtitle: Text(
                                  '${display(item['grams'])}g · ${display(item['kcal'])} kcal',
                                ),
                                trailing: Text(
                                  ((item['allergens'] as List?) ?? []).join(
                                    '、',
                                  ),
                                ),
                              ),
                            note(
                              '估算价格 ${proposal!['estimated_cost_cny'] == null ? '未知' : '¥${proposal!['estimated_cost_cny']}'}',
                            ),
                            note(
                              '碳水 ${display(knownTotal(proposal!.rows('items'), 'carb_g'), 1)}g · 蛋白 ${display(knownTotal(proposal!.rows('items'), 'protein_g'), 1)}g · 脂肪 ${display(knownTotal(proposal!.rows('items'), 'fat_g'), 1)}g',
                            ),
                            action(
                              '确认方案并加入饮食计划',
                              busy || ended || (call != null && !call!.terminal)
                                  ? null
                                  : () => runTask(context, () async {
                                      if (!await confirm(
                                        context,
                                        '确认预记入饮食页？',
                                        '加入计划后不计入实际摄入，吃过后再确认。',
                                      )) {
                                        return;
                                      }
                                      setState(() => busy = true);
                                      try {
                                        await app.api.post(
                                          '/agent/chats/${widget.id}/accept',
                                        );
                                        await app.device.write(
                                          'chat:${app.api.baseUrl}',
                                          null,
                                        );
                                        app.navigate(0);
                                        if (context.mounted) {
                                          Navigator.pop(context);
                                        }
                                      } finally {
                                        if (mounted) {
                                          setState(() => busy = false);
                                        }
                                      }
                                    }),
                            ),
                          ],
                        ),
                      ),
                    if (ended) note('此对话已结束，请返回创建新对话。'),
                    if (error != null)
                      Text(error!, style: const TextStyle(color: P.red)),
                    if (taskStatus != null)
                      note(agentStatusLabels[taskStatus] ?? taskStatus!),
                    if (!busy && error != null && call?.id == null)
                      action('使用原内容重试', send),
                    if (!busy &&
                        call?.id != null &&
                        (pendingContent != null || observing))
                      action('查询任务状态', query),
                  ],
                ),
              ),
              if (busy) const LinearProgressIndicator(color: P.green),
              if (call != null && !call!.terminal)
                TextButton(
                  onPressed: exiting ? null : () => runTask(context, cancel),
                  child: Text(exiting ? '正在取消…' : '取消生成'),
                ),
              Padding(
                padding: const EdgeInsets.all(12),
                child: Row(
                  crossAxisAlignment: CrossAxisAlignment.end,
                  children: [
                    Expanded(
                      child: TextField(
                        controller: input,
                        enabled:
                            !busy && !ended && (call == null || call!.terminal),
                        minLines: 1,
                        maxLines: 4,
                        maxLength: 1000,
                        decoration: const InputDecoration(
                          hintText: '例如：今晚想吃清淡一点，只有30分钟',
                        ),
                      ),
                    ),
                    const SizedBox(width: 8),
                    Padding(
                      padding: const EdgeInsets.only(bottom: 22),
                      child: IconButton.filled(
                        onPressed:
                            busy || ended || (call != null && !call!.terminal)
                            ? null
                            : send,
                        icon: const Icon(Icons.send_rounded),
                      ),
                    ),
                  ],
                ),
              ),
            ],
          ),
        ),
      ),
    );
  }
}
