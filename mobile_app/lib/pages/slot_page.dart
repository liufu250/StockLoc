import 'package:flutter/material.dart';

import '../data/local_database.dart';
import '../data/sync_engine.dart';
import '../label/content.dart';
import '../models.dart';
import '../session.dart';
import '../theme.dart';
import '../widgets.dart';
import 'component_count_page.dart';
import 'label_print_page.dart';

/// 格位详情：读本地库；修改先写本地 + 发件箱，离线也能用。
/// 409 冲突在页顶给「用我的覆盖 / 用对方的」。
class SlotPage extends StatefulWidget {
  const SlotPage({
    super.key,
    required this.boxUid,
    required this.row,
    required this.col,
    this.boxName,
    this.label,
  });

  final String boxUid;
  final int row;
  final int col;
  final String? boxName;
  final String? label;

  @override
  State<SlotPage> createState() => _SlotPageState();
}

class _SlotPageState extends State<SlotPage> {
  SlotDetail? _detail;
  List<OutboxEntry> _conflicts = const [];
  bool _loading = true;
  bool _busy = false;
  String? _error;

  late final AppState _app;
  bool _started = false;
  int _seenVersion = -1;

  @override
  void didChangeDependencies() {
    super.didChangeDependencies();
    if (_started) return;
    _started = true;
    _app = AppScope.read(context);
    _app.addListener(_onAppChanged);
    _load(pullBase: true);
  }

  void _onAppChanged() {
    if (_app.dataVersion == _seenVersion) return;
    _seenVersion = _app.dataVersion;
    _load();
  }

  @override
  void dispose() {
    _app.removeListener(_onAppChanged);
    super.dispose();
  }

  Future<void> _load({bool pullBase = false}) async {
    final db = _app.database;
    if (db == null) {
      setState(() {
        _loading = false;
        _error = '本地数据还没准备好。';
      });
      return;
    }
    setState(() {
      _loading = _detail == null;
      _error = null;
    });
    try {
      if (pullBase) {
        // 在线时顺手缓存 base.hlc；离线失败就算了，本地照样能编辑。
        await _app.refreshSlotBase(widget.boxUid, widget.row, widget.col);
      }
      final detail =
          await db.slotDetail(widget.boxUid, widget.row, widget.col);
      final conflicts =
          await db.conflictsForCell(widget.boxUid, widget.row, widget.col);
      if (!mounted) return;
      setState(() {
        _detail = detail;
        _conflicts = conflicts;
        _loading = false;
      });
    } catch (error) {
      if (!mounted) return;
      setState(() {
        _loading = false;
        _error = '读本地库失败：$error';
      });
    }
  }

  Future<void> _refresh() async {
    await _app.syncNow();
    await _load(pullBase: true);
  }

  void _openSlot(SameLocation location) {
    Navigator.of(context).push(
      MaterialPageRoute<void>(
        builder: (_) => SlotPage(
          boxUid: location.boxUid,
          row: location.row,
          col: location.col,
          boxName: location.boxName,
          label: location.label,
        ),
      ),
    );
  }

  /// 打开标签预览 / 打印页：内容规则和桌面端 `label.py` 一致。
  void _openLabel(SlotDetail detail, String? label) {
    final cell = detail.cell;
    if (cell == null || cell.pn.isEmpty) return;
    final part = detail.part;
    Navigator.of(context).push(
      MaterialPageRoute<void>(
        builder: (_) => LabelPrintPage(
          content: LabelContent(
            pn: cell.pn,
            name: part?.name ?? '',
            spec: cell.spec.isNotEmpty ? cell.spec : (part?.spec ?? ''),
            voltage:
                cell.voltage.isNotEmpty ? cell.voltage : (part?.voltage ?? ''),
            lcsc: part?.lcsc ?? '',
            cellLabel: label ?? detail.label,
          ),
        ),
      ),
    );
  }

