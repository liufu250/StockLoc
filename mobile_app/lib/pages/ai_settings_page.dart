import 'package:flutter/material.dart';

import '../ai/client.dart';
import '../ai/errors.dart';
import '../ai/settings.dart';
import '../theme.dart';
import '../widgets.dart';

/// AI 接口设置：地址、模型、Key、思考档位、测试连接。
///
/// Key 写进 `flutter_secure_storage`（Android Keystore / iOS Keychain），
/// **只在这台手机上**；拍照识图时也只发给用户自己填的模型接口。
class AiSettingsPage extends StatefulWidget {
  const AiSettingsPage({super.key, this.store});

  /// 测试用：替换安全存储。
  final AiSettingsStore? store;

  @override
  State<AiSettingsPage> createState() => _AiSettingsPageState();
}

class _AiSettingsPageState extends State<AiSettingsPage> {
  late final AiSettingsStore _store;
  final _baseUrl = TextEditingController();
  final _model = TextEditingController();
  final _apiKey = TextEditingController();

  AiThinking _thinking = AiThinking.off;
  bool _obscure = true;
  bool _loading = true;
  bool _saving = false;
  bool _testing = false;
  String? _hint;
  String? _error;

  @override
  void initState() {
    super.initState();
    _store = widget.store ?? SecureAiSettingsStore();
    _load();
  }

  @override
  void dispose() {
    _baseUrl.dispose();
    _model.dispose();
    _apiKey.dispose();
    super.dispose();
  }

  Future<void> _load() async {
    AiSettings settings;
    try {
      settings = await _store.read();
    } catch (error) {
      settings = const AiSettings();
      _error = '读不到已保存的配置（$error）。重新填一遍即可。';
    }
    if (!mounted) return;
    setState(() {
      _baseUrl.text = settings.baseUrl;
      _model.text = settings.model;
      _apiKey.text = settings.apiKey;
      _thinking = settings.thinking;
      _loading = false;
    });
  }

  AiSettings get _draft => AiSettings(
        baseUrl: AiSettings.normalizeBaseUrl(_baseUrl.text),
        model: _model.text.trim(),
        apiKey: _apiKey.text.trim(),
        thinking: _thinking,
      );

  Future<void> _save() async {
    setState(() {
      _saving = true;
      _hint = null;
      _error = null;
    });
    final draft = _draft;
    try {
      await _store.write(draft);
      if (!mounted) return;
      setState(() {
        _baseUrl.text = draft.baseUrl;
        _hint = '已保存到这台手机。拍照识图时会直接用它，不需要电脑。';
      });
    } catch (error) {
      if (!mounted) return;
      setState(() => _error = '保存失败：$error');
    } finally {
      if (mounted) setState(() => _saving = false);
    }
  }

  Future<void> _test() async {
    setState(() {
      _testing = true;
      _hint = null;
      _error = null;
    });
    final client = AiClient(settings: _draft);
    try {
      final message = await client.testConnection();
      if (!mounted) return;
      setState(() => _hint = message);
    } on AiException catch (error) {
      if (!mounted) return;
      setState(() => _error = error.message);
    } catch (error) {
      if (!mounted) return;
      setState(() => _error = '测试失败：$error');
    } finally {
      if (mounted) setState(() => _testing = false);
    }
  }

