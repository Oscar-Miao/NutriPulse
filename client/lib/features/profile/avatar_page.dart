import 'dart:convert';
import 'package:flutter/material.dart';
import 'package:flutter/services.dart';
import '../../core/api.dart';
import '../../core/app_scope.dart';
import '../../core/data.dart';
import '../../ui/design.dart';
import 'avatar_view.dart';

class AvatarPage extends StatefulWidget {
  const AvatarPage({super.key});
  @override
  State<AvatarPage> createState() => _AvatarPageState();
}

class _AvatarPageState extends State<AvatarPage> {
  Json? current;
  Uint8List? selected;
  PendingWrite? pending;
  bool started = false,
      initialized = false,
      busy = false,
      submitting = false,
      dirty = false;
  String? error;

  @override
  void didChangeDependencies() {
    super.didChangeDependencies();
    if (!started) {
      started = true;
      initialize();
    }
  }

  Future<void> initialize() async {
    setState(() {
      busy = true;
      error = null;
    });
    try {
      final app = AppScope.of(context);
      final stored = await app.device.read('pending_avatar');
      if (stored != null) {
        final raw = jsonDecode(stored);
        if (raw is! Map<String, dynamic> ||
            raw['path'] != '/profile/avatar' ||
            raw['key'] is! String ||
            !RegExp(r'^[A-Za-z0-9._:-]{1,128}$').hasMatch(raw['key']) ||
            raw['server_url'] is! String ||
            raw['payload'] is! Map<String, dynamic>) {
          throw ApiException('本机头像请求无效，请先核对并明确清除', code: 'INVALID_RESPONSE');
        }
        final body = raw['payload'] as Json;
        final image = body['image_base64'];
        if (body['version'] is! String ||
            !RegExp(
              r'^[1-9][0-9]{0,18}:(?:0|[1-9][0-9]{0,18})$',
            ).hasMatch(body['version']) ||
            !body.containsKey('image_base64') ||
            image == null && body['mime_type'] != null ||
            image != null &&
                (image is! String ||
                    image.length > 4700000 ||
                    !image.startsWith('/9j/') ||
                    !avatarBase64Pattern.hasMatch(image) ||
                    body['mime_type'] != 'image/jpeg')) {
          throw ApiException('本机头像请求内容无效，请先核对并明确清除', code: 'INVALID_RESPONSE');
        }
        pending = PendingWrite.fromJson(raw);
        selected = image == null ? null : base64Decode(image);
        dirty = true;
      }
      initialized = true;
      await readCurrent();
    } on Exception catch (failure) {
      if (mounted) setState(() => error = failure.toString());
    } finally {
      if (mounted) setState(() => busy = false);
    }
  }

  Future<void> readCurrent() async {
    final result = await AppScope.of(context).api.get('/profile/avatar');
    validateAvatar(result);
    await validateAvatarPixels(result);
    if (mounted) setState(() => current = result);
  }

  Future<void> choose() async {
    setState(() {
      busy = true;
      error = null;
    });
    try {
      final bytes = await AppScope.of(context).device.photo(false);
      if (bytes != null) {
        if (bytes.isEmpty || bytes.length > 3500000) {
          throw ApiException('请选择 3.5 MB 以内的有效头像照片');
        }
        if (mounted) {
          setState(() {
            selected = bytes;
            dirty = true;
          });
        }
      }
    } on Exception catch (failure) {
      if (mounted) setState(() => error = failure.toString());
    } finally {
      if (mounted) setState(() => busy = false);
    }
  }

