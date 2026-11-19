import 'dart:async';
import 'dart:typed_data';

import 'package:flutter/material.dart';

import '../ai/ai_client.dart';
import '../ai/photo_capture.dart';
import '../ai/photo_parse.dart';
import '../models.dart';
import '../session.dart';
import '../theme.dart';
import '../widgets.dart';
import 'ai_settings_page.dart';

/// 拍照入待入库：拍包装袋 / 编带 / 订单小票，AI 逐件读出元件，核对后加入待入库。
///
/// 与「拍照识图入库」的区别：这里不需要先选盒子，也不绑定格位；
/// 读出来的是散件，先攒进待入库，之后再决定放哪个盒子。
class PhotoPendingPage extends StatefulWidget {
  const PhotoPendingPage({super.key});

  @override
  State<PhotoPendingPage> createState() => _PhotoPendingPageState();
}

class _PhotoPendingPageState extends State<PhotoPendingPage> {
  final AiSettingsStore _store = const AiSettingsStore();

  AppState? _app;
  Uint8List? _photo;
  List<_ItemRow>? _rows;
  String? _raw;
  String? _error;
  bool _busy = false;
  int _elapsed = 0;
  Timer? _ticker;

  @override
  void didChangeDependencies() {
    super.didChangeDependencies();
    _app ??= AppScope.read(context);
  }

  @override
  void dispose() {
    _ticker?.cancel();
    super.dispose();
  }

  void _showError(String text) {
    ScaffoldMessenger.of(context).showSnackBar(SnackBar(content: Text(text)));
  }

