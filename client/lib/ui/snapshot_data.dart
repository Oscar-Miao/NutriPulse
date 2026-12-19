import 'package:flutter/material.dart';
import '../core/app_scope.dart';
import '../core/read_snapshot.dart';
import 'design.dart';

class SnapshotData<T> extends StatelessWidget {
  final int revision;
  final String page, identity;
  final Future<T> Function() load;
  final T Function(dynamic) decode;
  final Widget Function(T, bool readOnly) builder;
  final Widget Function(Object)? errorBuilder;
  const SnapshotData({
    super.key,
    required this.revision,
    required this.page,
    required this.identity,
    required this.load,
    required this.decode,
    required this.builder,
    this.errorBuilder,
  });

  @override
  Widget build(BuildContext context) {
    final app = AppScope.of(context);
    return RemoteData<ReadSnapshot<T>>(
      key: ValueKey('${app.api.baseUrl}|$identity|${app.snapshotGeneration}'),
      revision: revision,
      errorBuilder: errorBuilder,
      load: () {
        final generation = app.snapshotGeneration;
        return readSnapshot(
          api: app.api,
          device: app.device,
          page: page,
          identity: identity,
          load: load,
          decode: decode,
          canStore: () => !app.deleting && app.snapshotGeneration == generation,
        );
      },
      builder: (snapshot) => Column(
        children: [
          if (snapshot.offline)
            MaterialBanner(
              content: Text('电脑服务未连接 · 只读缓存\n缓存时间 ${snapshot.savedAt}（UTC）'),
              leading: const Icon(Icons.cloud_off_outlined),
              actions: [
                TextButton(onPressed: app.refresh, child: const Text('重新连接')),
              ],
            ),
          Expanded(child: builder(snapshot.data, snapshot.offline)),
        ],
      ),
    );
  }
}
