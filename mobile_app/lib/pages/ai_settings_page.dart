import 'package:flutter/material.dart';

import '../ai/ai_client.dart';
import '../theme.dart';
import '../widgets.dart';

/// 没有配置 AI 时先带用户去设置；返回是否已经配置好。
Future<bool> ensureAiConfigured(
  BuildContext context, {
  AiSettingsStore store = const AiSettingsStore(),
}) async {
  if ((await store.load()).configured) return true;
  if (!context.mounted) return false;
  final go = await showDialog<bool>(
    context: context,
    builder: (context) => AlertDialog(
      title: const Text('还没有配置 AI 识图', style: TextStyle(fontSize: 16)),
      content: const Text(
        '拍照识图要用一个能读图的 AI 接口。在「设置 → AI 识图」里填接口地址、'
        '模型和 API Key，识别在这台手机上完成。',
        style: TextStyle(fontSize: 13.5, height: 1.5),
      ),
      actions: [
        TextButton(
          onPressed: () => Navigator.of(context).pop(false),
          child: const Text('稍后'),
        ),
        FilledButton(
          onPressed: () => Navigator.of(context).pop(true),
          child: const Text('去设置'),
        ),
      ],
    ),
  );
  if (go != true || !context.mounted) return false;
  await Navigator.of(context).push(
    MaterialPageRoute<void>(builder: (_) => const AiSettingsPage()),
  );
  return (await store.load()).configured;
}

/// 设置 → AI 识图：接口地址 / 模型 / API Key。
///
/// 拍照识图在手机上直接调 OpenAI 兼容的 `/chat/completions`，所以这三项存在
/// 本机（Key 进系统安全存储），不经过电脑。
class AiSettingsPage extends StatefulWidget {
  const AiSettingsPage({super.key, this.store = const AiSettingsStore()});

  final AiSettingsStore store;

  @override
  State<AiSettingsPage> createState() => _AiSettingsPageState();
}

class _AiSettingsPageState extends State<AiSettingsPage> {
  final _baseUrl = TextEditingController();
  final _model = TextEditingController();
  final _key = TextEditingController();
  bool _obscure = true;
  bool _loading = true;
  bool _saving = false;
  bool _testing = false;
  List<String> _models = const [];
  String? _hint;
  String? _error;

  @override
  void initState() {
    super.initState();
    _load();
  }

  @override
  void dispose() {
    _baseUrl.dispose();
    _model.dispose();
    _key.dispose();
    super.dispose();
  }

  Future<void> _load() async {
    final settings = await widget.store.load();
    if (!mounted) return;
    setState(() {
      _baseUrl.text = settings.baseUrl;
      _model.text = settings.model;
      _key.text = settings.apiKey;
      _loading = false;
    });
  }

  AiSettings get _draft => AiSettings(
        baseUrl: _baseUrl.text.trim(),
        model: _model.text.trim(),
        apiKey: _key.text.trim(),
      );

  Future<bool> _save({bool requireModel = true}) async {
    final draft = _draft;
    if (draft.baseUrl.isEmpty) {
      setState(() => _error = '接口地址不能为空。');
      return false;
    }
    if (!draft.baseUrl.startsWith('http://') &&
        !draft.baseUrl.startsWith('https://')) {
      setState(() => _error = '接口地址要以 http:// 或 https:// 开头。');
      return false;
    }
    if (requireModel && draft.model.isEmpty) {
      setState(() => _error = '模型不能为空。');
      return false;
    }
    setState(() {
      _saving = true;
      _error = null;
      _hint = null;
    });
    await widget.store.save(draft);
    if (!mounted) return false;
    setState(() => _saving = false);
    return true;
  }

  Future<void> _saveOnly() async {
    if (!await _save() || !mounted) return;
    setState(() => _hint = '已保存。拍照识图会用这个接口。');
  }

  Future<void> _test() async {
    // 还不知道模型名时也要能先测地址和 Key，所以这里只要求地址。
    if (!await _save(requireModel: false) || !mounted) return;
    setState(() {
      _testing = true;
      _hint = null;
      _error = null;
      _models = const [];
    });
    try {
      final models = await AiClient(_draft).listModels();
      if (!mounted) return;
      setState(() {
        _testing = false;
        _models = models;
        _hint = models.isEmpty
            ? '接口通了，但它没有返回可用模型列表；模型可以手填。'
            : '接口通了，共 ${models.length} 个模型。';
      });
    } on AiException catch (error) {
      if (!mounted) return;
      setState(() {
        _testing = false;
        _error = error.message;
      });
    }
  }

  Future<void> _pickFromList() async {
    final picked = await _pickModel(_models);
    if (picked == null || !mounted) return;
    setState(() => _model.text = picked);
    if (await _save() && mounted) {
      setState(() => _hint = '已用「$picked」。');
    }
  }

