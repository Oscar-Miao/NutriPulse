import 'dart:convert';
import 'package:flutter/material.dart';
import 'package:flutter/services.dart';
import '../../core/api.dart';
import '../../core/app_scope.dart';
import '../../core/data.dart';
import '../../ui/design.dart';
import '../../ui/forms.dart';

class PrivacyPage extends StatefulWidget {
  const PrivacyPage({super.key});
  @override
  State<PrivacyPage> createState() => _PrivacyPageState();
}

class _PrivacyPageState extends State<PrivacyPage> {
  Json? saved, photo;
  bool sharing = false, busy = false, started = false;
  int chatDays = 90, photoDays = 7;
  String? error;
  String? localError;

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
    setState(() {
      busy = true;
      error = null;
      saved = null;
    });
    try {
      try {
        final local = await app.device.photoPolicy();
        if (mounted) {
          setState(() {
            photo = local;
            localError = null;
          });
        }
      } on PlatformException catch (e) {
        if (mounted) setState(() => localError = '本机草稿状态读取失败：$e');
      }
      final settings = await app.api.get('/privacy/settings');
      if (mounted) {
        setState(() {
          saved = settings;
          sharing = settings['agent_sharing_enabled'] as bool;
          chatDays = settings['chat_retention_days'] as int;
          photoDays = settings['photo_retention_days'] as int;
        });
      }
      // The server policy is authoritative; opening settings also reconciles this device.
      try {
        await app.device.setPhotoRetention(
          settings['photo_retention_days'] as int,
        );
        final info = await app.device.photoPolicy();
        if (mounted) {
          setState(() {
            photo = info;
            localError = null;
          });
        }
      } on PlatformException catch (e) {
        if (mounted) setState(() => localError = '云端设置已读取，本机照片策略未同步：$e');
      }
    } on Exception catch (e) {
      if (mounted) setState(() => error = e.toString());
    } finally {
      if (mounted) setState(() => busy = false);
    }
  }

  Future<void> save() async {
    if (sharing &&
        saved!['agent_sharing_enabled'] != true &&
        !await confirm(
          context,
          '允许联网 AI 共享？',
          '识餐照片、你输入的对话，以及生成建议所需的营养预算、偏好和过敏限制会发送到云端配置的第三方大模型接口。'
              '服务不会主动发送昵称或完整身体档案。请勿在对话中输入身份信息；已发送内容无法撤回。',
          label: '允许共享',
        )) {
      return;
    }
    if (!mounted) return;
    if ((chatDays < (saved!['chat_retention_days'] as int) ||
            (photoDays != -1 &&
                (saved!['photo_retention_days'] == -1 ||
                    photoDays < (saved!['photo_retention_days'] as int)))) &&
        !await confirm(
          context,
          '缩短保留时间？',
          '超出新期限的内容会永久清除；选择不保存对话会立即清除已有对话正文。'
              '已确认的饮食账本保留。旧备份和已导出文件需你另行管理。',
          label: '保存并清理',
        )) {
      return;
    }
    if (!mounted) return;
    final app = AppScope.of(context);
    setState(() {
      busy = true;
      error = null;
    });
    try {
      final result = await app.api.put('/privacy/settings', {
        'agent_sharing_enabled': sharing,
        'chat_retention_days': chatDays,
        'photo_retention_days': photoDays,
        'version': saved!['version'],
      });
      if (mounted) setState(() => saved = result);
      try {
        await app.device.setPhotoRetention(photoDays);
      } on PlatformException catch (e) {
        throw ApiException('云端设置已保存，本机照片策略同步失败，请重新读取设置', cause: e);
      }
      final info = await app.device.photoPolicy();
      if (mounted) {
        setState(() => photo = info);
        message(context, '隐私设置已保存');
      }
    } on Exception catch (e) {
      if (mounted) setState(() => error = e.toString());
    } finally {
      app.refresh();
      if (mounted) setState(() => busy = false);
    }
  }

  @override
  Widget build(BuildContext context) {
    final app = AppScope.of(context);
    return Scaffold(
      appBar: AppBar(title: const Text('个人数据与隐私')),
      body: PageBody(
        children: [
          if (busy) const LinearProgressIndicator(),
          if (error != null) note(error!, color: P.red),
          if (localError != null) note(localError!, color: P.red),
          if (saved == null) action('重新读取设置', busy ? null : load),
          if (saved != null) ...[
            Panel(
              child: Column(
                crossAxisAlignment: CrossAxisAlignment.start,
                children: [
                  SwitchListTile(
                    contentPadding: EdgeInsets.zero,
                    title: const Text('允许联网 AI 共享'),
                    subtitle: const Text('默认关闭；关闭后使用本地规则推荐和手工记餐'),
                    value: sharing,
                    onChanged: busy
                        ? null
                        : (value) => setState(() => sharing = value),
                  ),
                  note('关闭共享会终止本地在途连接；第三方是否停止计算和删除已接收数据，取决于其服务。'),
                  note('保存新的隐私策略会结束云端当前 AI 任务，需要时请重新生成。'),
                  DropdownButtonFormField<int>(
                    initialValue: chatDays,
                    key: ValueKey('chat-$chatDays'),
                    decoration: const InputDecoration(labelText: '对话保留'),
                    items: const [
                      DropdownMenuItem(value: 0, child: Text('不保存对话')),
                      DropdownMenuItem(value: 30, child: Text('30 天')),
                      DropdownMenuItem(value: 90, child: Text('90 天')),
                    ],
                    onChanged: busy
                        ? null
                        : (value) => setState(() => chatDays = value!),
                  ),
                  note('不保存时仅在当前云端会话进程内暂存决策上下文，退出或确认后清除；闲置 30 分钟后失效。'),
                  const SizedBox(height: 12),
                  DropdownButtonFormField<int>(
                    initialValue: photoDays,
                    key: ValueKey('photo-$photoDays'),
                    decoration: const InputDecoration(labelText: '本机照片草稿保留'),
                    items: const [
                      DropdownMenuItem(value: 0, child: Text('不保留')),
                      DropdownMenuItem(value: 7, child: Text('7 天')),
                      DropdownMenuItem(value: -1, child: Text('长期保留')),
                    ],
                    onChanged: busy
                        ? null
                        : (value) => setState(() => photoDays = value!),
                  ),
                  note('云端不保存原图。本机草稿需你主动保存，使用加密存储；后台清理由系统调度，读取前也会检查到期。'),
                  note(
                    'Agent 审计保留 ${saved!['audit_retention_days']} 天；诊断报告长期保留，可分类清空。',
                  ),
                  if (sharing != (saved!['agent_sharing_enabled'] as bool) ||
                      chatDays != (saved!['chat_retention_days'] as int) ||
                      photoDays != (saved!['photo_retention_days'] as int))
                    Container(
                      margin: const EdgeInsets.only(top: 6, bottom: 8),
                      padding: const EdgeInsets.all(10),
                      decoration: BoxDecoration(
                        color: const Color(0xFFFFF6E3),
                        borderRadius: BorderRadius.circular(10),
                      ),
                      child: Text(
                        !sharing && (saved!['agent_sharing_enabled'] as bool)
                            ? '已切换为关闭联网 AI 共享（尚未生效），请点击下方「保存隐私设置」确认生效。'
                            : '当前有未保存的隐私设置更改，请点击下方「保存隐私设置」使其生效。',
                        style: const TextStyle(
                          fontSize: 12.5,
                          color: Color(0xFF92400E),
                          fontWeight: FontWeight.w600,
                        ),
                      ),
                    ),
                  action(busy ? '正在保存…' : '保存隐私设置', busy ? null : save),
                  TextButton(
                    onPressed: busy ? null : load,
                    child: const Text('重新读取最新设置'),
                  ),
                ],
              ),
            ),
            action(
              '导出或分类清空个人数据',
              busy
                  ? null
                  : () async {
                      await privacySheet(context);
                      if (mounted) await load();
                    },
            ),
            note('清空当前数据不会改写既有备份或系统健康平台中的原始记录。'),
          ],
          if (photo != null)
            Panel(
              child: Column(
                crossAxisAlignment: CrossAxisAlignment.start,
                children: [
                  section('本机照片草稿'),
                  note(
                    photo?['has_draft'] == true
                        ? '当前设备有一张加密草稿。'
                        : '当前设备没有照片草稿。',
                  ),
                  if (photo?['expires_at'] != null)
                    note(
                      '到期时间 ${DateTime.fromMillisecondsSinceEpoch(photo!['expires_at'] as int).toLocal()}',
                    ),
                  action(
                    '删除本机照片草稿',
                    photo?['has_draft'] != true
                        ? null
                        : () => runTask(context, () async {
                            if (!await confirm(
                              context,
                              '删除本机照片草稿？',
                              '删除后无法恢复。已记录的饮食账本保留。',
                            )) {
                              return;
                            }
                            await app.device.clearPhotoDraft();
                            final info = await app.device.photoPolicy();
                            if (mounted) setState(() => photo = info);
                            app.refresh();
                          }),
                    color: P.red,
                  ),
                ],
              ),
            ),
        ],
      ),
    );
  }
}

