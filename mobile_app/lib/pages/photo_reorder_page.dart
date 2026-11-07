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

/// 拍照重排位置：对着盒子拍一张，AI 按照片把现有格位数据对回正确的位置。
///
/// 对应桌面端「库位图 → AI 重排 → 重排核对」。手机上不保存盒子照片，
/// 所以每次现拍；移动是「整格内容搬家」，数量、备注、封装、耐压一起走。
class PhotoReorderPage extends StatefulWidget {
  const PhotoReorderPage({super.key, required this.box});

  final BoxSummary box;

  @override
  State<PhotoReorderPage> createState() => _PhotoReorderPageState();
}

class _PhotoReorderPageState extends State<PhotoReorderPage> {
  final AiSettingsStore _store = const AiSettingsStore();

  AppState? _app;
  Uint8List? _photo;
  List<Map<String, Object?>> _slots = const [];
  List<_MoveRow>? _rows;
  String? _raw;
  String? _error;
  bool _busy = false;
  int _elapsed = 0;
  Timer? _ticker;

  @override
  void didChangeDependencies() {
    super.didChangeDependencies();
    if (_app != null) return;
    _app = AppScope.read(context);
    _loadSlots();
  }

  @override
  void dispose() {
    _ticker?.cancel();
    super.dispose();
  }

