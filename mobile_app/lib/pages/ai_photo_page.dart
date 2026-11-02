import 'dart:async';

import 'package:flutter/material.dart';
import 'package:flutter/services.dart';
import 'package:image_picker/image_picker.dart';

import '../ai/client.dart';
import '../ai/errors.dart';
import '../ai/image_tools.dart';
import '../ai/parse.dart';
import '../ai/settings.dart';
import '../ai/slot_writer.dart';
import '../api.dart';
import '../models.dart';
import '../theme.dart';
import '../widgets.dart';
import 'ai_review_page.dart';
import 'ai_settings_page.dart';

/// 一次最多发几张照片（每张都要单独调用一次模型，太多很慢也很贵）。
const int kAiMaxPhotos = 4;

class _PickedPhoto {
  const _PickedPhoto({required this.bytes, required this.width, required this.height, required this.name});

  final Uint8List bytes;
  final int width;
  final int height;
  final String name;
}

/// 手机直连 AI 识图：选盒子 → 拍照/相册 → 逐张识别 → 去核对页。
///
/// 不经过电脑；照片直接发到用户自己填的模型接口。
class AiPhotoPage extends StatefulWidget {
  const AiPhotoPage({
    super.key,
    this.settingsStore,
    this.writer,
  });

  /// 测试用：替换安全存储。
  final AiSettingsStore? settingsStore;

  /// 测试用：替换写入实现；默认走电脑的 PATCH 接口。
  final SlotWriter? writer;

  @override
  State<AiPhotoPage> createState() => _AiPhotoPageState();
}

class _AiPhotoPageState extends State<AiPhotoPage> {
  late final AiSettingsStore _store;
  final ImagePicker _picker = ImagePicker();

  AiSettings _settings = const AiSettings();
  List<BoxSummary> _boxes = const [];
  BoxSummary? _box;
  final List<_PickedPhoto> _photos = [];

  bool _loadingBoxes = true;
  String? _boxError;
  bool _preparing = false;
  bool _analyzing = false;
  String _stage = '';
  String? _hint;
  AiException? _aiError;
  AiClient? _client;

  @override
  void initState() {
    super.initState();
    _store = widget.settingsStore ?? SecureAiSettingsStore();
    _loadSettings();
    _loadBoxes();
  }

  @override
  void dispose() {
    _client?.cancel();
    super.dispose();
  }

  Future<void> _loadSettings() async {
    AiSettings settings;
    try {
      settings = await _store.read();
    } catch (_) {
      settings = const AiSettings();
    }
    if (!mounted) return;
    setState(() => _settings = settings);
  }

  Future<void> _loadBoxes() async {
    final api = AppScope.read(context).api;
    if (api == null) {
      setState(() {
        _loadingBoxes = false;
        _boxError = '还没连上电脑。先回到主界面连上，再回来识图。';
      });
      return;
    }
    setState(() {
      _loadingBoxes = true;
      _boxError = null;
    });
    try {
      final list = await api.boxes();
      if (!mounted) return;
      setState(() {
        _boxes = list.boxes;
        _loadingBoxes = false;
        _box = _box ?? (list.boxes.isEmpty ? null : list.boxes.first);
      });
    } on ApiException catch (error) {
      if (!mounted) return;
      setState(() {
        _loadingBoxes = false;
        _boxError = friendlyError(error);
      });
    }
  }

  Future<void> _openSettings() async {
    await Navigator.of(context).push(
      MaterialPageRoute<void>(
        builder: (_) => AiSettingsPage(store: widget.settingsStore),
      ),
    );
    await _loadSettings();
  }

  Future<void> _pickCamera() async {
    if (_photos.length >= kAiMaxPhotos) {
      _say('最多 $kAiMaxPhotos 张。先开始识别，或多删几张。');
      return;
    }
    try {
      final file = await _picker.pickImage(
        source: ImageSource.camera,
        maxWidth: 3000,
        maxHeight: 3000,
        imageQuality: 92,
      );
      if (file == null) return;
      await _addFiles([file]);
    } on PlatformException catch (error) {
      _say('打不开相机（${error.message}）。请到系统设置里允许本应用使用相机。');
    }
  }

