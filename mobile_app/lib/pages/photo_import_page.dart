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

/// 拍照识图入库：按盒子的行列把照片里的每一格读出来，核对后写入库位或加入待入库。
///
/// 对应桌面端「库位图 → AI 识图 → 识图确认」。手机上没有 `rectify` 的透视纠正，
/// 拍的时候要正对盒子；模型返回的四角只用于提示网格是否对得上，不裁图。
class PhotoImportPage extends StatefulWidget {
  const PhotoImportPage({super.key, required this.box});

  final BoxSummary box;

  @override
  State<PhotoImportPage> createState() => _PhotoImportPageState();
}

class _PhotoImportPageState extends State<PhotoImportPage> {
  final AiSettingsStore _store = const AiSettingsStore();
  final TextEditingController _search = TextEditingController();

  AppState? _app;
  Uint8List? _photo;
  List<_CellRow>? _rows;
  String? _raw;
  String? _error;
  String _filter = '';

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
    _search.dispose();
    super.dispose();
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
      final result = await AiClient(settings).analyzeCells(
        imageBytes: photo,
        rows: widget.box.rows,
        cols: widget.box.cols,
      );
      if (!mounted) return;
      setState(() {
        _rows = [
          for (final cell in result.cells) _CellRow.fromCell(cell),
        ];
        _raw = result.raw;
        _error = null;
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

  void _showError(String text) {
    ScaffoldMessenger.of(context).showSnackBar(SnackBar(content: Text(text)));
  }

  String _label(int row, int col) => cellLabel(
        row,
        col,
        widget.box.cols,
        widget.box.blocks,
      );

  List<_CellRow> get _selected =>
      (_rows ?? const <_CellRow>[]).where((row) => row.include).toList();

  Future<bool> _confirmOverwrite() async {
    final db = _app?.database;
    if (db == null) return false;
    final grid = await db.boxGrid(widget.box.uid);
    if (grid == null) return false;
    final occupied = <String>{
      for (final cell in grid.cells)
        if (cell.has) '${cell.row},${cell.col}',
    };
    final conflicts = _selected
        .where((row) => occupied.contains('${row.cell.row},${row.cell.col}'))
        .toList();
    if (conflicts.isEmpty || !mounted) return true;
    final ok = await showDialog<bool>(
      context: context,
      builder: (context) => AlertDialog(
        title: Text('有 ${conflicts.length} 格已有数据', style: const TextStyle(fontSize: 16)),
        content: Text(
          '这些格位会被识别结果替换：'
          '${conflicts.take(6).map((row) => _label(row.cell.row, row.cell.col)).join('、')}'
          '${conflicts.length > 6 ? ' …' : ''}\n\n'
          '料号、封装、耐压和备注会换成识别结果；数量保留原值（除非你在核对时填了数量）。',
          style: const TextStyle(fontSize: 13.5, height: 1.5),
        ),
        actions: [
          TextButton(
            onPressed: () => Navigator.of(context).pop(false),
            child: const Text('取消'),
          ),
          TextButton(
            onPressed: () => Navigator.of(context).pop(true),
            style: TextButton.styleFrom(foregroundColor: AppColors.danger),
            child: const Text('覆盖'),
          ),
        ],
      ),
    );
    return ok == true;
  }

  Future<void> _writeSlots() async {
    final db = _app?.database;
    if (db == null) return;
    final selected = _selected;
    if (selected.isEmpty) {
      _showError('还没有勾选要写入的格位。');
      return;
    }
    final blank = selected.where((row) => row.pn.trim().isEmpty).toList();
    if (blank.isNotEmpty) {
      _showError(
        '这些格位没有料号，请填写或取消勾选：'
        '${blank.take(6).map((row) => _label(row.cell.row, row.cell.col)).join('、')}',
      );
      return;
    }
    if (!await _confirmOverwrite() || !mounted) return;
    final navigator = Navigator.of(context);
    final messenger = ScaffoldMessenger.of(context);
    setState(() => _busy = true);
    try {
      for (final row in selected) {
        await db.saveSlot(
          boxUid: widget.box.uid,
          row: row.cell.row,
          col: row.cell.col,
          set: {
            'pn': row.pn.trim(),
            'spec': row.spec.trim(),
            'voltage': row.voltage.trim(),
            'note': row.note.trim(),
            if (row.name.trim().isNotEmpty) 'name': row.name.trim(),
            if (row.qty != null) 'qty': row.qty,
          },
          action: '拍照入库',
        );
      }
      _app?.notifyLocalChange();
      if (!mounted) return;
      navigator.pop();
      messenger.showSnackBar(
        SnackBar(content: Text('已写入 ${selected.length} 个格位（先存本机，回网自动同步）。')),
      );
    } catch (error) {
      if (mounted) _showError('写入失败：$error');
    } finally {
      if (mounted) setState(() => _busy = false);
    }
  }

  Future<void> _addPending() async {
    final db = _app?.database;
    if (db == null) return;
    final selected = _selected;
    if (selected.isEmpty) {
      _showError('还没有勾选要加入待入库的格位。');
      return;
    }
    final blank = selected.where((row) => row.pn.trim().isEmpty).toList();
    if (blank.isNotEmpty) {
      _showError('有勾选的行没有料号，请填写或取消勾选。');
      return;
    }
    final navigator = Navigator.of(context);
    final messenger = ScaffoldMessenger.of(context);
    setState(() => _busy = true);
    try {
      for (final row in selected) {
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
        SnackBar(content: Text('已加入待入库 ${selected.length} 项。')),
      );
    } catch (error) {
      if (mounted) _showError('加入待入库失败：$error');
    } finally {
      if (mounted) setState(() => _busy = false);
    }
  }

  Future<void> _edit(_CellRow row) async {
    final result = await showModalBottomSheet<_CellRow>(
      context: context,
      isScrollControlled: true,
      backgroundColor: AppColors.card,
      shape: const RoundedRectangleBorder(
        borderRadius: BorderRadius.vertical(top: Radius.circular(kRadius)),
      ),
      builder: (_) => _CellEditor(
        row: row,
        label: _label(row.cell.row, row.cell.col),
      ),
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

  void _toggleAll(bool value) {
    final rows = _rows;
    if (rows == null) return;
    setState(() {
      for (final row in rows) {
        row.include = value;
      }
    });
  }

  @override
  Widget build(BuildContext context) {
    final rows = _rows;
    final visible = rows
            ?.where((row) => _filter.isEmpty ||
                _matches(row, _filter))
            .toList() ??
        const <_CellRow>[];
    return Scaffold(
      appBar: AppBar(
        title: Text('拍照识图 · ${widget.box.name}',
            maxLines: 1, overflow: TextOverflow.ellipsis),
      ),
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
                _photoCard(),
                if (_error != null) ...[
                  const SizedBox(height: 10),
                  _errorCard(_error!),
                ],
                if (rows != null) ...[
                  const SizedBox(height: 10),
                  _summaryCard(rows),
                  const SizedBox(height: 10),
                  for (final row in visible) ...[
                    _CellTile(
                      row: row,
                      label: _label(row.cell.row, row.cell.col),
                      onTap: () => _edit(row),
                      onCheck: (value) => setState(() => row.include = value),
                    ),
                    const SizedBox(height: 8),
                  ],
                ] else if (!_busy) ...[
                  const SizedBox(height: 10),
                  _hintCard(),
                ],
              ],
            ),
          ),
          if (rows != null && !_busy) _bottomBar(rows),
        ],
      ),
    );
  }

  bool _matches(_CellRow row, String query) {
    final text = [
      row.pn,
      row.name,
      row.spec,
      row.voltage,
      row.note,
      row.cell.raw,
      _label(row.cell.row, row.cell.col),
    ].join(' ').toLowerCase();
    return text.contains(query.toLowerCase());
  }

  Widget _photoCard() {
    final photo = _photo;
    return SectionCard(
      title: '照片',
      trailing: photo == null
          ? null
          : TextButton(
              onPressed: _busy ? null : () => _pick(gallery: true),
              child: const Text('换一张'),
            ),
      child: Column(
        crossAxisAlignment: CrossAxisAlignment.start,
        children: [
          if (photo == null)
            Row(
              children: [
                Expanded(
                  child: FilledButton.tonalIcon(
                    onPressed: _busy ? null : _pick,
                    icon: const Icon(Icons.photo_camera_outlined, size: 18),
                    label: const Text('拍照'),
                  ),
                ),
                const SizedBox(width: 8),
                Expanded(
                  child: OutlinedButton.icon(
                    onPressed: _busy ? null : () => _pick(gallery: true),
                    icon: const Icon(Icons.photo_library_outlined, size: 18),
                    label: const Text('相册'),
                  ),
                ),
              ],
            )
          else ...[
            GestureDetector(
              onTap: () => _showPhoto(photo),
              child: ClipRRect(
                borderRadius: BorderRadius.circular(kRadiusSmall),
                child: Image.memory(
                  photo,
                  height: 170,
                  width: double.infinity,
                  fit: BoxFit.cover,
                  gaplessPlayback: true,
                ),
              ),
            ),
            const SizedBox(height: 10),
            Row(
              children: [
                Expanded(
                  child: OutlinedButton.icon(
                    onPressed: _busy ? null : _pick,
                    icon: const Icon(Icons.photo_camera_outlined, size: 18),
                    label: const Text('重拍'),
                  ),
                ),
                const SizedBox(width: 8),
                Expanded(
                  child: FilledButton.icon(
                    onPressed: _busy ? null : _recognize,
                    icon: const Icon(Icons.auto_awesome_rounded, size: 18),
                    label: Text(_rows == null ? '开始识别' : '重新识别'),
                  ),
                ),
              ],
            ),
            if (_busy) ...[
              const SizedBox(height: 10),
              Text(
                'AI 正在读 ${widget.box.rows} × ${widget.box.cols} 格…已用 $_elapsed 秒',
                style: TextStyle(fontSize: 12, color: AppColors.muted),
              ),
            ],
          ],
        ],
      ),
    );
  }

  void _showPhoto(Uint8List photo) {
    showDialog<void>(
      context: context,
      builder: (context) => Dialog.fullscreen(
        backgroundColor: Colors.black,
        child: Stack(
          children: [
            Center(
              child: InteractiveViewer(
                minScale: 1,
                maxScale: 5,
                child: Image.memory(photo),
              ),
            ),
            SafeArea(
              child: Align(
                alignment: Alignment.topRight,
                child: IconButton(
                  onPressed: () => Navigator.of(context).pop(),
                  icon: const Icon(Icons.close_rounded, color: Colors.white),
                ),
              ),
            ),
          ],
        ),
      ),
    );
  }

  Widget _errorCard(String message) {
    return Container(
      padding: const EdgeInsets.all(12),
      decoration: BoxDecoration(
        color: AppColors.warnBg,
        borderRadius: BorderRadius.circular(kRadius),
      ),
      child: Column(
        crossAxisAlignment: CrossAxisAlignment.start,
        children: [
          Text(
            message,
            style: TextStyle(fontSize: 12.5, height: 1.5, color: AppColors.text),
          ),
          if ((_raw ?? '').trim().isNotEmpty) ...[
            const SizedBox(height: 8),
            TextButton.icon(
              onPressed: () => _showRaw(_raw!),
              icon: const Icon(Icons.article_outlined, size: 17),
              label: const Text('查看 AI 原文'),
            ),
          ],
          const SizedBox(height: 4),
          Wrap(
            spacing: 8,
            children: [
              if (_photo != null)
                FilledButton.tonal(
                  onPressed: _busy ? null : _recognize,
                  child: const Text('再试一次'),
                ),
              TextButton(
                onPressed: () => Navigator.of(context).push(
                  MaterialPageRoute<void>(builder: (_) => const AiSettingsPage()),
                ),
                child: const Text('检查 AI 设置'),
              ),
            ],
          ),
        ],
      ),
    );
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

  Widget _summaryCard(List<_CellRow> rows) {
    final count = rows.length;
    final selected = rows.where((row) => row.include).length;
    return SectionCard(
      child: Column(
        crossAxisAlignment: CrossAxisAlignment.start,
        children: [
          Text(
            '识别到 $count 格，勾选 $selected 格',
            style: TextStyle(
              fontSize: 13,
              fontWeight: FontWeight.w600,
              color: AppColors.text,
            ),
          ),
          const SizedBox(height: 8),
          TextField(
            controller: _search,
            onChanged: (value) => setState(() => _filter = value.trim()),
            style: const TextStyle(fontSize: 13),
            decoration: InputDecoration(
              hintText: '在识别结果里筛选（料号 / 格位）',
              prefixIcon: Icon(Icons.search_rounded, size: 18, color: AppColors.muted),
            ),
          ),
          const SizedBox(height: 6),
          Row(
            children: [
              TextButton(
                onPressed: () => _toggleAll(true),
                child: const Text('全选'),
              ),
              TextButton(
                onPressed: () => _toggleAll(false),
                child: const Text('全不选'),
              ),
              const Spacer(),
              if ((_raw ?? '').trim().isNotEmpty)
                TextButton(
                  onPressed: () => _showRaw(_raw!),
                  child: const Text('原文'),
                ),
            ],
          ),
        ],
      ),
    );
  }

  Widget _hintCard() {
    return SectionCard(
      title: '拍照要点',
      child: Text(
        '· 相机正对盒子，四边都在画面里，别斜着拍；\n'
        '· 标签清楚、没有反光时识别最准；\n'
        '· 这是 ${widget.box.rows} 行 × ${widget.box.cols} 列，共 ${widget.box.cells} 格；\n'
        '· 识别只是建议，核对后再写入。数量照片上看不出来，留空表示「数量未知」。',
        style: TextStyle(fontSize: 12, height: 1.6, color: AppColors.muted),
      ),
    );
  }

  Widget _bottomBar(List<_CellRow>? rows) {
    final selected = rows?.where((row) => row.include).length ?? 0;
    return SafeArea(
      top: false,
      child: Container(
        padding: const EdgeInsets.fromLTRB(14, 8, 14, 10),
        decoration: BoxDecoration(
          color: AppColors.bg,
          border: Border(
            top: BorderSide(color: AppColors.line, width: 0.5),
          ),
        ),
        child: Row(
          children: [
            Expanded(
              child: OutlinedButton(
                onPressed: rows == null || selected == 0 || _busy
                    ? null
                    : _addPending,
                child: const Text('加入待入库'),
              ),
            ),
            const SizedBox(width: 8),
            Expanded(
              child: FilledButton(
                onPressed: rows == null || selected == 0 || _busy
                    ? null
                    : _writeSlots,
                child: Text(selected == 0 ? '写入格位' : '写入格位（$selected）'),
              ),
            ),
          ],
        ),
      ),
    );
  }
}

