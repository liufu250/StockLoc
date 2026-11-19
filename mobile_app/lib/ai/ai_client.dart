/// 手机直连视觉大模型（OpenAI 兼容的 `/chat/completions`）。
///
/// 为什么在手机上自己调：拍照识图要能离线于电脑使用，地址/模型/Key 也存在手机上，
/// 识别结果只写本地库（走发件箱），不需要电脑参与。提示词和结果清洗在
/// `photo_parse.dart`，这里只负责 HTTP、设置存取和错误文案。
library;

import 'dart:convert';

import 'package:flutter_secure_storage/flutter_secure_storage.dart';
import 'package:http/http.dart' as http;

import 'photo_parse.dart';

/// 设置里填的三项。`apiKey` 只进系统安全存储，不写日志、不进错误文案。
class AiSettings {
  const AiSettings({this.baseUrl = '', this.model = '', this.apiKey = ''});

  final String baseUrl;
  final String model;
  final String apiKey;

  /// 地址和模型都填了才算配置好；Key 有些自建接口不需要。
  bool get configured => baseUrl.trim().isNotEmpty && model.trim().isNotEmpty;

  String get maskedKey {
    final key = apiKey.trim();
    if (key.isEmpty) return '';
    if (key.length <= 8) return '••••';
    return '${key.substring(0, 4)}••••${key.substring(key.length - 4)}';
  }

  AiSettings copyWith({String? baseUrl, String? model, String? apiKey}) =>
      AiSettings(
        baseUrl: baseUrl ?? this.baseUrl,
        model: model ?? this.model,
        apiKey: apiKey ?? this.apiKey,
      );

  Map<String, dynamic> toJson() => {
        'base_url': baseUrl,
        'model': model,
        'api_key': apiKey,
      };

  factory AiSettings.fromJson(Map<String, dynamic> json) => AiSettings(
        baseUrl: (json['base_url'] ?? '').toString(),
        model: (json['model'] ?? '').toString(),
        apiKey: (json['api_key'] ?? '').toString(),
      );
}

/// 设置的存取。默认走系统安全存储（Android Keystore 加密）。
///
/// 桌面测试环境没有这个插件，读失败就当没配置，不能把设置页拖崩。
class AiSettingsStore {
  const AiSettingsStore();

  static const String _key = 'stockloc.ai';
  static const FlutterSecureStorage _storage = FlutterSecureStorage(
    aOptions: AndroidOptions(encryptedSharedPreferences: true),
  );

  Future<AiSettings> load() async {
    try {
      final raw = await _storage.read(key: _key);
      if (raw == null || raw.isEmpty) return const AiSettings();
      return AiSettings.fromJson(Map<String, dynamic>.from(jsonDecode(raw) as Map));
    } catch (_) {
      return const AiSettings();
    }
  }

  Future<void> save(AiSettings settings) async {
    try {
      await _storage.write(key: _key, value: jsonEncode(settings.toJson()));
    } catch (_) {
      // 存不进去就是下次要重填
    }
  }

  Future<void> clear() async {
    try {
      await _storage.delete(key: _key);
    } catch (_) {}
  }
}

/// 识图失败的统一异常：`message` 给人看，`raw` 是模型原文（「查看原文」用）。
class AiException implements Exception {
  AiException(this.message, [this.raw = '']);

  final String message;
  final String raw;

  @override
  String toString() => message;
}

/// 整盒识图结果。
class AiPhotoResult {
  const AiPhotoResult({
    required this.cells,
    required this.raw,
    this.corners,
    this.confidence = 0,
  });

  final List<AiCell> cells;

  /// 模型这次返回的完整内容（含思考），核对不上时给用户看。
  final String raw;
  final List<(double, double)>? corners;
  final double confidence;
}

/// 拍照入待入库结果。
class AiItemResult {
  const AiItemResult({required this.items, required this.raw});

  final List<AiItem> items;
  final String raw;
}

/// 拍照重排结果。
class AiReorderResult {
  const AiReorderResult({required this.moves, required this.raw});

  final List<AiMove> moves;
  final String raw;
}

class AiClient {
  AiClient(this.settings, {this.client});

  final AiSettings settings;
  final http.Client? client;

  static const int _timeoutSeconds = 180;

  String get _endpoint {
    var base = settings.baseUrl.trim();
    while (base.endsWith('/')) {
      base = base.substring(0, base.length - 1);
    }
    if (base.endsWith('/chat/completions')) return base;
    return '$base/chat/completions';
  }