  Future<void> save() async {
    final app = AppScope.of(context);
    if (app.deleting) {
      setState(() => error = '正在清空个人数据，请完成后再处理头像');
      return;
    }
    if (pending == null) {
      if (!await confirm(
        context,
        selected == null ? '移除当前头像？' : '保存这张头像？',
        '头像只保存到当前云端服务，不发送给联网 AI，保留至手动移除或清空档案。替换后不保留旧图片副本；已导出的文件和备份需单独管理。',
        label: selected == null ? '移除头像' : '保存头像',
      )) {
        return;
      }
      if (!mounted) return;
      pending = PendingWrite('/profile/avatar', {
        'version': current!['version'],
        'image_base64': selected == null ? null : base64Encode(selected!),
        'mime_type': selected == null ? null : 'image/jpeg',
      }, serverUrl: app.api.baseUrl);
    }
    setState(() {
      busy = true;
      submitting = true;
      error = null;
    });
    try {
      await app.device.write('pending_avatar', jsonEncode(pending!.toJson()));
      final response = await pending!.send(app.api);
      validateAvatar(response['current']);
      await validateAvatarPixels(response.obj('current'));
      if (response['applied_revision'] is! int ||
          response['superseded'] is! bool) {
        throw ApiException('头像保存响应无效，保留原请求供核对', code: 'INVALID_RESPONSE');
      }
      if (mounted) setState(() => current = response.obj('current'));
      app.snapshotGeneration++;
      try {
        await app.device.write(
          'read_snapshot:profile:${app.api.baseUrl}',
          null,
        );
        await app.device.write('pending_avatar', null);
      } on PlatformException catch (failure) {
        throw ApiException('云端操作已完成，本机缓存或请求清理失败；重试仍复用原请求', cause: failure);
      } finally {
        app.refresh();
      }
      if (mounted) {
        setState(() {
          pending = null;
          dirty = false;
          selected = null;
        });
        message(
          context,
          response['superseded'] == true ? '原操作已完成，当前头像已有后续修改，未覆盖它' : '头像已更新',
        );
      }
    } on Exception catch (failure) {
      if (mounted) setState(() => error = failure.toString());
    } finally {
      if (mounted) {
        setState(() {
          busy = false;
          submitting = false;
        });
      }
    }
  }

  Future<void> discard() async {
    if (!await confirm(
      context,
      '清除本机头像请求？',
      '云端可能已完成原操作。这里只清除本机待重试内容，请先核对当前头像，再决定是否发起新的操作。',
      label: '清除本机请求',
    )) {
      return;
    }
    if (!mounted) return;
    setState(() {
      busy = true;
      submitting = true;
      error = null;
    });
    try {
      await AppScope.of(context).device.write('pending_avatar', null);
      pending = null;
      selected = null;
      dirty = false;
      if (mounted) {
        setState(() => submitting = false);
        await initialize();
      }
    } on Exception catch (failure) {
      if (mounted) setState(() => error = failure.toString());
    } finally {
      if (mounted) {
        setState(() {
          busy = false;
          submitting = false;
        });
      }
    }
  }

  @override
  Widget build(BuildContext context) => PopScope(
    canPop: !submitting,
    child: Scaffold(
      appBar: AppBar(title: const Text('个人头像')),
      body: SingleChildScrollView(
        padding: const EdgeInsets.fromLTRB(20, 12, 20, 64),
        child: Column(
          crossAxisAlignment: CrossAxisAlignment.stretch,
          children: [
            if (busy) const LinearProgressIndicator(),
            if (error != null) note(error!, color: P.red),
            note(
              '头像独立保存，不影响营养计算。按居中圆形显示，保存为最长边不超过 512 像素的 JPEG，并去除图片元数据；不调用 AI。',
            ),
            note('保存位置：${AppScope.of(context).api.baseUrl}'),
            if (current != null) ...[
              const Text('云端当前头像'),
              Center(child: AvatarPicture(data: current!, size: 120)),
              note(
                '更新 ${current!['updated_at'] ?? '未设置'} · 版本 ${current!['version']}',
              ),
            ],
            if (dirty) ...[
              section('本次预览'),
              if (selected == null)
                note('本次操作将移除头像')
              else
                Center(
                  child: ClipOval(
                    child: Image.memory(
                      selected!,
                      width: 144,
                      height: 144,
                      fit: BoxFit.cover,
                      errorBuilder: (_, _, _) => const Text('所选图片无法解码，请重新选择'),
                    ),
                  ),
                ),
            ],
            if (pending != null) ...[
              note('原请求服务：${pending!.serverUrl}；内容和请求键已锁定，重试不重新选图。'),
              action('使用原内容重试', busy ? null : save),
              action('清除本机待重试请求', busy ? null : discard),
              action(
                '重新读取当前头像',
                busy ? null : () => runTask(context, readCurrent),
              ),
            ] else if (initialized) ...[
              action('从相册选择头像', busy ? null : choose),
              if (current?['has_image'] == true)
                action(
                  '预览移除头像',
                  busy
                      ? null
                      : () => setState(() {
                          selected = null;
                          dirty = true;
                        }),
                ),
              if (dirty)
                action('保存本次头像操作', busy || current == null ? null : save),
              action(
                '重新读取当前头像',
                busy ? null : () => runTask(context, readCurrent),
              ),
            ] else if (!busy) ...[
              action('重新读取本机请求', initialize),
              action('清除无法读取的本机请求', discard),
            ],
          ],
        ),
      ),
    ),
  );
}
