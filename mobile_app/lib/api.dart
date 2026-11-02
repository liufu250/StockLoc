import 'dart:async';
import 'dart:convert';

import 'package:http/http.dart' as http;

import 'models.dart';

/// 服务端错误体（契约 §1.7、§1.9）在客户端的表示。
///
/// `status == null` 表示请求没到服务端（超时 / 连不上）。
class ApiException implements Exception {
  ApiException({
    required this.status,
    required this.code,
    required this.message,
    this.detail,
  });

  final int? status;
  final String code;
  final String message;
  final Map<String, dynamic>? detail;

  bool get isNetwork => status == null;

  @override
  String toString() => '$code: $message';

  factory ApiException.fromResponse(int status, Map<String, dynamic>? body) {
    final error = body?['error'];
    if (error is Map) {
      final detail = error['detail'];
      return ApiException(
        status: status,
        code: (error['code'] ?? 'http_$status').toString(),
        message: (error['message'] ?? '').toString(),
        detail: detail is Map ? Map<String, dynamic>.from(detail) : null,
      );
    }
    return ApiException(
      status: status,
      code: 'http_$status',
      message: '电脑返回了 HTTP $status',
    );
  }

  factory ApiException.network(String message) =>
      ApiException(status: null, code: 'network', message: message);
}

/// 给人看的错误文案。`code` 分支，不看服务端的中文（契约 §1.7）。
String friendlyError(Object error) {
  if (error is! ApiException) return '出错了：$error';
  switch (error.code) {
    case 'timeout':
    case 'network':
      return '连不上电脑。请确认手机和电脑连的是同一个 Wi-Fi，且电脑上的手机访问还开着。';
    case 'pair_invalid':
      return '配对码不对，或这个码已经用过了。请在电脑上重新生成。';
    case 'pair_expired':
      return '配对码超过 180 秒，已失效。请在电脑上重新生成。';
    case 'pair_locked':
      return '错得太多，电脑锁了 5 分钟，请稍后再试。';
    case 'device_limit':
      return '这台电脑已经配对 8 台设备，请先在电脑上吊销一台。';
    case 'forbidden_peer':
    case 'forbidden_host':
      return '电脑的防火墙或网络设置拦住了这台手机。';
    case 'unsupported_media':
      return '请求格式不被接受（客户端 bug）。';
    case 'unauthorized':
      return '这台设备已与电脑断开，可能已在电脑上被吊销。请重新配对。';
    case 'not_found':
      return error.message.isEmpty ? '这条数据在电脑上已经不存在了。' : error.message;
    case 'validation':
      return error.message.isEmpty ? '请求参数不合法。' : error.message;
    default:
      return error.message.isEmpty ? '出错了（${error.code}）' : error.message;
  }
}

/// 明文 HTTP 客户端。
///
/// 三条约定（契约 §7.1）：
/// - 每个请求都带 `Authorization`（配对除外）；
/// - 所有写方法带 `X-StockLoc-Write: 1`（本期只读，只有解除配对用到）；
/// - **401 不重试**，直接交给上层清 token 回配对页。
class ApiClient {
  ApiClient({
    required String baseUrl,
    this.token,
    this.clientVersion = 'stockloc-flutter',
    http.Client? client,
    this.onUnauthorized,
  })  : baseUrl = normalizeBaseUrl(baseUrl),
        _client = client ?? http.Client();

  final String baseUrl;
  final String? token;
  final String clientVersion;
  final http.Client _client;
  final void Function()? onUnauthorized;

  /// 把用户输入变成契约要求的 `base_url`：带 scheme、不带结尾斜杠。
  /// 没写端口时补默认端口 8760（PC 面板显示的端口可以被用户改掉）。
  static String normalizeBaseUrl(String input) {
    var text = input.trim();
    if (text.isEmpty) return text;
    if (!text.toLowerCase().startsWith('http://') &&
        !text.toLowerCase().startsWith('https://')) {
      text = 'http://$text';
    }
    final uri = Uri.tryParse(text);
    if (uri == null || uri.host.isEmpty) {
      return text.replaceAll(RegExp(r'/+$'), '');
    }
    final scheme = uri.scheme.toLowerCase();
    final needsPort = !uri.hasPort;
    final normalized = uri.replace(
      scheme: scheme,
      port: needsPort ? 8760 : uri.port,
    );
    return normalized.toString().replaceAll(RegExp(r'/+$'), '');
  }

  Uri _uri(String path, [Map<String, String?>? query]) {
    var raw = path;
    if (!raw.startsWith('http://') && !raw.startsWith('https://')) {
      raw = raw.startsWith('/') ? '$baseUrl$raw' : '$baseUrl/$raw';
    }
    final uri = Uri.parse(raw);
    final merged = <String, String>{...uri.queryParameters};
    query?.forEach((key, value) {
      if (value != null && value.isNotEmpty) merged[key] = value;
    });
    return uri.replace(queryParameters: merged.isEmpty ? null : merged);
  }

  /// 图片等非 JSON 资源用的完整 URL（会保留服务端给的查询串）。
  String url(String path, [Map<String, String?>? query]) =>
      _uri(path, query).toString();