/// 一行识别结果（可改）。
class _CellRow {
  _CellRow({
    required this.cell,
    required this.pn,
    required this.name,
    required this.spec,
    required this.voltage,
    required this.note,
    this.include = true,
  });

  factory _CellRow.fromCell(AiCell cell) => _CellRow(
        cell: cell,
        pn: cell.pn,
        name: cell.name,
        spec: cell.spec,
        voltage: cell.voltage,
        note: cell.note,
        include: cell.pn.trim().isNotEmpty && cell.confidence >= 0.5,
      );

  final AiCell cell;
  String pn;
  String name;
  String spec;
  String voltage;
  String note;
  double? qty;
  bool include;
}

class _CellTile extends StatelessWidget {
  const _CellTile({
    required this.row,
    required this.label,
    required this.onTap,
    required this.onCheck,
  });

  final _CellRow row;
  final String label;
  final VoidCallback onTap;
  final ValueChanged<bool> onCheck;

  @override
  Widget build(BuildContext context) {
    final specLine = [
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
              SizedBox(
                width: 42,
                child: Text(
                  label,
                  style: TextStyle(
                    fontSize: 12,
                    fontWeight: FontWeight.w700,
                    color: AppColors.muted,
                  ),
                ),
              ),
              const SizedBox(width: 6),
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
                    if (specLine.isNotEmpty) ...[
                      const SizedBox(height: 2),
                      Text(
                        specLine,
                        maxLines: 1,
                        overflow: TextOverflow.ellipsis,
                        style: TextStyle(fontSize: 11.5, color: AppColors.muted),
                      ),
                    ],
                    if (row.qty != null || row.note.trim().isNotEmpty) ...[
                      const SizedBox(height: 2),
                      Text(
                        [
                          if (row.qty != null) '数量 ${formatQty(row.qty)}',
                          if (row.note.trim().isNotEmpty) row.note.trim(),
                        ].join(' · '),
                        maxLines: 1,
                        overflow: TextOverflow.ellipsis,
                        style: TextStyle(
                            fontSize: 11, color: AppColors.placeholder),
                      ),
                    ],
                  ],
                ),
              ),
              const SizedBox(width: 6),
              if (row.cell.confidence > 0)
                Text(
                  '${(row.cell.confidence * 100).round()}%',
                  style: TextStyle(
                    fontSize: 11,
                    fontWeight: FontWeight.w600,
                    color: row.cell.confidence < 0.5
                        ? AppColors.warn
                        : AppColors.placeholder,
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

class _CellEditor extends StatefulWidget {
  const _CellEditor({required this.row, required this.label});

  final _CellRow row;
  final String label;

  @override
  State<_CellEditor> createState() => _CellEditorState();
}

class _CellEditorState extends State<_CellEditor> {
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
                    '核对 ${widget.label}',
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
            if (widget.row.cell.raw.trim().isNotEmpty) ...[
              Text(
                '标签原文：${widget.row.cell.raw.trim()}',
                style: TextStyle(fontSize: 11.5, color: AppColors.placeholder),
              ),
              const SizedBox(height: 8),
            ],
            LabeledField(
              label: '料号',
              child: TextField(
                controller: _pn,
                autofocus: true,
                decoration: const InputDecoration(hintText: '如 10K、100nF、SY8301ABC'),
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
                    label: '耐压',
                    child: TextField(
                      controller: _voltage,
                      decoration: const InputDecoration(hintText: '50V'),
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
            LabeledField(
              label: '名称 / 小类',
              child: TextField(
                controller: _name,
                decoration: const InputDecoration(hintText: '如 贴片电阻、MLCC'),
              ),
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