  String get _modelsEndpoint {
    var base = settings.baseUrl.trim();
    while (base.endsWith('/')) {
      base = base.substring(0, base.length - 1);
    }
    if (base.endsWith('/chat/completions')) {
      base = base.substring(0, base.length - '/chat/completions'.length);
    }
    return '$base/models';
  }

  /// 列出接口支持的模型：验证地址和 Key 是否通。
  Future<List<String>> listModels() async {
    if (settings.baseUrl.trim().isEmpty) {
      throw AiException('先在「设置 → AI 识图」里填接口地址。');
    }
    final connection = client ?? http.Client();
    try {
      final response = await connection
          .get(
            Uri.parse(_modelsEndpoint),
            headers: {
              'Accept': 'application/json',
              if (settings.apiKey.trim().isNotEmpty)
                'Authorization': 'Bearer ${settings.apiKey.trim()}',
            },
          )
          .timeout(const Duration(seconds: 30));
      final body = _decodeBody(response);
      if (response.statusCode < 200 || response.statusCode >= 300) {
        throw AiException(_httpMessage(response.statusCode, body));
      }
      final data = body is Map ? body['data'] : null;
      if (data is! List) throw AiException('接口没有返回 models 列表。');
      final models = data
          .whereType<Map>()
          .map((item) => (item['id'] ?? '').toString())
          .where((id) => id.isNotEmpty)
          .toList()
        ..sort();
      return models;
    } on AiException {
      rethrow;
    } on Exception catch (error) {
      throw AiException(_networkMessage(error));
    } finally {
      if (client == null) connection.close();
    }
  }

  Future<AiPhotoResult> analyzeCells({
    required List<int> imageBytes,
    required int rows,
    required int cols,
  }) async {
    final cells = rows * cols;
    final maxTokens = (1200 + cells * 80).clamp(1200, 8000);
    final first = await _chat(
      cellPrompt(rows: rows, cols: cols),
      imageBytes,
      maxTokens: maxTokens,
    );
    var data = decodeJsonLoose(first.text);
    var raw = first.text;
    if (parseCells(data, rows: rows, cols: cols).isEmpty) {
      // 输出被思考吃满或 JSON 被截断：换短提示重试一次，不再原样重发。
      final second = await _chat(
        retryCellPrompt(rows: rows, cols: cols),
        imageBytes,
        maxTokens: 30000,
      );
      raw = '${first.text}\n\n--- 第二次 AI 返回 ---\n\n${second.text}';
      data = decodeJsonLoose(second.text);
    }
    final parsed = parseCells(data, rows: rows, cols: cols);
    if (parsed.isEmpty) {
      throw AiException(
        'AI 没有读到任何格子的元件值（已自动重试一次）。'
        '请确认照片里盒子完整、拍清楚标签，或先在设置里换一个支持图片的模型。',
        raw,
      );
    }
    return AiPhotoResult(
      cells: parsed,
      raw: raw,
      corners: parseCorners(data),
      confidence: parseConfidence(data),
    );
  }

  Future<AiItemResult> analyzeItems({required List<int> imageBytes}) async {
    final result = await _chat(itemPrompt(), imageBytes, maxTokens: 4000);
    final data = decodeJsonLoose(result.text);
    final items = parseItems(data);
    if (items.isEmpty) {
      throw AiException(
        'AI 没有读出元件。请把标签拍清楚，或把几件元件分开拍。',
        result.text,
      );
    }
    return AiItemResult(items: items, raw: result.text);
  }

  Future<AiReorderResult> reorder({
    required List<int> imageBytes,
    required int rows,
    required int cols,
    required List<Map<String, dynamic>> entries,
  }) async {
    final known = entries.map((entry) => '${entry['id']}').toSet();
    final maxTokens = (600 + entries.length * 100).clamp(1500, 30000);
    final prompt = reorderPrompt(
      rows: rows,
      cols: cols,
      entriesJson: jsonEncode(entries),
    );
    final result = await _chat(prompt, imageBytes, maxTokens: maxTokens);
    final data = decodeJsonLoose(result.text);
    final moves = parseMoves(
      data,
      knownIds: known,
      rows: rows,
      cols: cols,
    );
    if (moves.isEmpty) {
      throw AiException(
        'AI 没有对出任何格位。照片可能没对正，或格位数据和照片对不上。',
        result.text,
      );
    }
    return AiReorderResult(moves: moves, raw: result.text);
  }

  // ---------------- HTTP ----------------

