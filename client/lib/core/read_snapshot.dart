import 'dart:convert';
import 'api.dart';
import 'data.dart';
import 'native_device.dart';

class ReadSnapshot<T> {
  final T data;
  final String savedAt;
  final bool offline;
  const ReadSnapshot(this.data, this.savedAt, {this.offline = false});
}

/// Keep one encrypted successful response per page and server. A different date
/// or filter must never be presented under the current selection.
Future<ReadSnapshot<T>> readSnapshot<T>({
  required ApiClient api,
  required NativeDevice device,
  required String page,
  required String identity,
  required Future<T> Function() load,
  required T Function(dynamic) decode,
  required bool Function() canStore,
}) async {
  final server = api.baseUrl;
  final key = 'read_snapshot:$page:$server';
  T data;
  try {
    data = await load();
  } on ApiException catch (error) {
    if (![
      'CONNECTION_ERROR',
      'CONNECTION_INTERRUPTED',
      'TIMEOUT',
    ].contains(error.code)) {
      rethrow;
    }
    final encoded = await device.read(key);
    if (encoded == null) rethrow;
    final snapshot = object(jsonDecode(encoded));
    if (snapshot['identity'] != identity) rethrow;
    return ReadSnapshot(
      decode(snapshot['data']),
      snapshot.s('saved_at'),
      offline: true,
    );
  }
  final savedAt = DateTime.now().toUtc().toIso8601String();
  if (api.baseUrl == server && canStore()) {
    await device.write(
      key,
      jsonEncode({'identity': identity, 'saved_at': savedAt, 'data': data}),
    );
  }
  return ReadSnapshot(data, savedAt);
}