  Future<void> _pickGallery() async {
    final room = kAiMaxPhotos - _photos.length;
    if (room <= 0) {
      _say('最多 $kAiMaxPhotos 张。先开始识别，或多删几张。');
      return;
    }
    try {
      final files = await _picker.pickMultiImage(
        maxWidth: 3000,
        maxHeight: 3000,
        imageQuality: 92,
        limit: room,
      );
      if (files.isEmpty) return;
      await _addFiles(files.length > room ? files.sublist(0, room) : files);
    } on PlatformException catch (error) {
      _say('打不开相册（${error.message}）。');
    }
  }

  Future<void> _addFiles(List<XFile> files) async {
    setState(() {
      _preparing = true;
      _hint = null;
      _aiError = null;
    });
    final prepared = <_PickedPhoto>[];
    String? failed;
    for (final file in files) {
      try {
        final raw = await file.readAsBytes();
        final image = await compressImage(raw);
        prepared.add(_PickedPhoto(
          bytes: image.bytes,
          width: image.width,
          height: image.height,
          name: file.name,
        ));
      } catch (error) {
        failed = '有一张照片处理失败（$error），已跳过。';
      }
    }
    if (!mounted) return;
    setState(() {
      _preparing = false;
      _photos.addAll(prepared);
      _hint = failed ??
          (prepared.isEmpty
              ? null
              : '已加入 ${prepared.length} 张（长边 ≤ $kAiMaxSide px、'
                  '≤ ${(kAiMaxBytes / 1024 / 1024).toStringAsFixed(1)} MB）。');
    });
  }

  void _say(String message) {
    if (!mounted) return;
    ScaffoldMessenger.of(context)
        .showSnackBar(SnackBar(content: Text(message)));
  }

  Future<void> _start() async {
    final box = _box;
    if (box == null) {
      _say('先选一个盒子。');
      return;
    }
    if (_photos.isEmpty) {
      _say('先拍照或从相册选照片。');
      return;
    }
    if (!_settings.configured) {
      _say('先在「AI 设置」里填接口地址和模型。');
      return;
    }

    final client = AiClient(settings: _settings);
    _client = client;
    setState(() {
      _analyzing = true;
      _aiError = null;
      _hint = null;
      _stage = _photos.length == 1 ? '正在识别…' : '正在识别 1/${_photos.length}…';
    });

    final analyses = <AiAnalysis>[];
    try {
      for (var i = 0; i < _photos.length; i++) {
        final photo = _photos[i];
        if (!mounted) return;
        setState(() {
          _stage = _photos.length == 1
              ? '正在识别…'
              : '正在识别 ${i + 1}/${_photos.length}…';
        });
        analyses.add(await client.analyzePhoto(
          imageBytes: photo.bytes,
          rows: box.rows,
          cols: box.cols,
          onStage: (message) {
            if (!mounted) return;
            setState(() {
              _stage = _photos.length == 1
                  ? message
                  : '${i + 1}/${_photos.length} · $message';
            });
          },
        ));
      }
    } on AiException catch (error) {
      if (!mounted) return;
      if (error.kind == AiErrorKind.cancelled) {
        setState(() {
          _analyzing = false;
          _stage = '';
          _hint = '已取消。照片还在，可以直接重新识别。';
        });
        return;
      }
      setState(() {
        _analyzing = false;
        _stage = '';
        _aiError = error;
      });
      return;
    } catch (error) {
      if (!mounted) return;
      setState(() {
        _analyzing = false;
        _stage = '';
        _aiError = AiException(AiErrorKind.server, '识别失败：$error');
      });
      return;
    } finally {
      _client = null;
    }

    if (!mounted) return;
    final api = AppScope.read(context).api;
    if (api == null) {
      setState(() {
        _analyzing = false;
        _stage = '';
        _aiError = AiException(
          AiErrorKind.config,
          '识别完了，但电脑还没连上——写入要经过电脑，请先回到主界面连上。',
        );
      });
      return;
    }
    setState(() {
      _analyzing = false;
      _stage = '';
    });
    await Navigator.of(context).push(
      MaterialPageRoute<void>(
        builder: (_) => AiReviewPage(
          box: box,
          analyses: analyses,
          photos: [for (final photo in _photos) photo.bytes],
          writer: widget.writer ?? HttpSlotWriter(api),
        ),
      ),
    );
  }