  void _showRaw(String raw) {
    showDialog<void>(
      context: context,
      builder: (context) => AlertDialog(
        title: const Text('AI 原文', style: TextStyle(fontSize: 16)),
        content: SizedBox(
          width: double.maxFinite,
          height: 360,
          child: SingleChildScrollView(
            child: SelectableText(
              raw,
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

  Future<void> _pick({bool gallery = false}) async {
    if (_busy) return;
    Uint8List? bytes;
    try {
      bytes = await pickPhoto(gallery: gallery);
    } catch (error) {
      if (mounted) _showError('打开相机/相册失败：$error');
      return;
    }
    if (bytes == null || !mounted) return;
    setState(() {
      _photo = bytes;
      _rows = null;
      _raw = null;
      _error = null;
    });
  }

  Future<void> _recognize() async {
    final photo = _photo;
    if (photo == null || _busy) return;
    if (!await ensureAiConfigured(context)) return;
    if (!mounted) return;
    final settings = await _store.load();
    setState(() {
      _busy = true;
      _elapsed = 0;
      _error = null;
      _raw = null;
    });
    _ticker?.cancel();
    _ticker = Timer.periodic(const Duration(seconds: 1), (_) {
      if (mounted) setState(() => _elapsed++);
    });
    try {
      final result = await AiClient(settings).analyzeItems(imageBytes: photo);
      if (!mounted) return;
      setState(() {
        _rows = [for (final item in result.items) _ItemRow.fromItem(item)];
        _raw = result.raw;
      });
    } on AiException catch (error) {
      if (!mounted) return;
      setState(() {
        _raw = error.raw;
        _error = error.message;
      });
    } catch (error) {
      if (!mounted) return;
      setState(() => _error = '识别失败：$error');
    } finally {
      _ticker?.cancel();
      if (mounted) setState(() => _busy = false);
    }
  }

  Future<void> _submit() async {
    final db = _app?.database;
    if (db == null) return;
    final rows = (_rows ?? const <_ItemRow>[]).where((row) => row.include).toList();
    if (rows.isEmpty) {
      _showError('还没有勾选要加入待入库的元件。');
      return;
    }
    final blank = rows.where((row) => row.pn.trim().isEmpty).toList();
    if (blank.isNotEmpty) {
      _showError('有勾选的行没有料号，请填写或取消勾选。');
      return;
    }
    final navigator = Navigator.of(context);
    final messenger = ScaffoldMessenger.of(context);
    setState(() => _busy = true);
    try {
      for (final row in rows) {
        await db.addPending(
          pn: row.pn.trim(),
          qty: row.qty,
          spec: row.spec.trim(),
          voltage: row.voltage.trim(),
          name: row.name.trim(),
          note: row.note.trim(),
        );
      }
      _app?.notifyLocalChange();
      if (!mounted) return;
      navigator.pop();
      messenger.showSnackBar(
        SnackBar(content: Text('已加入待入库 ${rows.length} 项。')),
      );
    } catch (error) {
      if (mounted) _showError('加入待入库失败：$error');
    } finally {
      if (mounted) setState(() => _busy = false);
    }
  }

  Future<void> _edit(_ItemRow row) async {
    final result = await showModalBottomSheet<_ItemRow>(
      context: context,
      isScrollControlled: true,
      backgroundColor: AppColors.card,
      shape: const RoundedRectangleBorder(
        borderRadius: BorderRadius.vertical(top: Radius.circular(kRadius)),
      ),
      builder: (_) => _ItemEditor(row: row),
    );
    if (result == null || !mounted) return;
    setState(() {
      final rows = _rows;
      if (rows != null) {
        final index = rows.indexOf(row);
        if (index >= 0) rows[index] = result;
      }
    });
  }

  @override
  Widget build(BuildContext context) {
    final rows = _rows;
    final selected = rows?.where((row) => row.include).length ?? 0;
    return Scaffold(
      appBar: AppBar(title: const Text('拍照入待入库')),
      body: Column(
        children: [
          if (_busy)
            LinearProgressIndicator(
              minHeight: 2,
              color: AppColors.accent,
              backgroundColor: Colors.transparent,
            ),
          Expanded(
            child: ListView(
              padding: const EdgeInsets.fromLTRB(14, 4, 14, 20),
              children: [
                SectionCard(
                  title: '照片',
                  trailing: _photo == null
                      ? null
                      : TextButton(
                          onPressed: _busy ? null : () => _pick(gallery: true),
                          child: const Text('换一张'),
                        ),
                  child: Column(
                    crossAxisAlignment: CrossAxisAlignment.start,
                    children: [
                      if (_photo == null)
                        Row(
                          children: [
                            Expanded(
                              child: FilledButton.tonalIcon(
                                onPressed: _busy ? null : _pick,
                                icon: const Icon(Icons.photo_camera_outlined,
                                    size: 18),
                                label: const Text('拍照'),
                              ),
                            ),
                            const SizedBox(width: 8),
                            Expanded(
                              child: OutlinedButton.icon(
                                onPressed:
                                    _busy ? null : () => _pick(gallery: true),
                                icon: const Icon(Icons.photo_library_outlined,
                                    size: 18),
                                label: const Text('相册'),
                              ),
                            ),
                          ],
                        )
                      else ...[
                        ClipRRect(
                          borderRadius: BorderRadius.circular(kRadiusSmall),
                          child: Image.memory(
                            _photo!,
                            height: 170,
                            width: double.infinity,
                            fit: BoxFit.cover,
                            gaplessPlayback: true,
                          ),
                        ),
                        const SizedBox(height: 10),
                        Row(
                          children: [
                            Expanded(
                              child: OutlinedButton.icon(
                                onPressed: _busy ? null : _pick,
                                icon: const Icon(Icons.photo_camera_outlined,
                                    size: 18),
                                label: const Text('重拍'),
                              ),
                            ),
                            const SizedBox(width: 8),
                            Expanded(
                              child: FilledButton.icon(
                                onPressed: _busy ? null : _recognize,
                                icon: const Icon(Icons.auto_awesome_rounded,
                                    size: 18),
                                label: Text(
                                    _rows == null ? '开始识别' : '重新识别'),
                              ),
                            ),
                          ],
                        ),
                        if (_busy) ...[
                          const SizedBox(height: 10),
                          Text(
                            'AI 正在读照片里的元件…已用 $_elapsed 秒',
                            style: TextStyle(fontSize: 12, color: AppColors.muted),
                          ),
                        ],
                      ],
                    ],
                  ),
                ),
                if (_error != null) ...[
                  const SizedBox(height: 10),
                  Container(
                    padding: const EdgeInsets.all(12),
                    decoration: BoxDecoration(
                      color: AppColors.warnBg,
                      borderRadius: BorderRadius.circular(kRadius),
                    ),
                    child: Column(
                      crossAxisAlignment: CrossAxisAlignment.start,
                      children: [
                        Text(
                          _error!,
                          style: TextStyle(
                              fontSize: 12.5, height: 1.5, color: AppColors.text),
                        ),
                        if ((_raw ?? '').trim().isNotEmpty)
                          TextButton.icon(
                            onPressed: () => _showRaw(_raw!),
                            icon: const Icon(Icons.article_outlined, size: 17),
                            label: const Text('查看 AI 原文'),
                          ),
                      ],
                    ),
                  ),
                ],
                if (rows != null) ...[
                  const SizedBox(height: 10),
                  Text(
                    '识别到 ${rows.length} 项，勾选 $selected 项',
                    style: TextStyle(
                      fontSize: 13,
                      fontWeight: FontWeight.w600,
                      color: AppColors.text,
                    ),
                  ),
                  const SizedBox(height: 8),
                  for (final row in rows) ...[
                    _ItemTile(
                      row: row,
                      onTap: () => _edit(row),
                      onCheck: (value) => setState(() => row.include = value),
                    ),
                    const SizedBox(height: 8),
                  ],
                ] else if (!_busy) ...[
                  const SizedBox(height: 10),
                  SectionCard(
                    title: '拍照要点',
                    child: Text(
                      '· 一次拍几件也行：包装袋、编带、料盘、订单小票都可以；\n'
                      '· 标签要清楚，尤其是料号和数量；\n'
                      '· 数量看不出来就留空（待入库允许「数量未知」）；\n'
                      '· 这里是散件入库，不绑定库位；先在待入库里攒着，之后在库位图里上格位。',
                      style:
                          TextStyle(fontSize: 12, height: 1.6, color: AppColors.muted),
                    ),
                  ),
                ],
              ],
            ),
          ),
          if (rows != null && !_busy)
            SafeArea(
              top: false,
              child: Container(
                padding: const EdgeInsets.fromLTRB(14, 8, 14, 10),
                decoration: BoxDecoration(
                  color: AppColors.bg,
                  border: Border(
                    top: BorderSide(color: AppColors.line, width: 0.5),
                  ),
                ),
                child: FilledButton(
                  onPressed: selected == 0 ? null : _submit,
                  child: Text(
                      selected == 0 ? '加入待入库' : '加入待入库（$selected）'),
                ),
              ),
            ),
        ],
      ),
    );
  }
}

class _ItemRow {
  _ItemRow({
    required this.item,
    required this.pn,
    required this.name,
    required this.spec,
    required this.voltage,
    required this.note,
    this.qty,
    this.include = true,
  });

  factory _ItemRow.fromItem(AiItem item) => _ItemRow(
        item: item,
        pn: item.pn,
        name: item.name,
        spec: item.spec,
        voltage: item.voltage,
        note: item.note,
        qty: item.qty,
        include: item.pn.trim().isNotEmpty,
      );

  final AiItem item;
  String pn;
  String name;
  String spec;
  String voltage;
  String note;
  double? qty;
  bool include;
}

class _ItemTile extends StatelessWidget {
  const _ItemTile({
    required this.row,
    required this.onTap,
    required this.onCheck,
  });

  final _ItemRow row;
  final VoidCallback onTap;
  final ValueChanged<bool> onCheck;

  @override
  Widget build(BuildContext context) {
    final subtitle = [
      if (row.spec.trim().isNotEmpty) row.spec.trim(),
      if (row.voltage.trim().isNotEmpty) row.voltage.trim(),
      if (row.name.trim().isNotEmpty) row.name.trim(),
    ].join(' · ');
    return Material(
      color: AppColors.card,
      borderRadius: BorderRadius.circular(kRadiusSmall),
      child: InkWell(
        onTap: onTap,
        borderRadius: BorderRadius.circular(kRadiusSmall),
        child: Container(
          padding: const EdgeInsets.fromLTRB(8, 8, 12, 8),
          decoration: BoxDecoration(
            borderRadius: BorderRadius.circular(kRadiusSmall),
            border: Border.all(
              color: row.include ? AppColors.accentLine : AppColors.line,
            ),
          ),
          child: Row(
            children: [
              Checkbox(
                value: row.include,
                onChanged: (value) => onCheck(value ?? false),
              ),
              Expanded(
                child: Column(
                  crossAxisAlignment: CrossAxisAlignment.start,
                  children: [
                    Text(
                      row.pn.trim().isEmpty ? '（没有读出料号）' : row.pn.trim(),
                      maxLines: 1,
                      overflow: TextOverflow.ellipsis,
                      style: TextStyle(
                        fontSize: 14.5,
                        fontWeight: FontWeight.w700,
                        color: row.pn.trim().isEmpty
                            ? AppColors.warn
                            : AppColors.text,
                      ),
                    ),
                    if (subtitle.isNotEmpty) ...[
                      const SizedBox(height: 2),
                      Text(
                        subtitle,
                        maxLines: 1,
                        overflow: TextOverflow.ellipsis,
                        style:
                            TextStyle(fontSize: 11.5, color: AppColors.muted),
                      ),
                    ],
                    if (row.qty != null) ...[
                      const SizedBox(height: 2),
                      Text(
                        '数量 ${formatQty(row.qty)}',
                        style: TextStyle(
                            fontSize: 11, color: AppColors.placeholder),
                      ),
                    ],
                  ],
                ),
              ),
              Icon(Icons.edit_rounded, size: 16, color: AppColors.placeholder),
            ],
          ),
        ),
      ),
    );
  }
}

class _ItemEditor extends StatefulWidget {
  const _ItemEditor({required this.row});

  final _ItemRow row;

  @override
  State<_ItemEditor> createState() => _ItemEditorState();
}

class _ItemEditorState extends State<_ItemEditor> {
  late final TextEditingController _pn;
  late final TextEditingController _name;
  late final TextEditingController _spec;
  late final TextEditingController _voltage;
  late final TextEditingController _note;
  late final TextEditingController _qty;
  String? _error;

  @override
  void initState() {
    super.initState();
    final row = widget.row;
    _pn = TextEditingController(text: row.pn);
    _name = TextEditingController(text: row.name);
    _spec = TextEditingController(text: row.spec);
    _voltage = TextEditingController(text: row.voltage);
    _note = TextEditingController(text: row.note);
    _qty = TextEditingController(
      text: row.qty == null ? '' : formatQty(row.qty),
    );
  }

  @override
  void dispose() {
    for (final controller in [_pn, _name, _spec, _voltage, _note, _qty]) {
      controller.dispose();
    }
    super.dispose();
  }

  void _submit() {
    final qtyText = _qty.text.trim();
    final qty = qtyText.isEmpty ? null : double.tryParse(qtyText);
    if (qtyText.isNotEmpty && qty == null) {
      setState(() => _error = '数量要填数字，或者留空表示未知。');
      return;
    }
    final row = widget.row;
    row
      ..pn = _pn.text.trim()
      ..name = _name.text.trim()
      ..spec = _spec.text.trim()
      ..voltage = _voltage.text.trim()
      ..note = _note.text.trim()
      ..qty = qty;
    Navigator.of(context).pop(row);
  }

  @override
  Widget build(BuildContext context) {
    final bottom = MediaQuery.of(context).viewInsets.bottom;
    return Padding(
      padding: EdgeInsets.fromLTRB(16, 16, 16, 16 + bottom),
      child: SingleChildScrollView(
        child: Column(
          mainAxisSize: MainAxisSize.min,
          crossAxisAlignment: CrossAxisAlignment.start,
          children: [
            Row(
              children: [
                Expanded(
                  child: Text(
                    '核对元件',
                    style: TextStyle(
                      fontSize: 16,
                      fontWeight: FontWeight.w700,
                      color: AppColors.text,
                    ),
                  ),
                ),
                IconButton(
                  onPressed: () => Navigator.of(context).pop(),
                  icon: const Icon(Icons.close_rounded, size: 20),
                ),
              ],
            ),
            if (widget.row.item.raw.trim().isNotEmpty) ...[
              Text(
                '标签原文：${widget.row.item.raw.trim()}',
                style: TextStyle(fontSize: 11.5, color: AppColors.placeholder),
              ),
              const SizedBox(height: 8),
            ],
            LabeledField(
              label: '料号',
              child: TextField(
                controller: _pn,
                autofocus: true,
                decoration:
                    const InputDecoration(hintText: '如 10K、100nF、C25804'),
              ),
            ),
            const SizedBox(height: 10),
            Row(
              children: [
                Expanded(
                  child: LabeledField(
                    label: '封装',
                    child: TextField(
                      controller: _spec,
                      decoration: const InputDecoration(hintText: '0805'),
                    ),
                  ),
                ),
                const SizedBox(width: 10),
                Expanded(
                  child: LabeledField(
                    label: '数量',
                    child: TextField(
                      controller: _qty,
                      keyboardType:
                          const TextInputType.numberWithOptions(decimal: true),
                      decoration: const InputDecoration(hintText: '留空=未知'),
                    ),
                  ),
                ),
              ],
            ),
            const SizedBox(height: 10),
            Row(
              children: [
                Expanded(
                  child: LabeledField(
                    label: '耐压',
                    child: TextField(
                      controller: _voltage,
                      decoration: const InputDecoration(hintText: '50V'),
                    ),
                  ),
                ),
                const SizedBox(width: 10),
                Expanded(
                  flex: 2,
                  child: LabeledField(
                    label: '名称 / 小类',
                    child: TextField(
                      controller: _name,
                      decoration: const InputDecoration(hintText: '如 贴片电阻'),
                    ),
                  ),
                ),
              ],
            ),
            const SizedBox(height: 10),
            LabeledField(
              label: '备注',
              child: TextField(
                controller: _note,
                decoration: const InputDecoration(hintText: '可留空'),
              ),
            ),
            if (_error != null) ...[
              const SizedBox(height: 8),
              Text(
                _error!,
                style: TextStyle(fontSize: 12, color: AppColors.danger),
              ),
            ],
            const SizedBox(height: 14),
            FilledButton(onPressed: _submit, child: const Text('确定')),
          ],
        ),
      ),
    );
  }
}