Future<void> privacySheet(BuildContext context) async {
  final app = AppScope.of(context);
  await editSheet(
    context,
    '个人数据与隐私',
    [
      const Field(
        'category',
        '数据类别',
        choices: {
          'all': '全部个人数据',
          'diet': '饮食记录',
          'fitness': '运动与设备',
          'agent': 'AI 对话与推荐',
          'profile': '身体档案',
        },
      ),
      const Field(
        'operation',
        '操作',
        choices: {
          'export': '导出 JSON',
          'diagnostics': '导出脱敏连接诊断',
          'delete': '预览并清空数据',
        },
      ),
    ],
    (body) async {
      final category = body['category'];
      if (body['operation'] == 'delete') {
        final preview = await app.api.get(
          '/privacy/delete-preview?category=$category',
        );
        if (!context.mounted) return;
        await editSheet(
          context,
          '确认永久清空',
          [
            Field(
              'phrase',
              '输入：${preview['confirmation_phrase']}',
              required: true,
            ),
          ],
          (typed) async {
            if (typed['phrase'] != preview['confirmation_phrase']) {
              throw ApiException('确认短语不匹配');
            }
            await app.deletePersonal(category, typed['phrase']);
          },
          introduction: note(
            '${preview['impact']}\n涉及约 ${preview['record_count']} 条记录，无法撤销。',
            color: P.red,
          ),
          button: '永久清空',
        );
      } else {
        if (!context.mounted ||
            !await confirm(context, '导出个人数据', '文件包含健康详情或使用记录，请保存到可信位置。')) {
          return;
        }
        final data = await app.api.get(
          body['operation'] == 'diagnostics'
              ? '/diagnostics/logs?limit=500'
              : '/privacy/export?category=$category',
        );
        await app.device.saveFile(
          'NutriPulse-$category-${today()}.json',
          Uint8List.fromList(
            utf8.encode(const JsonEncoder.withIndent('  ').convert(data)),
          ),
          'application/json',
        );
      }
    },
    button: '继续',
  );
}