  Future<void> _loadSlots() async {
    final db = _app?.database;
    if (db == null) return;
    final slots = await db.boxSlots(widget.box.uid);
    if (!mounted) return;
    setState(() => _slots = slots);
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

  String _label(int row, int col) => cellLabel(
        row,
        col,
        widget.box.cols,
        widget.box.blocks,
      );

  String _labelOf(Map<String, Object?> slot) =>
      (slot['label'] ?? '').toString().trim().isEmpty
          ? _label(
              (slot['row'] as num?)?.toInt() ?? 0,
              (slot['col'] as num?)?.toInt() ?? 0,
            )
          : (slot['label'] ?? '').toString();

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
    if (_slots.isEmpty) {
      _showError('这个盒子还没有格位数据，先拍照识图入库或手动录入。');
      return;
    }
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
      final entries = [
        for (final slot in _slots)
          {
            'id': '${slot['row']},${slot['col']}',
            'label': _labelOf(slot),
            'pn': (slot['pn'] ?? '').toString(),
            'name': (slot['part_name'] ?? '').toString(),
            'spec': (slot['spec'] ?? '').toString(),
            'voltage': (slot['voltage'] ?? '').toString(),
            'qty': (slot['qty'] as num?) == null
                ? ''
                : formatQty((slot['qty'] as num).toDouble()),
            'note': (slot['note'] ?? '').toString(),
          },
      ];
      final result = await AiClient(settings).reorder(
        imageBytes: photo,
        rows: widget.box.rows,
        cols: widget.box.cols,
        entries: entries,
      );
      if (!mounted) return;
      setState(() {
        _rows = _buildRows(result.moves);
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
      setState(() => _error = '重排失败：$error');
    } finally {
      _ticker?.cancel();
      if (mounted) setState(() => _busy = false);
    }
  }

  /// 一条有料格位一行：原格位、料号、目标格位、状态。
  List<_MoveRow> _buildRows(List<AiMove> moves) {
    final proposed = <String, AiMove>{for (final move in moves) move.id: move};
    final targetOf = <String, String>{
      for (final entry in proposed.entries)
        if ('${entry.value.row},${entry.value.col}' != entry.key)
          entry.key: '${entry.value.row},${entry.value.col}',
    };
    // 目标格现在有料时，只有「它自己也会挪走」才允许（与桌面 _free_moves 一致）。
    final occupied = <String>{for (final slot in _slots) '${slot['row']},${slot['col']}'};
    final accepted = freeMoves(targetOf, occupied);
    final blocked = targetOf.keys.where((id) => !accepted.containsKey(id)).toSet();

    final rows = <_MoveRow>[];
    for (final slot in _slots) {
      final id = '${slot['row']},${slot['col']}';
      final move = proposed[id];
      final pn = (slot['pn'] ?? '').toString();
      if (move == null) {
        rows.add(_MoveRow(
          id: id,
          label: _labelOf(slot),
          pn: pn,
          include: false,
          status: '没对上，保持原位',
        ));
        continue;
      }
      final dst = '${move.row},${move.col}';
      final same = dst == id;
      rows.add(_MoveRow(
        id: id,
        label: _labelOf(slot),
        pn: pn,
        target: dst,
        targetLabel: _label(move.row, move.col),
        photo: move.photo,
        include: !same && accepted.containsKey(id),
        status: same
            ? '就在原位'
            : blocked.contains(id)
                ? '目标被占用，不移动'
                : '',
      ));
    }
    return rows;
  }

  Future<void> _apply() async {
    final db = _app?.database;
    if (db == null) return;
    final rows = (_rows ?? const <_MoveRow>[])
        .where((row) => row.include && row.target != null)
        .toList();
    if (rows.isEmpty) {
      _showError('还没有勾选要移动的格位。');
      return;
    }
    final byId = <String, Map<String, Object?>>{
      for (final slot in _slots) '${slot['row']},${slot['col']}': slot,
    };
    // 用户可能取消了中间几格：用勾选后的集合重新算一次，避免写进「本该挪走但没勾」
    // 的格位把别人的数据盖掉。
    final occupied = <String>{for (final slot in _slots) '${slot['row']},${slot['col']}'};
    final accepted = freeMoves(
      {for (final row in rows) row.id: row.target!},
      occupied,
    );
    final blocked = rows.where((row) => !accepted.containsKey(row.id)).toList();
    if (blocked.isNotEmpty) {
      _showError(
        '这些勾选的目标格现在有料、且那一格自己没勾要移动，会互相覆盖：'
        '${blocked.take(6).map((row) => '${row.label}→${row.targetLabel}').join('、')}。'
        '请取消勾选，或把目标格也勾上。',
      );
      return;
    }
    final targets = <String>{
      for (final row in rows)
        if (accepted.containsKey(row.id)) row.target!,
    };
    final navigator = Navigator.of(context);
    final messenger = ScaffoldMessenger.of(context);

    setState(() => _busy = true);
    try {
      // 先把目标格写入（内容取自快照），再清空没有变成目标的源格；
      // 顺序反过来的话，链式移动会把刚写进去的内容清掉。
      for (final row in rows) {
        final source = byId[row.id];
        if (source == null) continue;
        final parts = row.target!.split(',');
        final dstRow = int.parse(parts[0]);
        final dstCol = int.parse(parts[1]);
        final name = (source['part_name'] ?? '').toString().trim();
        await db.saveSlot(
          boxUid: widget.box.uid,
          row: dstRow,
          col: dstCol,
          set: {
            'pn': (source['pn'] ?? '').toString(),
            'qty': (source['qty'] as num?)?.toDouble(),
            'note': (source['note'] ?? '').toString(),
            'spec': (source['spec'] ?? '').toString(),
            'voltage': (source['voltage'] ?? '').toString(),
            if (name.isNotEmpty) 'name': name,
          },
          action: '拍照重排',
        );
      }
      for (final row in rows) {
        if (targets.contains(row.id)) continue;
        final parts = row.id.split(',');
        await db.clearSlot(
          boxUid: widget.box.uid,
          row: int.parse(parts[0]),
          col: int.parse(parts[1]),
          action: '拍照重排',
        );
      }
      _app?.notifyLocalChange();
      if (!mounted) return;
      navigator.pop();
      messenger.showSnackBar(
        SnackBar(content: Text('已按照片移动 ${rows.length} 格（先存本机，回网自动同步）。')),
      );
    } catch (error) {
      if (mounted) _showError('移动失败：$error');
    } finally {
      if (mounted) setState(() => _busy = false);
    }
  }

  @override
  Widget build(BuildContext context) {
    final rows = _rows;
    final selected =
        rows?.where((row) => row.include && row.target != null).length ?? 0;
    return Scaffold(
      appBar: AppBar(
        title: Text('拍照重排 · ${widget.box.name}',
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
                                onPressed: _busy || _slots.isEmpty
                                    ? null
                                    : _pick,
                                icon: const Icon(Icons.photo_camera_outlined,
                                    size: 18),
                                label: const Text('拍照'),
                              ),
                            ),
                            const SizedBox(width: 8),
                            Expanded(
                              child: OutlinedButton.icon(
                                onPressed: _busy || _slots.isEmpty
                                    ? null
                                    : () => _pick(gallery: true),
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
                                    _rows == null ? '按照片核对' : '重新核对'),
                              ),
                            ),
                          ],
                        ),
                        if (_busy) ...[
                          const SizedBox(height: 10),
                          Text(
                            'AI 正在按照片核对 ${_slots.length} 个格位…已用 $_elapsed 秒',
                            style:
                                TextStyle(fontSize: 12, color: AppColors.muted),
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
                    '核对结果：勾选 $selected 格要移动',
                    style: TextStyle(
                      fontSize: 13,
                      fontWeight: FontWeight.w600,
                      color: AppColors.text,
                    ),
                  ),
                  const SizedBox(height: 8),
                  for (final row in rows) ...[
                    _MoveTile(
                      row: row,
                      onCheck: row.target == null || row.status.isNotEmpty
                          ? null
                          : (value) => setState(() => row.include = value),
                    ),
                    const SizedBox(height: 8),
                  ],
                ] else if (!_busy) ...[
                  const SizedBox(height: 10),
                  SectionCard(
                    title: '这是做什么的',
                    child: Text(
                      '格位数据在电脑/手机里是对的，但盒子里的实物顺序被打乱了。'
                      '拍一张盒子的照片，AI 会把每条格位数据对回照片里标签相同的那一格；'
                      '核对后勾选要移动的，点下面的按钮整格搬过去。\n\n'
                      '当前盒子有 ${_slots.length} 个有料格位。'
                      '目标格有料的移动会自动排除，不会互相覆盖。',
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
                  onPressed: selected == 0 ? null : _apply,
                  child: Text(selected == 0 ? '移动勾选的格位' : '移动勾选的格位（$selected）'),
                ),
              ),
            ),
        ],
      ),
    );
  }
}