  @override
  Widget build(BuildContext context) {
    return Scaffold(
      appBar: AppBar(title: const Text('AI 识图设置')),
      body: _loading
          ? const Center(
              child: SizedBox(
                width: 22,
                height: 22,
                child: CircularProgressIndicator(strokeWidth: 2),
              ),
            )
          : ListView(
              padding: const EdgeInsets.fromLTRB(14, 6, 14, 24),
              children: [
                SectionCard(
                  title: '模型接口',
                  trailing: const TagChip('OpenAI 兼容'),
                  child: Column(
                    crossAxisAlignment: CrossAxisAlignment.start,
                    children: [
                      LabeledField(
                        label: '接口地址',
                        hint: '填到 /v1 为止，不要带 /chat/completions。'
                            '例如 https://api.openai.com/v1、https://api.deepseek.com/v1，'
                            '或你自建的 http://192.168.1.9:8000/v1。',
                        child: TextField(
                          controller: _baseUrl,
                          keyboardType: TextInputType.url,
                          autocorrect: false,
                          enableSuggestions: false,
                          decoration: const InputDecoration(
                            hintText: 'https://api.openai.com/v1',
                          ),
                        ),
                      ),
                      const SizedBox(height: 12),
                      LabeledField(
                        label: '模型名',
                        hint: '要支持图片输入的模型（视觉模型）。',
                        child: TextField(
                          controller: _model,
                          autocorrect: false,
                          enableSuggestions: false,
                          decoration: const InputDecoration(
                            hintText: 'gpt-4o-mini / qwen-vl-max / …',
                          ),
                        ),
                      ),
                      const SizedBox(height: 12),
                      LabeledField(
                        label: 'API Key',
                        hint: '只保存在这台手机上（Android Keystore / iOS Keychain 加密），'
                            '不会发给电脑端，也不会出现在任何同步数据里。',
                        child: TextField(
                          controller: _apiKey,
                          obscureText: _obscure,
                          autocorrect: false,
                          enableSuggestions: false,
                          decoration: InputDecoration(
                            hintText: 'sk-…',
                            suffixIcon: IconButton(
                              tooltip: _obscure ? '显示' : '隐藏',
                              icon: Icon(
                                _obscure
                                    ? Icons.visibility_off_outlined
                                    : Icons.visibility_outlined,
                                size: 20,
                              ),
                              onPressed: () =>
                                  setState(() => _obscure = !_obscure),
                            ),
                          ),
                        ),
                      ),
                    ],
                  ),
                ),
                const SizedBox(height: 10),
                SectionCard(
                  title: '思考档位',
                  child: Column(
                    crossAxisAlignment: CrossAxisAlignment.start,
                    children: [
                      SegmentedButton<AiThinking>(
                        segments: [
                          for (final level in AiThinking.values)
                            ButtonSegment(
                              value: level,
                              label: Text(level.label),
                            ),
                        ],
                        selected: {_thinking},
                        showSelectedIcon: false,
                        onSelectionChanged: (selection) =>
                            setState(() => _thinking = selection.first),
                      ),
                      const SizedBox(height: 8),
                      Text(
                        '${_thinking.label}：${_thinking.description}。'
                        '照片格位多、字小时用「低」或「高」；普通盒子用「关」最省时间。',
                        style: const TextStyle(
                            fontSize: 12, height: 1.5, color: AppColors.muted),
                      ),
                    ],
                  ),
                ),
                if (_hint != null) ...[
                  const SizedBox(height: 10),
                  _ResultBox(message: _hint!, ok: true),
                ],
                if (_error != null) ...[
                  const SizedBox(height: 10),
                  _ResultBox(message: _error!, ok: false),
                ],
                const SizedBox(height: 14),
                FilledButton(
                  onPressed: _saving ? null : _save,
                  child: Text(_saving ? '保存中…' : '保存'),
                ),
                const SizedBox(height: 8),
                OutlinedButton(
                  onPressed: _testing ? null : _test,
                  child: Text(_testing ? '正在测试…' : '测试连接'),
                ),
                const SizedBox(height: 10),
                const Text(
                  '测试连接只发一条极小的文字请求，用来确认地址、Key 和模型名都对。'
                  '拍照识别时，照片会直接发到你填的这个接口，不经过电脑。',
                  style: TextStyle(
                      fontSize: 11.5, height: 1.5, color: AppColors.placeholder),
                ),
              ],
            ),
    );
  }
}

class _ResultBox extends StatelessWidget {
  const _ResultBox({required this.message, required this.ok});

  final String message;
  final bool ok;

  @override
  Widget build(BuildContext context) {
    final color = ok ? AppColors.ok : AppColors.danger;
    return Container(
      width: double.infinity,
      padding: const EdgeInsets.symmetric(horizontal: 12, vertical: 10),
      decoration: BoxDecoration(
        color: ok ? const Color(0xFFEAF6F0) : const Color(0xFFFDECEC),
        borderRadius: BorderRadius.circular(kRadiusSmall),
      ),
      child: Text(
        message,
        style: TextStyle(fontSize: 12.5, height: 1.5, color: color),
      ),
    );
  }
}
