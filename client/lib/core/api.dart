import 'dart:async';
import 'dart:convert';
import 'package:flutter/foundation.dart';
import 'package:http/http.dart' as http;
import 'data.dart';

class ApiException implements Exception {
  final String message;
  final String code;
  final int status;
  final Object? cause;
  ApiException(this.message, {this.code = '', this.status = 0, this.cause});
  @override
  String toString() => message;
}

/// Cross-platform HTTP & SSE client (Android / iOS / Web / Desktop, zero dart:io dependency).
class ApiClient {
  String baseUrl;
  String token;
  final http.Client _client;
  final VoidCallback? onUnauthorized;

  ApiClient({
    this.baseUrl = 'https://nutripulse.dorachan.top',
    this.token = '',
    http.Client? client,
    this.onUnauthorized,
  }) : _client = client ?? http.Client();

  Future<Json> get(String path) => request('GET', path);
  Future<Json> post(String path, [Json? data, String? key]) =>
      request('POST', path, data: data ?? {}, key: key);
  Future<Json> put(String path, Json data) => request('PUT', path, data: data);
  Future<Json> patch(String path, Json data) =>
      request('PATCH', path, data: data);
  Future<Json> delete(String path, [Json? data]) =>
      request('DELETE', path, data: data);

  /// Freeze connection credentials for an owned long-running operation.
  ApiClient fork() => ApiClient(baseUrl: baseUrl, token: token);

  Map<String, String> _headers({
    required String accept,
    bool hasBody = false,
    String? key,
  }) {
    final map = <String, String>{'Accept': accept};
    if (!kIsWeb) {
      map['User-Agent'] = 'NutriPulse/2.0';
    }
    if (token.isNotEmpty) {
      map['Authorization'] = 'Bearer $token';
    }
    if (hasBody) {
      map['Content-Type'] = 'application/json; charset=utf-8';
      if (key != null) map['Idempotency-Key'] = key;
    }
    return map;
  }

  Stream<Json> events(String path) async* {
    final streamClient = http.Client();
    try {
      final request = http.Request('GET', Uri.parse('$baseUrl/api/v1$path'))
        ..followRedirects = false
        ..headers.addAll(_headers(accept: 'text/event-stream'));
      final response = await streamClient
          .send(request)
          .timeout(const Duration(seconds: 70));
      if (response.statusCode != 200) {
        final raw = await response.stream.bytesToString();
        final body = object(jsonDecode(raw));
        throw ApiException(
          body.s('message'),
          code: body.s('code'),
          status: response.statusCode,
        );
      }
      final contentType = (response.headers['content-type'] ?? '').toLowerCase();
      if (!contentType.startsWith('text/event-stream')) {
        throw ApiException('服务未返回事件流', code: 'INVALID_RESPONSE');
      }
      var bytes = 0;
      Stream<List<int>> bounded() async* {
        await for (final chunk in response.stream.timeout(
          const Duration(seconds: 70),
        )) {
          bytes += chunk.length;
          if (bytes > 10 * 1024 * 1024) throw ApiException('事件流超过 10 MB');
          yield chunk;
        }
      }

      final data = <String>[];
      await for (final line
          in utf8.decoder.bind(bounded()).transform(const LineSplitter())) {
        if (line.isEmpty) {
          if (data.isNotEmpty) {
            yield object(jsonDecode(data.join('\n')));
            data.clear();
          }
        } else if (line.startsWith('data:')) {
          data.add(line.substring(5).trimLeft());
        }
      }
    } on TimeoutException catch (error) {
      throw ApiException('任务状态连接超时，可查询任务或取消', code: 'TIMEOUT', cause: error);
    } on http.ClientException catch (error) {
      throw ApiException(
        '与服务的事件流连接中断，可查询任务状态',
        code: 'CONNECTION_INTERRUPTED',
        cause: error,
      );
    } catch (error) {
      if (error is ApiException) rethrow;
      throw ApiException(
        '与服务的事件流连接中断，可查询任务状态',
        code: 'CONNECTION_INTERRUPTED',
        cause: error,
      );
    } finally {
      streamClient.close();
    }
  }

  Future<Json> request(
    String method,
    String path, {
    Json? data,
    String? key,
  }) async {
    final bytes = await _send(method, path, data, key, 'application/json');
    final envelope = object(jsonDecode(utf8.decode(bytes)));
    if (!envelope.containsKey('data')) {
      throw ApiException('服务返回的数据格式不正确', code: 'INVALID_RESPONSE');
    }
    final result = envelope['data'];
    return result is List ? {'items': result} : object(result);
  }