  Future<void> _edit(SlotDetail detail) async {
    final result = await showModalBottomSheet<Map<String, Object?>>(
      context: context,
      isScrollControlled: true,
      backgroundColor: AppColors.card,
      shape: const RoundedRectangleBorder(
        borderRadius: BorderRadius.vertical(top: Radius.circular(kRadius)),
      ),
      builder: (_) => _SlotEditor(detail: detail),
    );
    if (result == null || !mounted) return;
    if (result.isEmpty) return;
    final db = _app.database;
    if (db == null) return;
    setState(() => _busy = true);
    try {
      final pn = (result['pn'] ?? detail.cell?.pn ?? '').toString().trim();
      if (pn.isEmpty && !detail.isEmpty) {
        await db.clearSlot(
          boxUid: widget.boxUid,
          row: widget.row,
          col: widget.col,
        );
      } else {
        await db.saveSlot(
          boxUid: widget.boxUid,
          row: widget.row,
          col: widget.col,
          set: result,
        );
      }
      _app.notifyLocalChange();
      if (!mounted) return;
      ScaffoldMessenger.of(context).showSnackBar(
        SnackBar(
          content: Text(_app.sync?.phase == SyncPhase.online
              ? '已保存，正在同步到电脑。'
              : '已保存到本机；电脑不在线，回网后会自动同步。'),
        ),
      );
      await _load();
    } catch (error) {
      if (mounted) {
        ScaffoldMessenger.of(context)
            .showSnackBar(SnackBar(content: Text('保存失败：$error')));
      }
    } finally {
      if (mounted) setState(() => _busy = false);
    }
  }