  void close() => _client.close();

  Map<String, String> _headers({bool write = false}) => {
        'Accept': 'application/json',
        'Accept-Encoding': 'gzip',
        'X-StockLoc-Client': clientVersion,
        if (token != null) 'Authorization': 'Bearer $token',
        if (write) 'X-StockLoc-Write': '1',
      };

  Map<String, dynamic> _decode(http.Response response) {
    Map<String, dynamic>? body;
    if (response.bodyBytes.isNotEmpty) {
      try {
        final decoded = jsonDecode(utf8.decode(response.bodyBytes));
        if (decoded is Map) body = Map<String, dynamic>.from(decoded);
      } catch (_) {
        body = null;
      }
    }
    final status = response.statusCode;
    if (status >= 200 && status < 300) {
      return body ?? <String, dynamic>{};
    }
    if (status == 401 && token != null) onUnauthorized?.call();
    throw ApiException.fromResponse(status, body);
  }

  Future<Map<String, dynamic>> getJson(
    String path, {
    Map<String, String?>? query,
    Duration timeout = const Duration(seconds: 10),
  }) async {
    final http.Response response;
    try {
      response = await _client
          .get(_uri(path, query), headers: _headers())
          .timeout(timeout);
    } on TimeoutException {
      throw ApiException.network('连接电脑超时');
    } catch (_) {
      throw ApiException.network('连不上电脑');
    }
    return _decode(response);
  }

  /// 取一段非 JSON 内容（焊接 HTML 这类大文件）。
  ///
  /// 401 照旧通知上层回配对页；其它错误按服务端返回的 JSON 解析成 [ApiException]。
  Future<List<int>> getBytes(
    String path, {
    Duration timeout = const Duration(seconds: 90),
  }) async {
    final http.Response response;
    try {
      response = await _client
          .get(_uri(path), headers: _headers())
          .timeout(timeout);
    } on TimeoutException {
      throw ApiException.network('连接电脑超时');
    } catch (_) {
      throw ApiException.network('连不上电脑');
    }
    if (response.statusCode >= 200 && response.statusCode < 300) {
      return response.bodyBytes;
    }
    if (response.statusCode == 401 && token != null) onUnauthorized?.call();
    Map<String, dynamic>? body;
    try {
      final decoded = jsonDecode(utf8.decode(response.bodyBytes));
      if (decoded is Map) body = Map<String, dynamic>.from(decoded);
    } catch (_) {
      body = null;
    }
    throw ApiException.fromResponse(response.statusCode, body);
  }

  Future<Map<String, dynamic>> postJson(
    String path,
    Map<String, Object?> body, {
    bool write = true,
    Duration timeout = const Duration(seconds: 15),
  }) async {
    final http.Response response;
    try {
      response = await _client
          .post(
            _uri(path),
            headers: {
              ..._headers(write: write),
              'Content-Type': 'application/json',
            },
            body: jsonEncode(body),
          )
          .timeout(timeout);
    } on TimeoutException {
      throw ApiException.network('连接电脑超时');
    } catch (_) {
      throw ApiException.network('连不上电脑');
    }
    return _decode(response);
  }

  Future<Map<String, dynamic>> patchJson(
    String path,
    Map<String, Object?> body, {
    Duration timeout = const Duration(seconds: 10),
  }) async {
    final http.Response response;
    try {
      response = await _client
          .patch(
            _uri(path),
            headers: {
              ..._headers(write: true),
              'Content-Type': 'application/json',
            },
            body: jsonEncode(body),
          )
          .timeout(timeout);
    } on TimeoutException {
      throw ApiException.network('连接电脑超时');
    } catch (_) {
      throw ApiException.network('连不上电脑');
    }
    return _decode(response);
  }

  Future<Map<String, dynamic>> deleteJson(
    String path,
    Map<String, Object?> body, {
    Duration timeout = const Duration(seconds: 10),
  }) async {
    final http.Response response;
    try {
      response = await _client
          .delete(
            _uri(path),
            headers: {
              ..._headers(write: true),
              'Content-Type': 'application/json',
            },
            body: jsonEncode(body),
          )
          .timeout(timeout);
    } on TimeoutException {
      throw ApiException.network('连接电脑超时');
    } catch (_) {
      throw ApiException.network('连不上电脑');
    }
    return _decode(response);
  }

  // ---------------- 接口（路径严格照契约附录 B） ----------------

  Future<HealthInfo> health() async => HealthInfo.fromJson(
        await getJson('/api/health', timeout: const Duration(seconds: 3)),
      );

  /// `POST /api/pair`（公开）。成功即一次性失效，token 只出现这一次。
  Future<PairResult> pair({
    required String code,
    required String deviceName,
    required String platform,
  }) async =>
      PairResult.fromJson(await postJson(
        '/api/pair',
        {'code': code, 'device_name': deviceName, 'platform': platform},
        write: false,
      ));