  Future<({String text, String reasoning})> _chat(
    String prompt,
    List<int> imageBytes, {
    required int maxTokens,
  }) async {
    if (!settings.configured) {
      throw AiException('先在「设置 → AI 识图」里填接口地址和模型。');
    }
    final dataUrl = 'data:image/jpeg;base64,${base64Encode(imageBytes)}';
    final payload = {
      'model': settings.model.trim(),
      'temperature': 0,
      'max_tokens': maxTokens,
      'messages': [
        {
          'role': 'system',
          'content': '只输出要求的 JSON，不要 Markdown 代码块，不要输出分析、思考或解释过程。',
        },
        {
          'role': 'user',
          'content': [
            {'type': 'text', 'text': prompt},
            {
              'type': 'image_url',
              'image_url': {'url': dataUrl},
            },
          ],
        },
      ],
    };
    final connection = client ?? http.Client();
    try {
      final response = await connection
          .post(
            Uri.parse(_endpoint),
            headers: {
              'Content-Type': 'application/json',
              'Accept': 'application/json',
              if (settings.apiKey.trim().isNotEmpty)
                'Authorization': 'Bearer ${settings.apiKey.trim()}',
            },
            body: jsonEncode(payload),
          )
          .timeout(const Duration(seconds: _timeoutSeconds));
      final body = _decodeBody(response);
      if (response.statusCode < 200 || response.statusCode >= 300) {
        throw AiException(_httpMessage(response.statusCode, body));
      }
      if (body is! Map) throw AiException('接口返回的不是 JSON。');
      final choices = body['choices'];
      if (choices is! List || choices.isEmpty) {
        throw AiException('接口返回缺少 choices。', jsonEncode(body));
      }
      final message = choices.first is Map
          ? (choices.first as Map)['message']
          : null;
      final text = _contentText(message is Map ? message['content'] : null);
      final reasoning = message is Map
          ? _contentText(message['reasoning_content'] ?? message['reasoning'])
          : '';
      if (text.trim().isEmpty) {
        if (reasoning.trim().isNotEmpty) {
          throw AiException(
            'AI 只返回了思考内容，没有正式输出；模型可能把输出预算用完了，'
            '换一个非推理模型，或把输出上限调大。',
            reasoning,
          );
        }
        throw AiException(
          'AI 返回了空内容；这个模型可能不支持图片，或接口没把图片传给模型。',
          jsonEncode(body),
        );
      }
      return (text: text, reasoning: reasoning);
    } on AiException {
      rethrow;
    } on Exception catch (error) {
      throw AiException(_networkMessage(error));
    } finally {
      if (client == null) connection.close();
    }
  }

  static String _contentText(Object? content) {
    if (content == null) return '';
    if (content is String) return content;
    if (content is List) {
      return content
          .map((part) => part is Map ? (part['text'] ?? '') : part)
          .map((part) => part.toString())
          .join();
    }
    return content.toString();
  }

  static Object? _decodeBody(http.Response response) {
    final text = utf8.decode(response.bodyBytes, allowMalformed: true);
    if (text.trim().isEmpty) return null;
    try {
      return jsonDecode(text);
    } catch (_) {
      return text;
    }
  }

  static String _httpMessage(int status, Object? body) {
    var detail = '';
    if (body is Map) {
      final error = body['error'];
      if (error is Map && error['message'] != null) {
        detail = error['message'].toString();
      } else if (body['message'] != null) {
        detail = body['message'].toString();
      }
    } else if (body is String) {
      detail = body;
    }
    detail = detail.trim();
    if (detail.length > 300) detail = '${detail.substring(0, 300)}…';
    final hint = switch (status) {
      401 || 403 => 'Key 不对，或这个接口不允许这个模型。',
      404 => '接口地址不对（要填到 /v1 这一层，程序会自己接 /chat/completions）。',
      429 => '请求太频繁或余额不足，稍后再试。',
      _ => '',
    };
    final tail = detail.isEmpty ? '' : '：$detail';
    return '接口返回 HTTP $status。$hint$tail';
  }

  static String _networkMessage(Object error) {
    final text = error.toString();
    if (text.contains('TimeoutException')) {
      return '请求超时（${_timeoutSeconds}s）。照片大或网络慢时会这样，靠近 Wi-Fi 重试一次。';
    }
    if (text.contains('SocketException') || text.contains('ClientException')) {
      return '连不上接口。检查手机能不能上网、地址有没有写错。';
    }
    if (text.contains('HandshakeException')) {
      return 'HTTPS 证书校验失败；自建接口不要用自签证书。';
    }
    return '请求失败：$text';
  }
}
