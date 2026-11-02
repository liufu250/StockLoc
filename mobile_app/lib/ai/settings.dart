import 'dart:convert';

import 'package:flutter_secure_storage/flutter_secure_storage.dart';

/// 思考档位：与桌面端 `stockloc/ai_client.py` 的 `_thinking_extra` 同一套语义。
///
/// - `off`  → `{"thinking": {"type": "disabled"}}`（显式关掉）
/// - `low`  → `{"reasoning_effort": "low"}`
/// - `high` → 不加参数（让模型按默认的最大思考量跑）
enum AiThinking { off, low, high }

extension AiThinkingX on AiThinking {
  String get label => switch (this) {
        AiThinking.off => '关',
        AiThinking.low => '低',
        AiThinking.high => '高',
      };

  String get description => switch (this) {
        AiThinking.off => '最快、最省，整图一次输出',
        AiThinking.low => '先想一想再答，输出预算更大',
        AiThinking.high => '思考最久，适合格位多、字小的照片',
      };

  /// 发给接口的额外字段；`high` 不加（等同桌面端返回 `None`）。
  Map<String, Object?>? get requestExtra => switch (this) {
        AiThinking.off => const {
            'thinking': {'type': 'disabled'},
          },
        AiThinking.low => const {'reasoning_effort': 'low'},
        AiThinking.high => null,
      };

  static AiThinking parse(String? value) => switch ((value ?? '').trim()) {
        'low' => AiThinking.low,
        'high' => AiThinking.high,
        _ => AiThinking.off,
      };
}

/// 手机端 AI 配置。**API Key 只存在手机上**，不会随任何请求发给电脑端。
class AiSettings {
  const AiSettings({
    this.baseUrl = '',
    this.model = '',
    this.apiKey = '',
    this.thinking = AiThinking.off,
  });

  /// 接口根地址，例如 `https://api.openai.com/v1`（不带 `/chat/completions`）。
  final String baseUrl;
  final String model;
  final String apiKey;
  final AiThinking thinking;

  bool get configured => baseUrl.isNotEmpty && model.isNotEmpty;

  /// 有些本机/内网接口不需要 Key，所以 key 为空只算提示，不算错。
  bool get hasKey => apiKey.isNotEmpty;

  String get host => Uri.tryParse(baseUrl)?.host ?? '';

  AiSettings copyWith({
    String? baseUrl,
    String? model,
    String? apiKey,
    AiThinking? thinking,
  }) =>
      AiSettings(
        baseUrl: baseUrl ?? this.baseUrl,
        model: model ?? this.model,
        apiKey: apiKey ?? this.apiKey,
        thinking: thinking ?? this.thinking,
      );

  Map<String, Object?> toJson() => {
        'base_url': baseUrl,
        'model': model,
        'api_key': apiKey,
        'thinking': thinking.name,
      };

  factory AiSettings.fromJson(Map<String, dynamic> json) => AiSettings(
        baseUrl: normalizeBaseUrl((json['base_url'] ?? '').toString()),
        model: (json['model'] ?? '').toString().trim(),
        apiKey: (json['api_key'] ?? '').toString(),
        thinking: AiThinkingX.parse((json['thinking'] ?? '').toString()),
      );

  /// 补 scheme、去掉结尾斜杠；**不像电脑地址那样补默认端口**（模型接口几乎都带端口/域名）。
  static String normalizeBaseUrl(String input) {
    var text = input.trim();
    if (text.isEmpty) return '';
    if (!RegExp(r'^https?://', caseSensitive: false).hasMatch(text)) {
      text = 'https://$text';
    }
    return text.replaceAll(RegExp(r'/+$'), '');
  }

  /// `chat/completions` 的完整地址。
  String get chatCompletionsUrl => '$baseUrl/chat/completions';
}

/// 存取 AI 配置。真机用 [SecureAiSettingsStore]，测试用 [MemoryAiSettingsStore]。
abstract class AiSettingsStore {
  Future<AiSettings> read();
  Future<void> write(AiSettings settings);
  Future<void> clear();
}

/// 整份配置（含 Key）都放在 `flutter_secure_storage`：
/// Android 走 Keystore 加密的 SharedPreferences，iOS/macOS 走 Keychain。
class SecureAiSettingsStore implements AiSettingsStore {
  SecureAiSettingsStore({FlutterSecureStorage? storage})
      : _storage = storage ?? _defaultStorage;

  static const _key = 'stockloc.ai';

  static const _defaultStorage = FlutterSecureStorage(
    aOptions: AndroidOptions(encryptedSharedPreferences: true),
  );

  final FlutterSecureStorage _storage;

  @override
  Future<AiSettings> read() async {
    final raw = await _storage.read(key: _key);
    if (raw == null || raw.isEmpty) return const AiSettings();
    try {
      final decoded = jsonDecode(raw);
      if (decoded is Map) {
        return AiSettings.fromJson(Map<String, dynamic>.from(decoded));
      }
    } on FormatException {
      // 存坏了就当没配置，下一次保存会覆盖
    }
    return const AiSettings();
  }

  @override
  Future<void> write(AiSettings settings) =>
      _storage.write(key: _key, value: jsonEncode(settings.toJson()));

  @override
  Future<void> clear() => _storage.delete(key: _key);
}

/// 测试 / 预览用。
class MemoryAiSettingsStore implements AiSettingsStore {
  MemoryAiSettingsStore([AiSettings? initial])
      : _value = initial ?? const AiSettings();

  AiSettings _value;

  @override
  Future<AiSettings> read() async => _value;

  @override
  Future<void> write(AiSettings settings) async => _value = settings;

  @override
  Future<void> clear() async => _value = const AiSettings();
}