  /// `GET /api/app/latest`（T）→ 电脑上发布的最新 Android 包。
  Future<AppRelease> latestAppRelease() async =>
      AppRelease.fromJson(await getJson('/api/app/latest'));

  /// `GET /api/app/download/{version_code}`（T）→ APK 字节流。
  ///
  /// `from > 0` 时带 `Range: bytes=from-`，用来接着上次没下完的 `.part` 下。
  /// 服务端不支持 Range 会照常返回 200 整包（由调用方判断整包还是续传）；
  /// 401 照旧通知上层回配对页。
  Future<http.StreamedResponse> openDownload(
    String path, {
    int from = 0,
  }) async {
    final request = http.Request('GET', _uri(path))
      ..headers.addAll(_headers());
    if (from > 0) request.headers['Range'] = 'bytes=$from-';
    final http.StreamedResponse response;
    try {
      response =
          await _client.send(request).timeout(const Duration(seconds: 20));
    } on TimeoutException {
      throw ApiException.network('连接电脑超时');
    } catch (_) {
      throw ApiException.network('连不上电脑');
    }
    if (response.statusCode >= 400) {
      // 错误体很小，整读没问题；只有下载成功那条路径才流式写文件
      Map<String, dynamic>? body;
      try {
        final decoded = jsonDecode(await response.stream.bytesToString());
        if (decoded is Map) body = Map<String, dynamic>.from(decoded);
      } catch (_) {
        body = null;
      }
      if (response.statusCode == 401 && token != null) onUnauthorized?.call();
      throw ApiException.fromResponse(response.statusCode, body);
    }
    return response;
  }

  /// `POST /api/unpair`（T+W）→ 204
  Future<void> unpair() async {
    await postJson('/api/unpair', const {}, timeout: const Duration(seconds: 5));
  }

  Future<SearchResult> search({
    String q = '',
    String? cursor,
    int limit = 50,
  }) async =>
      SearchResult.fromJson(await getJson('/api/inventory/search', query: {
        'q': q,
        'limit': '$limit',
        'cursor': cursor,
      }));

  Future<BoxList> boxes() async =>
      BoxList.fromJson(await getJson('/api/boxes'));

  Future<BoxGrid> grid(String boxUid) async =>
      BoxGrid.fromJson(await getJson('/api/boxes/$boxUid/grid'));

  Future<SlotDetail> slot(String boxUid, int row, int col) async =>
      SlotDetail.fromJson(
        await getJson('/api/slots/$boxUid/$row/$col'),
      );

  /// 原样的格位详情 JSON（同步层要用其中的 `base.hlc`，不走展示模型）。
  Future<Map<String, dynamic>> slotJson(String boxUid, int row, int col) =>
      getJson('/api/slots/$boxUid/$row/$col');

  // ---------------- 同步（契约 §4） ----------------

  /// `GET /api/meta`（T）→ 鉴权探活，同时顺手拿服务端游标与能力开关。
  Future<Map<String, dynamic>> meta() async => getJson('/api/meta');

  /// `GET /api/snapshot`（T）→ 全量状态。服务端可能 gzip，`http` 会自动解。
  Future<Map<String, dynamic>> snapshot() async => getJson(
        '/api/snapshot',
        timeout: const Duration(seconds: 30),
      );

  /// `GET /api/changes?since=<hlc>`（T）→ 增量。游标原样回传，不解析。
  Future<Map<String, dynamic>> changes({
    required String since,
    int limit = 500,
  }) async =>
      getJson('/api/changes', query: {
        'since': since,
        'limit': '$limit',
      });

  // ---------------- 写入（契约 §6） ----------------

  /// `PATCH /api/slots/{box_uid}/{row}/{col}`（T+W）
  Future<Map<String, dynamic>> patchSlot(
    String boxUid,
    int row,
    int col,
    Map<String, Object?> payload,
  ) async =>
      patchJson('/api/slots/$boxUid/$row/$col', payload);

  /// `DELETE /api/slots/{box_uid}/{row}/{col}`（T+W）
  Future<Map<String, dynamic>> deleteSlot(
    String boxUid,
    int row,
    int col,
    Map<String, Object?> payload,
  ) async =>
      deleteJson('/api/slots/$boxUid/$row/$col', payload);

  /// `POST /api/pending`（T+W）
  Future<Map<String, dynamic>> addPending(Map<String, Object?> payload) async =>
      postJson('/api/pending', payload);

  /// `PATCH /api/pending/{pn}`（T+W）
  Future<Map<String, dynamic>> patchPending(
    String pn,
    Map<String, Object?> payload,
  ) async =>
      patchJson('/api/pending/${Uri.encodeComponent(pn)}', payload);

  /// `DELETE /api/pending/{pn}`（T+W）
  Future<Map<String, dynamic>> deletePending(
    String pn,
    Map<String, Object?> payload,
  ) async =>
      deleteJson('/api/pending/${Uri.encodeComponent(pn)}', payload);

  /// `POST /api/stock-in/commit`（T+W）
  Future<Map<String, dynamic>> stockInCommit(
    Map<String, Object?> payload,
  ) async =>
      postJson('/api/stock-in/commit', payload);
}