  void _cancel() {
    _client?.cancel();
    setState(() => _stage = '正在取消…');
  }

  Future<void> _showRaw(AiException error) async {
    await showDialog<void>(
      context: context,
      builder: (context) => AlertDialog(
        title: const Text('AI 返回的原文', style: TextStyle(fontSize: 16)),
        content: SizedBox(
          width: double.maxFinite,
          child: SingleChildScrollView(
            child: SelectableText(
              error.raw.isEmpty ? '（没有原文）' : error.raw,
              style: const TextStyle(fontSize: 12, height: 1.5),
            ),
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

  bool get _canStart =>
      !_analyzing &&
      !_preparing &&
      _settings.configured &&
      _box != null &&
      _photos.isNotEmpty;

  @override
  Widget build(BuildContext context) {
    return Scaffold(
      appBar: AppBar(
        title: const Text('AI 识图'),
        actions: [
          IconButton(
            tooltip: 'AI 设置',
            onPressed: _openSettings,
            icon: const Icon(Icons.tune_rounded, size: 20),
          ),
        ],
      ),
      body: ListView(
        padding: const EdgeInsets.fromLTRB(14, 4, 14, 24),
        children: [
          if (!_settings.configured)
            SectionCard(
              title: '还没有配置模型接口',
              child: Column(
                crossAxisAlignment: CrossAxisAlignment.start,
                children: [
                  const Text(
                    '手机直连 AI：填一次接口地址、模型名和 Key，之后拍照就能在这台手机上'
                    '识别料号，不需要电脑一直开着（只有最后的写入需要连电脑）。',
                    style: TextStyle(
                        fontSize: 12.5, height: 1.5, color: AppColors.text),
                  ),
                  const SizedBox(height: 10),
                  FilledButton(
                    onPressed: _openSettings,
                    child: const Text('配置 AI 接口'),
                  ),
                ],
              ),
            )
          else
            SectionCard(
              title: '模型接口',
              trailing: TagChip(_settings.thinking.label == '关'
                  ? '思考 关'
                  : '思考 ${_settings.thinking.label}'),
              child: Row(
                children: [
                  Expanded(
                    child: Column(
                      crossAxisAlignment: CrossAxisAlignment.start,
                      children: [
                        Text(
                          _settings.model,
                          style: const TextStyle(
                            fontSize: 13,
                            fontWeight: FontWeight.w600,
                            color: AppColors.text,
                          ),
                        ),
                        const SizedBox(height: 2),
                        Text(
                          '${_settings.host} · Key ${_settings.hasKey ? '已保存' : '未填（接口不需要可留空）'}',
                          style: const TextStyle(
                              fontSize: 11.5, color: AppColors.muted),
                        ),
                      ],
                    ),
                  ),
                  TextButton(
                    onPressed: _openSettings,
                    child: const Text('修改'),
                  ),
                ],
              ),
            ),
          const SizedBox(height: 10),
          SectionCard(
            title: '盒子',
            trailing: _box == null
                ? null
                : TagChip('${_box!.rows} × ${_box!.cols}'),
            child: Column(
              crossAxisAlignment: CrossAxisAlignment.start,
              children: [
                if (_loadingBoxes)
                  const Padding(
                    padding: EdgeInsets.symmetric(vertical: 8),
                    child: SizedBox(
                      width: 18,
                      height: 18,
                      child: CircularProgressIndicator(strokeWidth: 2),
                    ),
                  )
                else if (_boxError != null)
                  Text(
                    _boxError!,
                    style: const TextStyle(
                        fontSize: 12, height: 1.5, color: AppColors.danger),
                  )
                else if (_boxes.isEmpty)
                  const Text(
                    '电脑上还没有盒子。',
                    style: TextStyle(fontSize: 12.5, color: AppColors.muted),
                  )
                else
                  InputDecorator(
                    decoration: const InputDecoration(
                      contentPadding:
                          EdgeInsets.symmetric(horizontal: 10, vertical: 2),
                    ),
                    child: DropdownButtonHideUnderline(
                      child: DropdownButton<BoxSummary>(
                        isExpanded: true,
                        value: _box,
                        items: [
                          for (final box in _boxes)
                            DropdownMenuItem(
                              value: box,
                              child: Text(
                                '${box.name} · ${box.rows}×${box.cols}'
                                '${box.filled > 0 ? ' · 已放 ${box.filled} 格' : ''}',
                                maxLines: 1,
                                overflow: TextOverflow.ellipsis,
                                style: const TextStyle(fontSize: 13),
                              ),
                            ),
                        ],
                        onChanged: _analyzing
                            ? null
                            : (value) => setState(() => _box = value),
                      ),
                    ),
                  ),
                const SizedBox(height: 6),
                const Text(
                  '行列数取自电脑上这个盒子的设置；拍照时尽量让盒子摆正、整盒入画。',
                  style: TextStyle(
                      fontSize: 11.5, height: 1.5, color: AppColors.placeholder),
                ),
              ],
            ),
          ),
          const SizedBox(height: 10),
          SectionCard(
            title: '照片',
            trailing: Text(
              '${_photos.length}/$kAiMaxPhotos',
              style: const TextStyle(fontSize: 12, color: AppColors.muted),
            ),
            child: Column(
              crossAxisAlignment: CrossAxisAlignment.start,
              children: [
                Row(
                  children: [
                    Expanded(
                      child: OutlinedButton.icon(
                        onPressed: _analyzing ? null : _pickCamera,
                        icon: const Icon(Icons.photo_camera_outlined, size: 18),
                        label: const Text('拍照'),
                      ),
                    ),
                    const SizedBox(width: 8),
                    Expanded(
                      child: OutlinedButton.icon(
                        onPressed: _analyzing ? null : _pickGallery,
                        icon: const Icon(Icons.photo_library_outlined, size: 18),
                        label: const Text('相册多选'),
                      ),
                    ),
                  ],
                ),
                if (_photos.isNotEmpty) ...[
                  const SizedBox(height: 10),
                  Wrap(
                    spacing: 8,
                    runSpacing: 8,
                    children: [
                      for (var i = 0; i < _photos.length; i++)
                        _PhotoThumb(
                          photo: _photos[i],
                          onRemove: _analyzing
                              ? null
                              : () => setState(() => _photos.removeAt(i)),
                        ),
                    ],
                  ),
                ],
                const SizedBox(height: 8),
                Text(
                  '自动压缩到长边 ≤ $kAiMaxSide px、≤ '
                  '${(kAiMaxBytes / 1024 / 1024).toStringAsFixed(1)} MB 后直接发给模型；'
                  '照片不经过电脑。',
                  style: const TextStyle(
                      fontSize: 11.5, height: 1.5, color: AppColors.placeholder),
                ),
              ],
            ),
          ),
          if (_hint != null) ...[
            const SizedBox(height: 10),
            Text(
              _hint!,
              style: const TextStyle(
                  fontSize: 12, height: 1.5, color: AppColors.muted),
            ),
          ],
          if (_preparing) ...[
            const SizedBox(height: 12),
            const Row(
              children: [
                SizedBox(
                  width: 16,
                  height: 16,
                  child: CircularProgressIndicator(strokeWidth: 2),
                ),
                SizedBox(width: 8),
                Text('正在压缩照片…',
                    style:
                        TextStyle(fontSize: 12.5, color: AppColors.muted)),
              ],
            ),
          ],
          if (_analyzing) ...[
            const SizedBox(height: 12),
            SectionCard(
              child: Column(
                crossAxisAlignment: CrossAxisAlignment.start,
                children: [
                  const LinearProgressIndicator(minHeight: 4),
                  const SizedBox(height: 8),
                  Text(
                    _stage.isEmpty ? '正在识别…' : _stage,
                    style: const TextStyle(fontSize: 12.5),
                  ),
                ],
              ),
            ),
          ],
          if (_aiError != null) ...[
            const SizedBox(height: 10),
            _AiErrorCard(
              error: _aiError!,
              onShowRaw: _aiError!.raw.isEmpty
                  ? null
                  : () => _showRaw(_aiError!),
              onConfigure:
                  _aiError!.kind == AiErrorKind.auth ||
                          _aiError!.kind == AiErrorKind.config
                      ? _openSettings
                      : null,
            ),
          ],
          const SizedBox(height: 14),
          FilledButton(
            onPressed: _canStart ? _start : null,
            child: Text(
              _analyzing
                  ? '正在识别…'
                  : _photos.isEmpty
                      ? '开始识别'
                      : '开始识别（${_photos.length} 张）',
            ),
          ),
          if (_analyzing) ...[
            const SizedBox(height: 8),
            OutlinedButton(onPressed: _cancel, child: const Text('取消')),
          ],
        ],
      ),
    );
  }
}

class _PhotoThumb extends StatelessWidget {
  const _PhotoThumb({required this.photo, this.onRemove});

  final _PickedPhoto photo;
  final VoidCallback? onRemove;

  @override
  Widget build(BuildContext context) {
    return SizedBox(
      width: 84,
      child: Column(
        crossAxisAlignment: CrossAxisAlignment.start,
        children: [
          Stack(
            children: [
              ClipRRect(
                borderRadius: BorderRadius.circular(6),
                child: Image.memory(
                  photo.bytes,
                  width: 84,
                  height: 64,
                  fit: BoxFit.cover,
                  gaplessPlayback: true,
                ),
              ),
              if (onRemove != null)
                Positioned(
                  right: 0,
                  top: 0,
                  child: InkWell(
                    onTap: onRemove,
                    child: Container(
                      padding: const EdgeInsets.all(2),
                      decoration: const BoxDecoration(
                        color: Color(0xB3000000),
                        borderRadius: BorderRadius.only(
                          bottomLeft: Radius.circular(6),
                          topRight: Radius.circular(6),
                        ),
                      ),
                      child: const Icon(Icons.close_rounded,
                          size: 13, color: Colors.white),
                    ),
                  ),
                ),
            ],
          ),
          const SizedBox(height: 2),
          Text(
            '${photo.width}×${photo.height} · ${formatBytes(photo.bytes.length)}',
            maxLines: 1,
            overflow: TextOverflow.ellipsis,
            style: const TextStyle(fontSize: 9.5, color: AppColors.placeholder),
          ),
        ],
      ),
    );
  }
}

class _AiErrorCard extends StatelessWidget {
  const _AiErrorCard({
    required this.error,
    this.onShowRaw,
    this.onConfigure,
  });

  final AiException error;
  final VoidCallback? onShowRaw;
  final VoidCallback? onConfigure;

  @override
  Widget build(BuildContext context) {
    return Container(
      padding: const EdgeInsets.fromLTRB(12, 10, 12, 10),
      decoration: BoxDecoration(
        color: AppColors.warnBg,
        borderRadius: BorderRadius.circular(kRadiusSmall),
      ),
      child: Column(
        crossAxisAlignment: CrossAxisAlignment.start,
        children: [
          Row(
            crossAxisAlignment: CrossAxisAlignment.start,
            children: [
              const Icon(Icons.error_outline_rounded,
                  size: 16, color: AppColors.warn),
              const SizedBox(width: 8),
              Expanded(
                child: Text(
                  error.message,
                  style: const TextStyle(
                      fontSize: 12.5, height: 1.5, color: AppColors.warn),
                ),
              ),
            ],
          ),
          if (onShowRaw != null || onConfigure != null) ...[
            const SizedBox(height: 4),
            Row(
              children: [
                if (onShowRaw != null)
                  TextButton(
                    onPressed: onShowRaw,
                    style: TextButton.styleFrom(
                      foregroundColor: AppColors.warn,
                      minimumSize: const Size(48, 30),
                      padding: const EdgeInsets.symmetric(horizontal: 6),
                    ),
                    child: const Text('查看原文',
                        style: TextStyle(fontSize: 12)),
                  ),
                if (onConfigure != null)
                  TextButton(
                    onPressed: onConfigure,
                    style: TextButton.styleFrom(
                      foregroundColor: AppColors.warn,
                      minimumSize: const Size(48, 30),
                      padding: const EdgeInsets.symmetric(horizontal: 6),
                    ),
                    child: const Text('去设置', style: TextStyle(fontSize: 12)),
                  ),
              ],
            ),
          ],
        ],
      ),
    );
  }
}
