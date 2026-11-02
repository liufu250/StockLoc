import 'dart:async';
import 'dart:convert';
import 'dart:math' as math;

import 'package:http/http.dart' as http;

import '../api.dart';

/// 一次格位写入。
///
/// [pn] 为空 = 清空这一格（服务端 `set.pn=""` 等价删格）。
/// [qty] 为 null = 不改数量，请求里不会出现 `qty` 键（字段级写入）。
class SlotWrite {
  const SlotWrite({
    required this.boxUid,
    required this.row,
    required this.col,
    required this.pn,
    this.qty,
    required this.intentId,
    this.action = '手机拍照识图写入',
  });

  final String boxUid;
  final int row;
  final int col;
  final String pn;
  final double? qty;

  /// 幂等键：同一个用户动作的重试必须复用它（契约 §6.8）。
  final String intentId;
  final String action;

  bool get clears => pn.trim().isEmpty;

  /// 真正提交的 `set`：只放用户确认过的字段。
  Map<String, Object?> get changes => {
        'pn': pn.trim(),
        if (!clears && qty != null) 'qty': qty,
      };
}

class SlotWriteResult {
  const SlotWriteResult({
    required this.ok,
    required this.status,
    this.code = '',
    this.message = '',
    this.replayed = false,
  });

  final bool ok;

  /// HTTP 状态码；没到电脑时为 null。
  final int? status;

  /// 服务端 `error.code`（`conflict_stale` / `precondition_required` …）。
  final String code;
  final String message;
  final bool replayed;
}

/// 写格位的唯一入口。这一版走电脑的 HTTP 接口；本地库分支合并后只换实现，
/// 页面不用改。
abstract class SlotWriter {
  Future<SlotWriteResult> write(SlotWrite write);
}

/// `PATCH /api/slots/{box_uid}/{row}/{col}`（契约 §6.3）。
///
/// `ApiClient` 目前只有 GET/POST，这里用同一个 baseUrl / token 直接发 PATCH。
/// 读 `base.hlc` 走 `ApiClient.getJson`（既有方法），不碰 `api.dart` 内部。
class HttpSlotWriter implements SlotWriter {
  HttpSlotWriter(
    this.api, {
    http.Client Function()? clientFactory,
    Future<void> Function(Duration)? sleep,
    this.maxAttempts = 3,
    this.timeout = const Duration(seconds: 10),
  })  : _clientFactory = clientFactory ?? http.Client.new,
        _sleep = sleep ?? Future<void>.delayed;

  final ApiClient api;
  final http.Client Function() _clientFactory;
  final Future<void> Function(Duration) _sleep;
  final int maxAttempts;
  final Duration timeout;

  @override
  Future<SlotWriteResult> write(SlotWrite write) async {
    final base = await _readBaseHlc(write);
    if (base.unauthorized) {
      return const SlotWriteResult(
        ok: false,
        status: 401,
        code: 'unauthorized',
        message: '这台设备已与电脑断开，请重新配对。',
      );
    }
    final hlc = base.hlc;

    final changes = write.changes;
    final body = <String, Object?>{
      'set': changes,
      'intent_id': write.intentId,
      'action': write.action,
      if (hlc != null)
        'base': {
          'hlc': {
            for (final field in changes.keys) field: hlc[field],
            // 清空格位时把整行墓碑也当前置条件带上（契约 §6.4）。
            if (write.clears && hlc.containsKey('*')) '*': hlc['*'],
          },
        },
    };

    final uri = Uri.parse(
      api.url('/api/slots/${Uri.encodeComponent(write.boxUid)}/'
          '${write.row}/${write.col}'),
    );
    final client = _clientFactory();
    try {
      for (var attempt = 1; attempt <= maxAttempts; attempt++) {
        http.Response response;
        try {
          response = await client
              .patch(
                uri,
                headers: {
                  'Accept': 'application/json',
                  'Content-Type': 'application/json',
                  'X-StockLoc-Write': '1',
                  'X-StockLoc-Client': api.clientVersion,
                  if (api.token != null) 'Authorization': 'Bearer ${api.token}',
                },
                body: jsonEncode(body),
              )
              .timeout(timeout);
        } on TimeoutException {
          return const SlotWriteResult(
            ok: false,
            status: null,
            code: 'timeout',
            message: '电脑没有在规定时间内回应。写入可能已经生效，稍后到电脑上核对这一格。',
          );
        } catch (error) {
          return SlotWriteResult(
            ok: false,
            status: null,
            code: 'network',
            message: '连不上电脑：$error',
          );
        }

        final status = response.statusCode;
        if (status >= 200 && status < 300) {
          return _success(response, write);
        }
        if ((status == 429 || status == 503) && attempt < maxAttempts) {
          await _sleep(_retryDelay(response, attempt));
          continue;
        }
        return _failure(status, response);
      }
      return const SlotWriteResult(
        ok: false,
        status: 503,
        code: 'busy',
        message: '电脑正忙，写入没有确认。请稍后重试。',
      );
    } finally {
      client.close();
    }
  }

