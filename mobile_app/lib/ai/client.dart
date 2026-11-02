import 'dart:async';
import 'dart:convert';
import 'dart:math' as math;
import 'dart:typed_data';

import 'package:http/http.dart' as http;

import 'errors.dart';
import 'parse.dart';
import 'prompt.dart';
import 'settings.dart';

/// OpenAI 兼容的视觉接口客户端（`POST {base_url}/chat/completions`）。
///
/// 与桌面端 `stockloc/ai_client.py` 对齐的地方：请求体、提示词、预算、
/// 结果 JSON 形状、思考档位参数、第一次失败后的短提示重试。
/// 手机端用非流式请求：整张照片一次发完，拿完整 JSON 再解析。
class AiClient {
  AiClient({
    required this.settings,
    http.Client Function()? clientFactory,
    Future<void> Function(Duration)? sleep,
    this.maxRetries = 2,
  })  : _clientFactory = clientFactory ?? http.Client.new,
        _sleep = sleep ?? Future<void>.delayed;

  final AiSettings settings;
  final http.Client Function() _clientFactory;
  final Future<void> Function(Duration) _sleep;

  /// 429 / 5xx 的最多重试次数（不含第一次）。
  final int maxRetries;

  static const Duration analyzeTimeout = Duration(seconds: 150);
  static const Duration testTimeout = Duration(seconds: 30);

  http.Client? _active;
  bool _cancelled = false;

  /// 用户点了「取消」：关闭在飞的请求，之后不再重试。
  void cancel() {
    _cancelled = true;
    _active?.close();
    _active = null;
  }

  bool get cancelled => _cancelled;

  /// 识别一张整盒照片。
  ///
  /// [imageBytes] 必须是已经压缩过的 JPEG（长边 ≤ 1600、≤ 1.5MB）。
  Future<AiAnalysis> analyzePhoto({
    required Uint8List imageBytes,
    required int rows,
    required int cols,
    void Function(String message)? onStage,
  }) async {
    _requireConfigured();
    _cancelled = false;
    if (rows < 1 || cols < 1) {
      throw AiException(AiErrorKind.config, '盒子的行列数不对（$rows × $cols）');
    }

    final budget = photoBudget(rows, cols, settings.thinking);
    final dataUrl = 'data:image/jpeg;base64,${base64Encode(imageBytes)}';
    final prompt = cellPrompt(rows, cols, hasQuad: true);

    onStage?.call('正在识别…');
    final first = await _chat(
      prompt: prompt,
      imageDataUrl: dataUrl,
      maxTokens: budget.maxTokens,
      extra: settings.thinking.requestExtra,
    );

    String combined = first;
    try {
      return parseAnalysis(first, rows: rows, cols: cols);
    } on AiException catch (error) {
      if (error.kind != AiErrorKind.parse && error.kind != AiErrorKind.empty) {
        rethrow;
      }
      if (_cancelled) throw AiException(AiErrorKind.cancelled, '已取消');
      // 与桌面端一致：第一次没给出可解析的 cells，换短提示、关思考、大预算再试一次。
      onStage?.call('第一次结果不完整，正在重试…');
      final String second;
      try {
        second = await _chat(
          prompt: retryCellPrompt(rows, cols, hasQuad: true),
          imageDataUrl: dataUrl,
          maxTokens: 30000,
          extra: const {
            'thinking': {'type': 'disabled'},
          },
        );
      } on AiException catch (retryError) {
        throw AiException(
          retryError.kind,
          retryError.message,
          raw: '$first\n\n--- 第二次 AI 返回 ---\n\n${retryError.raw}',
          status: retryError.status,
        );
      }
      combined = '$first\n\n--- 第二次 AI 返回 ---\n\n$second';
      try {
        return parseAnalysis(second, rows: rows, cols: cols, raw: combined);
      } on AiException catch (retryError) {
        throw AiException(
          retryError.kind,
          retryError.message,
          raw: combined,
          status: retryError.status,
        );
      }
    }
  }