  Future<void> _clear(SlotDetail detail) async {
    if (detail.isEmpty) return;
    final confirmed = await showDialog<bool>(
      context: context,
      builder: (context) => AlertDialog(
        title: const Text('清空这一格？', style: TextStyle(fontSize: 16)),
        content: Text(
          '会把「${detail.cell!.pn}」和数量从这一格移除。'
          '电脑不在线时也是先存本机，回网后同步。',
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
            child: const Text('清空'),
          ),
        ],
      ),
    );
    if (confirmed != true || !mounted) return;
    final db = _app.database;
    if (db == null) return;
    setState(() => _busy = true);
    try {
      await db.clearSlot(
        boxUid: widget.boxUid,
        row: widget.row,
        col: widget.col,
      );
      _app.notifyLocalChange();
      await _load();
    } catch (error) {
      if (mounted) {
        ScaffoldMessenger.of(context)
            .showSnackBar(SnackBar(content: Text('清空失败：$error')));
      }
    } finally {
      if (mounted) setState(() => _busy = false);
    }
  }

  Future<void> _resolve(bool mine) async {
    final entry = _conflicts.isEmpty ? null : _conflicts.first;
    if (entry == null) return;
    setState(() => _busy = true);
    try {
      if (mine) {
        await _app.resolveConflictMine(entry);
      } else {
        await _app.resolveConflictTheirs(entry);
      }
      await _load();
    } on SyncException catch (error) {
      if (mounted) {
        ScaffoldMessenger.of(context)
            .showSnackBar(SnackBar(content: Text(error.message)));
      }
    } catch (error) {
      if (mounted) {
        ScaffoldMessenger.of(context)
            .showSnackBar(SnackBar(content: Text('处理冲突失败：$error')));
      }
    } finally {
      if (mounted) setState(() => _busy = false);
    }
  }

  /// 右上角「拍照数个数」：本机分割计数，回来直接把数量写进这一格。
  Future<void> _countByPhoto() async {
    final detail = _detail;
    if (detail == null || detail.isEmpty || _busy) return;
    final count = await Navigator.of(context).push<int>(
      MaterialPageRoute<int>(
        builder: (_) => ComponentCountPage(pn: detail.cell?.pn ?? ''),
      ),
    );
    if (count == null || !mounted) return;
    final db = _app.database;
    if (db == null) return;
    setState(() => _busy = true);
    try {
      await db.saveSlot(
        boxUid: widget.boxUid,
        row: widget.row,
        col: widget.col,
        set: {'qty': count.toDouble()},
        action: '拍照数个数',
      );
      _app.notifyLocalChange();
      if (!mounted) return;
      ScaffoldMessenger.of(context).showSnackBar(
        SnackBar(content: Text('数量已记为 $count 个（先存本机，回网自动同步）。')),
      );
      await _load();
    } catch (error) {
      if (mounted) {
        ScaffoldMessenger.of(context)
            .showSnackBar(SnackBar(content: Text('保存数量失败：$error')));
      }
    } finally {
      if (mounted) setState(() => _busy = false);
    }
  }

  @override
  Widget build(BuildContext context) {
    final detail = _detail;
    final label = detail?.label ?? widget.label;
    return Scaffold(
      appBar: AppBar(
        title: Text(label == null || label.isEmpty ? '格位详情' : '格位 $label'),
        actions: [
          IconButton(
            tooltip: detail == null || detail.isEmpty
                ? '拍照数个数（这一格还没有料号）'
                : '拍照数个数',
            onPressed: detail == null || detail.isEmpty || _busy
                ? null
                : _countByPhoto,
            icon: const Icon(Icons.photo_camera_outlined, size: 20),
          ),
          IconButton(
            tooltip: '刷新',
            onPressed: _refresh,
            icon: const Icon(Icons.refresh_rounded, size: 20),
          ),
        ],
      ),
      body: RefreshIndicator(
        color: AppColors.accent,
        onRefresh: _refresh,
        child: ListView(
          physics: const AlwaysScrollableScrollPhysics(),
          padding: const EdgeInsets.fromLTRB(14, 4, 14, 24),
          children: [
            if (_error != null) ErrorBar(message: _error!, onRetry: _load),
            if (_conflicts.isNotEmpty) ...[
              _ConflictCard(
                entry: _conflicts.first,
                localQty: detail?.cell?.qty,
                localPn: detail?.cell?.pn,
                busy: _busy,
                onMine: () => _resolve(true),
                onTheirs: () => _resolve(false),
              ),
              const SizedBox(height: 10),
            ],
            if (_loading)
              const Padding(
                padding: EdgeInsets.symmetric(vertical: 60),
                child: Center(
                  child: SizedBox(
                    width: 22,
                    height: 22,
                    child: CircularProgressIndicator(strokeWidth: 2),
                  ),
                ),
              ),
            if (detail != null) ..._content(detail, label),
          ],
        ),
      ),
    );
  }

  List<Widget> _content(SlotDetail detail, String? label) {
    final cell = detail.cell;
    final part = detail.part;
    final boxName = widget.boxName ?? detail.boxUid;
    final name = (part?.nameText.isNotEmpty ?? false)
        ? part!.nameText
        : (part?.name ?? '');
    final matching = detail.matchingPending;
    final online = _app.sync?.phase == SyncPhase.online;

    return [
      SectionCard(
        child: Column(
          crossAxisAlignment: CrossAxisAlignment.start,
          children: [
            Row(
              crossAxisAlignment: CrossAxisAlignment.start,
              children: [
                Expanded(
                  child: Column(
                    crossAxisAlignment: CrossAxisAlignment.start,
                    children: [
                      Text(
                        detail.isEmpty ? '空格位' : cell!.pn,
                        style: TextStyle(
                          fontSize: 22,
                          fontWeight: FontWeight.w700,
                          color: detail.isEmpty
                              ? AppColors.placeholder
                              : AppColors.text,
                        ),
                      ),
                      if (name.isNotEmpty) ...[
                        const SizedBox(height: 3),
                        Text(
                          name,
                          style: TextStyle(
                              fontSize: 12.5, color: AppColors.muted),
                        ),
                      ],
                    ],
                  ),
                ),
                if (!detail.isEmpty)
                  Column(
                    crossAxisAlignment: CrossAxisAlignment.end,
                    children: [
                      Text(
                        formatQty(cell!.qty),
                        style: TextStyle(
                          fontSize: 22,
                          fontWeight: FontWeight.w700,
                          color: AppColors.accent,
                        ),
                      ),
                      if ((part?.unit ?? '').isNotEmpty)
                        Text(
                          part!.unit,
                          style: TextStyle(
                              fontSize: 11, color: AppColors.muted),
                        ),
                      if (cell.qty == null)
                        Text(
                          '数量未知',
                          style: TextStyle(
                              fontSize: 10.5, color: AppColors.placeholder),
                        ),
                    ],
                  ),
              ],
            ),
            if (!detail.isEmpty &&
                (cell!.spec.isNotEmpty || cell.voltage.isNotEmpty)) ...[
              const SizedBox(height: 10),
              Wrap(
                spacing: 6,
                runSpacing: 4,
                children: [
                  if (cell.spec.isNotEmpty) TagChip('封装 ${cell.spec}'),
                  if (cell.voltage.isNotEmpty)
                    TagChip(
                      '耐压 ${cell.voltage}',
                      color: AppColors.muted,
                      background: AppColors.lineSoft,
                    ),
                ],
              ),
            ],
            const SizedBox(height: 12),
            Wrap(
              spacing: 8,
              runSpacing: 8,
              children: [
                FilledButton.tonalIcon(
                  onPressed: _busy ? null : () => _edit(detail),
                  icon: const Icon(Icons.edit_rounded, size: 18),
                  label: const Text('编辑这一格'),
                ),
                if (!detail.isEmpty)
                  OutlinedButton(
                    onPressed: _busy ? null : () => _clear(detail),
                    style: OutlinedButton.styleFrom(
                      foregroundColor: AppColors.danger,
                    ),
                    child: const Text('清空'),
                  ),
              ],
            ),
            if (!detail.isEmpty) ...[
              const SizedBox(height: 8),
              FilledButton.tonalIcon(
                onPressed: () => _openLabel(detail, label),
                icon: const Icon(Icons.print_rounded, size: 18),
                label: const Text('打印标签'),
              ),
            ],
            const SizedBox(height: 8),
            Text(
              online
                  ? '修改会先存到本机，再自动同步到电脑。'
                  : '离线：修改先存到本机，回网后自动同步；电脑不在线也能查、能改。',
              style: TextStyle(
                  fontSize: 11.5, height: 1.4, color: AppColors.placeholder),
            ),
          ],
        ),
      ),
      const SizedBox(height: 10),
      SectionCard(
        title: '位置',
        child: Column(
          children: [
            KvRow(label: '盒子', value: boxName),
            KvRow(label: '格位', value: label ?? detail.label),
            KvRow(label: '序号', value: '${detail.cellNumber}'),
            if (cell != null) KvRow(label: '本格备注', value: cell.note),
          ],
        ),
      ),
      if (part != null) ...[
        const SizedBox(height: 10),
        SectionCard(
          title: '料号档案',
          child: Column(
            children: [
              KvRow(label: '料号', value: part.pn),
              if (part.name.isNotEmpty) KvRow(label: '名称', value: part.name),
              if (part.lcsc.isNotEmpty) KvRow(label: '立创编号', value: part.lcsc),
              if (part.dielectric.isNotEmpty)
                KvRow(label: '介质', value: part.dielectric),
              if (part.tolerance.isNotEmpty)
                KvRow(label: '容差', value: part.tolerance),
              if (part.note.isNotEmpty) KvRow(label: '料号备注', value: part.note),
            ],
          ),
        ),
      ],
      if (detail.samePn.isNotEmpty) ...[
        const SizedBox(height: 10),
        SectionCard(
          title: '同料号的其它位置（${detail.samePn.length}）',
          child: Column(
            children: [
              for (final location in detail.samePn)
                _LocationRow(
                  location: location,
                  onTap: () => _openSlot(location),
                ),
              if (detail.samePnTruncated)
                Padding(
                  padding: EdgeInsets.only(top: 6),
                  child: Text(
                    '只列了前 20 条，更多的在电脑端看。',
                    style: TextStyle(fontSize: 11.5, color: AppColors.placeholder),
                  ),
                ),
            ],
          ),
        ),
      ],
      if (matching.isNotEmpty) ...[
        const SizedBox(height: 10),
        SectionCard(
          title: '待入库匹配（${matching.length}）',
          child: Column(
            children: [
              for (final item in matching) _PendingRow(item: item),
            ],
          ),
        ),
      ],
    ];
  }
}