  /// 读 `GET /api/slots/...` 的 `base.hlc`，作为字段级前置条件。
  Future<({Map<String, dynamic>? hlc, bool unauthorized})> _readBaseHlc(
    SlotWrite write,
  ) async {
    try {
      final detail = await api.getJson(
        '/api/slots/${Uri.encodeComponent(write.boxUid)}/'
        '${write.row}/${write.col}',
      );
      final base = detail['base'];
      if (base is Map && base['hlc'] is Map) {
        return (
          hlc: Map<String, dynamic>.from(base['hlc'] as Map),
          unauthorized: false,
        );
      }
      return (hlc: null, unauthorized: false);
    } on ApiException catch (error) {
      if (error.status == 401) return (hlc: null, unauthorized: true);
      // 其他失败就不带前置条件提交：服务端会返回 412，界面会提示重新读取。
      return (hlc: null, unauthorized: false);
    }
  }

  SlotWriteResult _success(http.Response response, SlotWrite write) {
    Map<String, dynamic>? body;
    try {
      final decoded = jsonDecode(utf8.decode(response.bodyBytes));
      if (decoded is Map) body = Map<String, dynamic>.from(decoded);
    } on FormatException {
      body = null;
    }
    final replayed = body?['replayed'] == true;
    final cell = body?['cell'];
    final pn = cell is Map ? (cell['pn'] ?? '').toString() : '';
    return SlotWriteResult(
      ok: true,
      status: response.statusCode,
      code: 'ok',
      message: write.clears
          ? '已清空'
          : (pn.isEmpty ? '已写入' : '已写入 $pn'),
      replayed: replayed,
    );
  }

  SlotWriteResult _failure(int status, http.Response response) {
    var code = 'http_$status';
    var message = '';
    try {
      final decoded = jsonDecode(utf8.decode(response.bodyBytes));
      if (decoded is Map && decoded['error'] is Map) {
        final error = decoded['error'] as Map;
        code = (error['code'] ?? code).toString();
        message = (error['message'] ?? '').toString();
      }
    } on FormatException {
      // 不是 JSON：给状态码兜底
    }
    final text = switch (status) {
      401 => '这台设备已与电脑断开，请重新配对。',
      403 => '电脑不让这台手机写入（可能是只读模式）。',
      409 => '这个格位在电脑上被改过（409）。请重新读取这一格再写。',
      412 => '缺少前置版本（412）。请重新读取这一格再写。',
      422 => message.isEmpty ? '请求参数不合法（422）。' : message,
      429 || 503 => '电脑正忙，请稍后再试。',
      _ => message.isEmpty ? '电脑返回了 HTTP $status。' : message,
    };
    return SlotWriteResult(
      ok: false,
      status: status,
      code: code,
      message: text,
    );
  }

  Duration _retryDelay(http.Response response, int attempt) {
    final header =
        response.headers['retry-after'] ?? response.headers['Retry-After'];
    final seconds = int.tryParse((header ?? '').trim());
    if (seconds != null && seconds > 0) {
      return Duration(seconds: math.min(30, math.max(1, seconds)));
    }
    return Duration(seconds: math.min(5, attempt));
  }
}

/// 32 位 hex 的 uuid4 风格幂等键（契约要求 8~64 位 `[A-Za-z0-9._:-]`）。
String newIntentId({math.Random? random}) {
  final source = random ?? math.Random.secure();
  final bytes = List<int>.generate(16, (_) => source.nextInt(256));
  return bytes.map((b) => b.toRadixString(16).padLeft(2, '0')).join();
}