  /// 设置页「测试连接」：发一条极小的文本请求，只验证地址 / Key / 模型。
  Future<String> testConnection() async {
    _requireConfigured();
    _cancelled = false;
    final reply = await _chat(
      prompt: '这是一次连通性测试，请只回复 OK。',
      maxTokens: 16,
      timeout: testTimeout,
    );
    final text = reply.trim();
    final preview = text.length > 40 ? text.substring(0, 40) : text;
    return '连接正常，模型「${settings.model}」回复：${preview.isEmpty ? '（空）' : preview}';
  }

  void _requireConfigured() {
    if (settings.baseUrl.isEmpty) {
      throw AiException(AiErrorKind.config, '还没填接口地址（例如 https://api.openai.com/v1）');
    }
    if (settings.model.isEmpty) {
      throw AiException(AiErrorKind.config, '还没填模型名');
    }
  }

  /// 一次请求；内部处理 429/5xx 退避重试，以及「接口不认思考参数」的回退。
  Future<String> _chat({
    required String prompt,
    String? imageDataUrl,
    required int maxTokens,
    Map<String, Object?>? extra,
    Duration timeout = analyzeTimeout,
  }) async {
    var useExtra = extra;
    var droppedExtra = false;
    var attempt = 0;

    while (true) {
      if (_cancelled) throw AiException(AiErrorKind.cancelled, '已取消');
      attempt += 1;
      final response = await _post(
        _payload(
          prompt: prompt,
          imageDataUrl: imageDataUrl,
          maxTokens: maxTokens,
          extra: useExtra,
        ),
        timeout,
      );
      final status = response.statusCode;

      if (status >= 200 && status < 300) {
        if (_cancelled) throw AiException(AiErrorKind.cancelled, '已取消');
        return _content(response);
      }

      final detail = _errorDetail(response);
      if (status == 401 || status == 403) {
        throw AiException(
          AiErrorKind.auth,
          'API Key 无效或没有权限（HTTP $status）。请到「AI 设置」里重新填 Key。',
          raw: detail,
          status: status,
        );
      }
      if (status == 400 && useExtra != null && !droppedExtra) {
        // 有的兼容接口不认 thinking / reasoning_effort；退一步当普通请求重发。
        useExtra = null;
        droppedExtra = true;
        continue;
      }
      if ((status == 429 || status >= 500) && attempt <= maxRetries) {
        final delay = _retryDelay(response, attempt);
        await _sleep(delay);
        continue;
      }
      throw AiException(
        status == 429 ? AiErrorKind.rateLimit : AiErrorKind.server,
        status == 429
            ? '接口限流了（HTTP 429），请稍后再试。'
            : '接口返回 HTTP $status：$detail',
        raw: detail,
        status: status,
      );
    }
  }

  Map<String, Object?> _payload({
    required String prompt,
    String? imageDataUrl,
    required int maxTokens,
    Map<String, Object?>? extra,
  }) {
    final Object content;
    if (imageDataUrl == null) {
      content = prompt;
    } else {
      content = <Map<String, Object?>>[
        {'type': 'text', 'text': prompt},
        {
          'type': 'image_url',
          'image_url': {'url': imageDataUrl},
        },
      ];
    }
    return {
      'model': settings.model,
      'temperature': 0,
      'max_tokens': maxTokens,
      'messages': [
        {'role': 'system', 'content': kAiSystemPrompt},
        {'role': 'user', 'content': content},
      ],
      ...?extra,
    };
  }

