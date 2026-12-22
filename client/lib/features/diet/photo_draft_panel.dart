import 'package:flutter/material.dart';
import '../../core/api.dart';
import '../../core/app_scope.dart';
import '../../core/data.dart';
import '../../ui/design.dart';
import 'scan_page.dart';

class PhotoDraftPanel extends StatelessWidget {
  final String date;
  const PhotoDraftPanel({super.key, required this.date});

  Future<Json?> load(AppController app) async {
    Json? policy;
    try {
      policy = await app.api.get('/privacy/settings');
    } on ApiException catch (error) {
      if (![
        'CONNECTION_ERROR',
        'CONNECTION_INTERRUPTED',
        'TIMEOUT',
      ].contains(error.code)) {
        rethrow;
      }
      // PRD offline drafts follow the last locally synchronized retention policy.
    }
    if (policy != null) {
      await app.device.setPhotoRetention(policy['photo_retention_days'] as int);
    }
    final draft = await app.device.photoDraft();
    return draft == null ? null : {...draft, 'offline_policy': policy == null};
  }

  @override
  Widget build(BuildContext context) {
    final app = AppScope.of(context), day = date;
    return FutureBuilder<Json?>(
      future: load(app),
      builder: (context, state) {
        if (state.hasError) {
          return Panel(
            child: Column(
              children: [
                note('本机照片草稿无法读取：${state.error}', color: P.red),
                action(
                  '删除无法读取的草稿',
                  () => runTask(context, () async {
                    if (!await confirm(
                      context,
                      '删除无法读取的草稿？',
                      '删除后无法恢复，请重新拍照或手工记录。',
                    )) {
                      return;
                    }
                    await app.device.clearPhotoDraft();
                    app.refresh();
                  }),
                  color: P.red,
                ),
              ],
            ),
          );
        }
        return state.hasData
            ? Panel(
                color: P.softGreen,
                child: Row(
                  children: [
                    Expanded(
                      child: Text(
                        state.data!['offline_policy'] == true
                            ? '本机加密草稿 · 离线按上次保留策略处理'
                            : '有一张加密保存在本机的识餐草稿',
                      ),
                    ),
                    TextButton(
                      onPressed: () => runTask(context, () async {
                        final draft = state.data!;
                        await Navigator.push(
                          context,
                          MaterialPageRoute(
                            builder: (_) => ScanPage(
                              bytes: draft['bytes'],
                              operation: draft.s('key'),
                              date: day,
                            ),
                          ),
                        );
                      }),
                      child: const Text('重试'),
                    ),
                    IconButton(
                      onPressed: () => runTask(context, () async {
                        if (await confirm(context, '删除本机照片草稿？', '删除后无法恢复。')) {
                          await app.device.clearPhotoDraft();
                          app.refresh();
                        }
                      }),
                      icon: const Icon(Icons.delete_outline),
                    ),
                  ],
                ),
              )
            : const SizedBox.shrink();
      },
    );
  }
}