  Future<Uint8List> report(String period, String end) async {
    final bytes = await _send(
      'POST',
      '/reports',
      {'period': period, 'end': end},
      null,
      'application/pdf',
    );
    if (bytes.length < 5 ||
        ascii.decode(bytes.sublist(0, 5), allowInvalid: true) != '%PDF-') {
      throw ApiException('服务未返回有效 PDF');
    }
    return bytes;
  }

  Future<Uint8List> _send(
    String method,
    String path,
    Json? data,
    String? key,
    String accept,
  ) async {
    Future<Uint8List> attempt(http.Client activeClient, Duration limit) async {
      final request = http.Request(method, Uri.parse('$baseUrl/api/v1$path'))
        ..followRedirects = false
        ..headers.addAll(
          _headers(accept: accept, hasBody: data != null, key: key),
        );
      if (data != null) {
        request.bodyBytes = utf8.encode(jsonEncode(data));
      }
      final streamed = await activeClient.send(request).timeout(limit);
      final chunks = <int>[];
      await for (final chunk in streamed.stream.timeout(limit)) {
        chunks.addAll(chunk);
        if (chunks.length > 10 * 1024 * 1024) {
          throw ApiException('响应超过 10 MB，已停止读取');
        }
      }
      final result = Uint8List.fromList(chunks);
      if (streamed.statusCode >= 300) {
        Json body = {};
        try {
          body = object(jsonDecode(utf8.decode(result)));
        } catch (_) {}
        final msg = body.s('message').isNotEmpty
            ? body.s('message')
            : '云端服务暂时繁忙（HTTP ${streamed.statusCode}），请稍后重试';
        if (streamed.statusCode == 401 &&
            token.isNotEmpty &&
            !path.startsWith('/auth/login') &&
            !path.startsWith('/auth/register')) {
          onUnauthorized?.call();
        }
        throw ApiException(
          msg,
          code: body.s('code').isNotEmpty ? body.s('code') : 'HTTP_${streamed.statusCode}',
          status: streamed.statusCode,
        );
      }
      return result;
    }

    final limit = Duration(seconds: method == 'GET' ? 25 : 70);
    try {
      return await attempt(_client, limit);
    } on TimeoutException catch (e) {
      if (method == 'GET') {
        final fresh = http.Client();
        try {
          return await attempt(fresh, limit);
        } catch (_) {
          // Fall through to timeout error below.
        } finally {
          fresh.close();
        }
      }
      throw ApiException('服务响应超时；保存请求可使用原内容重试', code: 'TIMEOUT', cause: e);
    } on http.ClientException catch (e) {
      if (method == 'GET') {
        await Future<void>.delayed(const Duration(milliseconds: 250));
        final fresh = http.Client();
        try {
          return await attempt(fresh, limit);
        } catch (_) {
          // Fall through to connection error below.
        } finally {
          fresh.close();
        }
      }
      throw ApiException(
        '网络连接不稳定，请稍后重试',
        code: 'CONNECTION_ERROR',
        cause: e,
      );
    } catch (e) {
      if (e is ApiException) rethrow;
      throw ApiException(
        '网络连接不稳定，请稍后重试',
        code: 'CONNECTION_ERROR',
        cause: e,
      );
    }
  }

  void close({bool force = false}) => _client.close();
}

/// A write is frozen after the first attempt. Retrying keeps both content and key.
class PendingWrite {
  final String key;
  final String path;
  final String encoded;
  String? serverUrl;
  PendingWrite(this.path, Json payload, {String? key, this.serverUrl})
    : key = key ?? operationKey(),
      encoded = jsonEncode(payload);
  Json get payload => object(jsonDecode(encoded));
  Json toJson() => {
    'key': key,
    'path': path,
    'payload': payload,
    'server_url': serverUrl,
  };
  factory PendingWrite.fromJson(Json json) => PendingWrite(
    json.s('path'),
    json.obj('payload'),
    key: json.s('key'),
    serverUrl: json['server_url'] as String?,
  );
  Future<Json> send(ApiClient api) {
    if (serverUrl != null && api.baseUrl != serverUrl) {
      throw ApiException('此待处理请求属于 $serverUrl，请切回该服务后重试');
    }
    return api.post(path, payload, key);
  }
}