class _ConflictCard extends StatelessWidget {
  const _ConflictCard({
    required this.entry,
    required this.localPn,
    required this.localQty,
    required this.busy,
    required this.onMine,
    required this.onTheirs,
  });

  final OutboxEntry entry;
  final String? localPn;
  final double? localQty;
  final bool busy;
  final VoidCallback onMine;
  final VoidCallback onTheirs;

  @override
  Widget build(BuildContext context) {
    final theirs = entry.detail['current'];
    final map = theirs is Map ? Map<String, dynamic>.from(theirs) : null;
    return Container(
      padding: const EdgeInsets.all(12),
      decoration: BoxDecoration(
        color: AppColors.warnBg,
        borderRadius: BorderRadius.circular(kRadius),
      ),
      child: Column(
        crossAxisAlignment: CrossAxisAlignment.start,
        children: [
          Row(
            children: [
              Icon(Icons.sync_problem_rounded, size: 17, color: AppColors.warn),
              SizedBox(width: 6),
              Text(
                '这一格在电脑上被改过',
                style: TextStyle(
                  fontSize: 13,
                  fontWeight: FontWeight.w700,
                  color: AppColors.warn,
                ),
              ),
            ],
          ),
          const SizedBox(height: 6),
          Text(
            '你离线改的值：${localPn?.isNotEmpty == true ? localPn : '（空）'}'
            ' · 数量 ${formatQty(localQty)}\n'
            '电脑上是：${map == null ? '（请点「用对方的」读取）' : '${map['pn'] ?? ''} · 数量 ${formatQty(map['qty'] is num ? (map['qty'] as num).toDouble() : null)}'}',
            style: TextStyle(
                fontSize: 12, height: 1.5, color: AppColors.text),
          ),
          const SizedBox(height: 8),
          Wrap(
            spacing: 8,
            children: [
              FilledButton(
                onPressed: busy ? null : onMine,
                child: const Text('用我的覆盖'),
              ),
              OutlinedButton(
                onPressed: busy ? null : onTheirs,
                child: const Text('用对方的'),
              ),
            ],
          ),
          const SizedBox(height: 4),
          Text(
            '「用我的」会先重新读一次电脑上的版本，再用新的提交序号提交。',
            style: TextStyle(fontSize: 11, color: AppColors.muted),
          ),
        ],
      ),
    );
  }
}