  Future<String?> _pickModel(List<String> models) async {
    final value = _model.text.trim();
    return showDialog<String>(
      context: context,
      builder: (context) => AlertDialog(
        title: const Text('选择模型', style: TextStyle(fontSize: 16)),
        content: SizedBox(
          width: double.maxFinite,
          height: 360,
          child: ListView.builder(
            shrinkWrap: true,
            itemCount: models.length,
            itemBuilder: (context, index) {
              final id = models[index];
              return ListTile(
                dense: true,
                title: Text(id, style: const TextStyle(fontSize: 13.5)),
                trailing: id == value
                    ? Icon(Icons.check_rounded, size: 18, color: AppColors.accent)
                    : null,
                onTap: () => Navigator.of(context).pop(id),
              );
            },
          ),
        ),
        actions: [
          TextButton(
            onPressed: () => Navigator.of(context).pop(),
            child: const Text('关闭'),
          ),
        ],
      ),
    );
  }

  @override
  Widget build(BuildContext context) {
    return Scaffold(
      appBar: AppBar(title: const Text('AI 识图接口')),
      body: _loading
          ? const Center(child: SizedBox(width: 22, height: 22, child: CircularProgressIndicator(strokeWidth: 2)))
          : ListView(
              padding: const EdgeInsets.fromLTRB(14, 6, 14, 24),
              children: [
                SectionCard(
                  title: '接口',
                  child: Column(
                    children: [
                      LabeledField(
                        label: '接口地址',
                        hint: '填到 /v1 这一层，例如 https://api.example.com/v1；'
                            '程序会自己接 /chat/completions。',
                        child: TextField(
                          controller: _baseUrl,
                          keyboardType: TextInputType.url,
                          autocorrect: false,
                          decoration: const InputDecoration(
                            hintText: 'https://api.example.com/v1',
                          ),
                        ),
                      ),
                      const SizedBox(height: 12),
                      LabeledField(
                        label: '模型',
                        hint: '要选支持图片输入的模型（视觉模型）。',
                        child: TextField(
                          controller: _model,
                          autocorrect: false,
                          decoration: const InputDecoration(
                            hintText: '如 gpt-4o-mini、qwen2.5-vl-72b-instruct',
                          ),
                        ),
                      ),
                      const SizedBox(height: 12),
                      LabeledField(
                        label: 'API Key',
                        hint: '只存在这台手机的系统安全存储里，不会上传到电脑。',
                        child: TextField(
                          controller: _key,
                          obscureText: _obscure,
                          autocorrect: false,
                          enableSuggestions: false,
                          decoration: InputDecoration(
                            hintText: 'sk-…',
                            suffixIcon: IconButton(
                              tooltip: _obscure ? '显示' : '隐藏',
                              onPressed: () =>
                                  setState(() => _obscure = !_obscure),
                              icon: Icon(
                                _obscure
                                    ? Icons.visibility_outlined
                                    : Icons.visibility_off_outlined,
                                size: 19,
                              ),
                            ),
                          ),
                        ),
                      ),
                    ],
                  ),
                ),
                if (_hint != null) ...[
                  const SizedBox(height: 10),
                  Text(
                    _hint!,
                    style: TextStyle(
                      fontSize: 12,
                      height: 1.5,
                      color: AppColors.ok,
                    ),
                  ),
                ],
                if (_error != null) ...[
                  const SizedBox(height: 10),
                  Text(
                    _error!,
                    style: TextStyle(
                      fontSize: 12,
                      height: 1.5,
                      color: AppColors.danger,
                    ),
                  ),
                ],
                const SizedBox(height: 14),
                FilledButton(
                  onPressed: _saving ? null : _saveOnly,
                  child: Text(_saving ? '保存中…' : '保存'),
                ),
                const SizedBox(height: 8),
                OutlinedButton(
                  onPressed: _saving || _testing ? null : _test,
                  child: Text(_testing ? '正在连接…' : '测试连接并列出模型'),
                ),
                if (_models.isNotEmpty) ...[
                  const SizedBox(height: 8),
                  OutlinedButton.icon(
                    onPressed: _saving ? null : _pickFromList,
                    icon: const Icon(Icons.list_rounded, size: 18),
                    label: Text('从 ${_models.length} 个模型里选'),
                  ),
                ],
                const SizedBox(height: 12),
                Text(
                  '拍照识图、拍照入待入库、拍照重排都在这台手机上直接调这个接口；'
                  '识别结果只写本地库，连回电脑或坚果云后自动同步。',
                  style: TextStyle(
                    fontSize: 11.5,
                    height: 1.5,
                    color: AppColors.placeholder,
                  ),
                ),
              ],
            ),
    );
  }
}