class _MoveRow {
  _MoveRow({
    required this.id,
    required this.label,
    required this.pn,
    this.target,
    this.targetLabel,
    this.photo = '',
    this.status = '',
    this.include = false,
  });

  final String id;
  final String label;
  final String pn;
  final String? target;
  final String? targetLabel;
  final String photo;
  final String status;
  bool include;
}

class _MoveTile extends StatelessWidget {
  const _MoveTile({required this.row, required this.onCheck});

  final _MoveRow row;
  final ValueChanged<bool>? onCheck;

  @override
  Widget build(BuildContext context) {
    final target = row.targetLabel;
    return Container(
      padding: const EdgeInsets.fromLTRB(8, 8, 12, 8),
      decoration: BoxDecoration(
        color: AppColors.card,
        borderRadius: BorderRadius.circular(kRadiusSmall),
        border: Border.all(
          color: row.include ? AppColors.accentLine : AppColors.line,
        ),
      ),
      child: Row(
        children: [
          Checkbox(
            value: row.include,
            onChanged: onCheck == null
                ? null
                : (value) => onCheck!(value ?? false),
          ),
          Expanded(
            child: Column(
              crossAxisAlignment: CrossAxisAlignment.start,
              children: [
                Row(
                  children: [
                    Text(
                      row.label,
                      style: TextStyle(
                        fontSize: 12,
                        fontWeight: FontWeight.w700,
                        color: AppColors.muted,
                      ),
                    ),
                    if (target != null) ...[
                      Icon(Icons.arrow_forward_rounded,
                          size: 14, color: AppColors.placeholder),
                      Text(
                        target,
                        style: TextStyle(
                          fontSize: 12,
                          fontWeight: FontWeight.w700,
                          color: AppColors.accent,
                        ),
                      ),
                    ],
                    const SizedBox(width: 8),
                    Expanded(
                      child: Text(
                        row.pn,
                        maxLines: 1,
                        overflow: TextOverflow.ellipsis,
                        style: TextStyle(
                          fontSize: 14,
                          fontWeight: FontWeight.w700,
                          color: AppColors.text,
                        ),
                      ),
                    ),
                  ],
                ),
                if (row.photo.isNotEmpty) ...[
                  const SizedBox(height: 2),
                  Text(
                    '照片上：${row.photo}',
                    maxLines: 1,
                    overflow: TextOverflow.ellipsis,
                    style: TextStyle(fontSize: 11, color: AppColors.muted),
                  ),
                ],
                if (row.status.isNotEmpty) ...[
                  const SizedBox(height: 2),
                  Text(
                    row.status,
                    style: TextStyle(fontSize: 11, color: AppColors.warn),
                  ),
                ],
              ],
            ),
          ),
        ],
      ),
    );
  }
}