class _LocationRow extends StatelessWidget {
  const _LocationRow({required this.location, required this.onTap});

  final SameLocation location;
  final VoidCallback onTap;

  @override
  Widget build(BuildContext context) {
    return InkWell(
      onTap: onTap,
      borderRadius: BorderRadius.circular(6),
      child: Padding(
        padding: const EdgeInsets.symmetric(vertical: 8),
        child: Row(
          children: [
            Expanded(
              child: Text(
                '${location.boxName} · ${location.label}',
                maxLines: 1,
                overflow: TextOverflow.ellipsis,
                style: TextStyle(fontSize: 13, color: AppColors.text),
              ),
            ),
            Text(
              formatQty(location.qty),
              style: TextStyle(
                fontSize: 13,
                fontWeight: FontWeight.w600,
                color: AppColors.accent,
              ),
            ),
            const SizedBox(width: 4),
            Icon(Icons.chevron_right_rounded,
                size: 16, color: AppColors.placeholder),
          ],
        ),
      ),
    );
  }
}

class _PendingRow extends StatelessWidget {
  const _PendingRow({required this.item});

  final PendingItem item;

  @override
  Widget build(BuildContext context) {
    final subtitle = [
      if (item.name.isNotEmpty) item.name,
      if (item.spec.isNotEmpty) item.spec,
      if (item.voltage.isNotEmpty) item.voltage,
      if (item.lcsc.isNotEmpty) item.lcsc,
    ].join(' · ');
    return Padding(
      padding: const EdgeInsets.symmetric(vertical: 6),
      child: Row(
        crossAxisAlignment: CrossAxisAlignment.start,
        children: [
          Expanded(
            child: Column(
              crossAxisAlignment: CrossAxisAlignment.start,
              children: [
                Text(
                  item.pn,
                  maxLines: 1,
                  overflow: TextOverflow.ellipsis,
                  style: TextStyle(
                    fontSize: 13,
                    fontWeight: FontWeight.w600,
                    color: AppColors.text,
                  ),
                ),
                if (subtitle.isNotEmpty)
                  Text(
                    subtitle,
                    maxLines: 1,
                    overflow: TextOverflow.ellipsis,
                    style:
                        TextStyle(fontSize: 11.5, color: AppColors.muted),
                  ),
              ],
            ),
          ),
          const SizedBox(width: 8),
          Text(
            formatQty(item.qty),
            style: TextStyle(
              fontSize: 13,
              fontWeight: FontWeight.w600,
              color: AppColors.text,
            ),
          ),
        ],
      ),
    );
  }
}