  Future<http.Response> _post(
    Map<String, Object?> payload,
    Duration timeout,
  ) async {
    final uri = Uri.tryParse(settings.chatCompletionsUrl);
    if (uri == null) {
      throw AiException(AiErrorKind.config, '接口地址不合法：${settings.baseUrl}');
    }
    final client = _clientFactory();
    _active = client;
    try {
      return await client
          .post(
            uri,
            headers: {
              'Accept': 'application/json',
              'Content-Type': 'application/json',
              if (settings.apiKey.isNotEmpty)
                'Authorization': 'Bearer ${settings.apiKey}',
            },
            body: jsonEncode(payload),
          )
          .timeout(timeout);
    } on TimeoutException {
      throw AiException(
        AiErrorKind.network,
        '请求 AI 接口超时（${timeout.inSeconds} 秒）。照片太大或网络太慢时会这样，可以调低画质后重试。',
      );
    } on http.ClientException catch (error) {
      if (_cancelled) throw AiException(AiErrorKind.cancelled, '已取消');
      throw AiException(AiErrorKind.network, '连不上 AI 接口：${error.message}');
    } catch (error) {
      if (_cancelled) throw AiException(AiErrorKind.cancelled, '已取消');
      throw AiException(AiErrorKind.network, '连不上 AI 接口：$error');
    } finally {
      _active = null;
      client.close();
    }
  }

  String _content(http.Response response) {
    final body = utf8.decode(response.bodyBytes, allowMalformed: true);
    Object? decoded;
    try {
      decoded = jsonDecode(body);
    } on FormatException {
      throw AiException(AiErrorKind.parse, '接口返回的不是 JSON', raw: body);
    }
    if (decoded is! Map) {
      throw AiException(AiErrorKind.parse, '接口返回的不是 JSON 对象', raw: body);
    }
    final error = decoded['error'];
    if (error is Map) {
      final message = (error['message'] ?? '').toString().trim();
      throw AiException(
        AiErrorKind.server,
        '接口返回错误：${message.isEmpty ? error.toString() : message}',
        raw: body,
      );
    }

    final choices = decoded['choices'];
    if (choices is! List || choices.isEmpty) {
      throw AiException(AiErrorKind.parse, '接口返回缺少 choices/message', raw: body);
    }
    final first = choices.first;
    final message = first is Map ? first['message'] : null;
    if (message is! Map) {
      throw AiException(AiErrorKind.parse, '接口返回缺少 choices/message', raw: body);
    }

    final content = message['content'];
    var text = '';
    if (content is String) {
      text = content;
    } else if (content is List) {
      text = content
          .map((part) => part is Map ? (part['text'] ?? '').toString() : '$part')
          .join();
    } else if (content != null) {
      text = content.toString();
    }
    if (text.trim().isNotEmpty) return text;

    final reasoning =
        (message['reasoning_content'] ?? message['reasoning'] ?? '').toString();
    final finish =
        first is Map ? (first['finish_reason'] ?? '未知').toString() : '未知';
    if (reasoning.isNotEmpty) {
      throw AiException(
        AiErrorKind.empty,
        'AI 只返回了思考内容，没有正式输出（finish=$finish）。'
        '把思考等级调低，或换一个非推理模型。',
        raw: reasoning,
      );
    }
    throw AiException(
      AiErrorKind.empty,
      'AI 返回了空内容（finish=$finish），模型可能不支持图片。',
      raw: body,
    );
  }

  String _errorDetail(http.Response response) {
    var text = utf8.decode(response.bodyBytes, allowMalformed: true);
    try {
      final decoded = jsonDecode(text);
      if (decoded is Map) {
        final error = decoded['error'];
        if (error is Map) {
          final message = (error['message'] ?? '').toString();
          if (message.isNotEmpty) text = message;
        } else if (error != null) {
          text = error.toString();
        }
      }
    } on FormatException {
      // 不是 JSON 就用原文
    }
    if (settings.apiKey.isNotEmpty) {
      text = text.replaceAll(settings.apiKey, '***');
    }
    final oneLine = text.replaceAll(RegExp(r'\s+'), ' ').trim();
    return oneLine.length > 300 ? oneLine.substring(0, 300) : oneLine;
  }

  Duration _retryDelay(http.Response response, int attempt) {
    final header =
        response.headers['retry-after'] ?? response.headers['Retry-After'];
    final seconds = int.tryParse((header ?? '').trim());
    if (seconds != null && seconds > 0) {
      return Duration(seconds: math.min(30, math.max(1, seconds)));
    }
    final backoff = 1 << (attempt - 1);
    return Duration(seconds: math.min(8, backoff));
  }
}