/// 编辑格位的底部表单：只提交改过的字段（字段级语义）。
class _SlotEditor extends StatefulWidget {
  const _SlotEditor({required this.detail});

  final SlotDetail detail;

  @override
  State<_SlotEditor> createState() => _SlotEditorState();
}

class _SlotEditorState extends State<_SlotEditor> {
  late final TextEditingController _pn;
  late final TextEditingController _qty;
  late final TextEditingController _note;
  late final TextEditingController _spec;
  late final TextEditingController _voltage;
  late final TextEditingController _name;
  String? _error;

  @override
  void initState() {
    super.initState();
    final cell = widget.detail.cell;
    _pn = TextEditingController(text: cell?.pn ?? '');
    _qty = TextEditingController(
      text: cell?.qty == null ? '' : formatQty(cell!.qty),
    );
    _note = TextEditingController(text: cell?.note ?? '');
    _spec = TextEditingController(text: cell?.spec ?? '');
    _voltage = TextEditingController(text: cell?.voltage ?? '');
    _name = TextEditingController(text: widget.detail.part?.name ?? '');
  }

  @override
  void dispose() {
    for (final controller in [_pn, _qty, _note, _spec, _voltage, _name]) {
      controller.dispose();
    }
    super.dispose();
  }

  void _submit() {
    final cell = widget.detail.cell;
    final set = <String, Object?>{};
    final pn = _pn.text.trim();
    if (pn != (cell?.pn ?? '')) set['pn'] = pn;

    final qtyText = _qty.text.trim();
    final qty = qtyText.isEmpty ? null : double.tryParse(qtyText);
    if (qtyText.isNotEmpty && qty == null) {
      setState(() => _error = '数量要填数字，或者留空表示「数量未知」。');
      return;
    }
    if (qty != cell?.qty) set['qty'] = qty;

    final note = _note.text.trim();
    if (note != (cell?.note ?? '')) set['note'] = note;
    final spec = _spec.text.trim();
    if (spec != (cell?.spec ?? '')) set['spec'] = spec;
    final voltage = _voltage.text.trim();
    if (voltage != (cell?.voltage ?? '')) set['voltage'] = voltage;
    final name = _name.text.trim();
    final oldName = widget.detail.part?.name ?? '';
    if (name != oldName) set['name'] = name;

    if (set.isEmpty) {
      Navigator.of(context).pop(const <String, Object?>{});
      return;
    }
    Navigator.of(context).pop(set);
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
                    '编辑格位',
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
            Text(
              '只提交改过的字段；没动的字段不会被覆盖。',
              style: TextStyle(fontSize: 11.5, color: AppColors.muted),
            ),
            const SizedBox(height: 12),
            LabeledField(
              label: '料号',
              child: TextField(
                controller: _pn,
                decoration: const InputDecoration(hintText: '留空 = 清空这一格'),
              ),
            ),
            const SizedBox(height: 10),
            LabeledField(
              label: '数量',
              hint: '留空表示「数量未知」，不是 0。',
              child: TextField(
                controller: _qty,
                keyboardType:
                    const TextInputType.numberWithOptions(decimal: true),
                decoration: const InputDecoration(hintText: '如 100'),
              ),
            ),
            const SizedBox(height: 10),
            Row(
              crossAxisAlignment: CrossAxisAlignment.start,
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
              ],
            ),
            const SizedBox(height: 10),
            LabeledField(
              label: '名称（料号档案）',
              hint: '改了会影响这个料号的所有格位。',
              child: TextField(
                controller: _name,
                decoration: const InputDecoration(hintText: '贴片电阻'),
              ),
            ),
            const SizedBox(height: 10),
            LabeledField(
              label: '本格备注',
              child: TextField(
                controller: _note,
                maxLines: 2,
                decoration: const InputDecoration(hintText: '盘过 / 只剩一盘'),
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
            SizedBox(
              width: double.infinity,
              child: FilledButton(
                onPressed: _submit,
                child: const Text('保存到本机'),
              ),
            ),
          ],
        ),
      ),
    );
  }
}
