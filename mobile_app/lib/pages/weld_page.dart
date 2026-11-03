import 'dart:async';
import 'dart:io';

import 'package:flutter/material.dart';
import 'package:path/path.dart' as p;
import 'package:path_provider/path_provider.dart';

import '../models.dart';
import '../session.dart';
import '../theme.dart';
import '../weld/weld_match.dart';
import '../weld/weld_source.dart';
import '../weld/weld_store.dart';
import '../weld/weld_view.dart';
import '../weld/weld_web.dart';
import '../widgets.dart';
import 'box_grid_page.dart';

/// 测试里替换板图（WebView 在 `flutter test` 里跑不起来）。
typedef WeldBoardBuilder = Widget Function(
  BuildContext context,
  String htmlPath,
  void Function(List<String> refs) onRowTapped,
);

/// 焊接辅助：上板图（内嵌用户导入的立创离线 HTML）+ 下原生清单。
///
/// 清单是自己的，库位匹配和扣库存都在手机本地完成；板图只负责显示与互相选中，
/// 不往页面里插入任何东西（电脑端那条注入列的路已经废弃）。
class WeldPage extends StatefulWidget {
  const WeldPage({super.key, this.boardBuilder, this.initialBoardPath});

  final WeldBoardBuilder? boardBuilder;

  /// 启动时直接打开这份 HTML（测试、以及将来从最近记录/深链进来时用）。
  final String? initialBoardPath;

  @override
  State<WeldPage> createState() => _WeldPageState();
}

class _WeldPageState extends State<WeldPage> {
  static const double _headerExtent = 34;
  static const double _rowExtent = 78;
  static const String _splitKey = 'weld.split';

  final _search = TextEditingController();
  final _scroll = ScrollController();
  final _boardKey = GlobalKey<WeldBoardViewState>();

  AppState? _app;
  WeldDesk? _desk;
  bool _started = false;
  int _seenVersion = -1;

  WeldFilter _filter = WeldFilter.all;
  WeldLayer _layer = WeldLayer.all;
  WeldSort _sort = WeldSort.byRef;
  final Set<int> _collapsed = {};
  String? _selectedToken;

  double _split = 0.45;
  bool _boardFull = false;
  bool _listFull = false;
  bool _mode3d = false;
  bool _boardReady = false;
  bool _importing = false;

  // 「从电脑取导出文件」的进度：阶段名 + 已收 / 总字节（见 _fetchBanner）
  String? _fetchStage;
  int _fetchReceived = 0;
  int? _fetchTotal;

  @override
  void didChangeDependencies() {
    super.didChangeDependencies();
    if (_started) return;
    _started = true;
    _app = AppScope.read(context);
    _app!.addListener(_onAppChanged);
    _boot();
  }

  Future<void> _boot() async {
    final db = _app?.database;
    if (db == null) return;
    final split = double.tryParse(await db.metaValue(_splitKey) ?? '');
    final desk = WeldDesk(
      db: db,
      onStockChanged: () => _app?.notifyLocalChange(),
    );
    desk.addListener(_onDeskChanged);
    await desk.loadRecent();
    if (!mounted) return;
    setState(() {
      _desk = desk;
      if (split != null) _split = split.clamp(0.15, 0.85).toDouble();
    });
    final initial = widget.initialBoardPath;
    if (initial != null) await _open(initial);
  }

  void _onDeskChanged() {
    if (mounted) setState(() {});
  }

  void _onAppChanged() {
    final version = _app?.dataVersion ?? 0;
    if (version == _seenVersion) return;
    _seenVersion = version;
    _desk?.reloadInventory();
  }

  @override
  void dispose() {
    _app?.removeListener(_onAppChanged);
    _desk?.removeListener(_onDeskChanged);
    _desk?.dispose();
    _search.dispose();
    _scroll.dispose();
    super.dispose();
  }

  // ---------------- 导入 / 换板 ----------------

  Future<void> _openImportMenu() async {
    final desk = _desk;
    if (desk == null) return;
    await desk.loadRecent();
    if (!mounted) return;
    await showModalBottomSheet<void>(
      context: context,
      showDragHandle: true,
      backgroundColor: AppColors.card,
      builder: (sheet) => SafeArea(
        child: Column(
          mainAxisSize: MainAxisSize.min,
          children: [
            const ListTile(
              dense: true,
              title: Text(
                '导入立创焊接 HTML',
                style: TextStyle(fontSize: 14, fontWeight: FontWeight.w700),
              ),
              subtitle: Text(
                '立创「焊接辅助工具 → 导出 → 离线 Html」导出的文件',
                style: TextStyle(fontSize: 12),
              ),
            ),
            ListTile(
              leading: const Icon(Icons.folder_open_rounded, size: 20),
              title: const Text('从本机文件导入'),
              subtitle: const Text(
                '系统文件选择器；现在唯一能用的路径',
                style: TextStyle(fontSize: 12),
              ),
              onTap: () {
                Navigator.of(sheet).pop();
                _importFromFile();
              },
            ),
            ListTile(
              leading: const Icon(Icons.lan_outlined, size: 20),
              title: const Text('从电脑取导出文件'),
              subtitle: const Text(
                '需要电脑端开放 /api/weld/exports',
                style: TextStyle(fontSize: 12),
              ),
              onTap: () {
                Navigator.of(sheet).pop();
                _importFromPc();
              },
            ),
            if (desk.recent.isNotEmpty) ...[
              const Divider(height: 1),
              const ListTile(
                dense: true,
                title: Text(
                  '最近打开的板子',
                  style: TextStyle(fontSize: 13, fontWeight: FontWeight.w600),
                ),
              ),
              for (final item in desk.recent.take(5))
                ListTile(
                  dense: true,
                  leading: const Icon(Icons.memory_rounded, size: 18),
                  title: Text(item.title.isEmpty ? item.key : item.title),
                  subtitle: Text(
                    '${item.rows} 项 · 已复制到应用内',
                    style: const TextStyle(fontSize: 12),
                  ),
                  onTap: () {
                    Navigator.of(sheet).pop();
                    _openRecent(item);
                  },
                ),
            ],
            const SizedBox(height: 8),
          ],
        ),
      ),
    );
  }

  Future<void> _importFromFile() async {
    if (_importing) return;
    setState(() => _importing = true);
    try {
      final path = await pickWeldHtml();
      if (path == null) return;
      await _open(path);
    } catch (error) {
      _snack('打开文件选择器失败：$error');
    } finally {
      if (mounted) setState(() => _importing = false);
    }
  }

  Future<void> _importFromPc() async {
    final api = _app?.api;
    if (api == null) {
      _snack('还没配对电脑：先在「设置」里配对，再用这条路径。');
      return;
    }
    if (_importing) return;
    setState(() {
      _importing = true;
      _fetchStage = null;
      _fetchReceived = 0;
      _fetchTotal = null;
    });
    try {
      final exports = await listPcExports(api);
      if (!mounted) return;
      if (exports.isEmpty) {
        _snack('电脑上没有可用的导出文件。');
        return;
      }
      final picked = await showModalBottomSheet<WeldRemoteExport>(
        context: context,
        showDragHandle: true,
        backgroundColor: AppColors.card,
        builder: (sheet) => SafeArea(
          child: ListView(
            shrinkWrap: true,
            children: [
              for (final item in exports)
                ListTile(
                  dense: true,
                  title: Text(item.name, style: const TextStyle(fontSize: 13)),
                  subtitle: Text(
                    formatBytes(item.size),
                    style: const TextStyle(fontSize: 12),
                  ),
                  onTap: () => Navigator.of(sheet).pop(item),
                ),
            ],
          ),
        ),
      );
      if (picked == null || !mounted) return;
      setState(() {
        _fetchStage = '下载';
        _fetchReceived = 0;
        _fetchTotal = picked.size > 0 ? picked.size : null;
      });
      final dir = await getApplicationSupportDirectory();
      final target = File(
        p.join(dir.path, 'weld', weldDownloadFileName(picked.name)),
      );
      await downloadPcExport(
        api,
        picked.name,
        target,
        expectedSize: picked.size,
        onProgress: (progress) {
          if (!mounted) return;
          setState(() {
            _fetchReceived = progress.received;
            if (progress.total != null) _fetchTotal = progress.total;
          });
        },
      );
      if (!mounted) return;
      setState(() => _fetchStage = '解析');
      await _open(target.path);
    } on WeldStageError catch (problem) {
      _snack(problem.userMessage);
    } catch (problem) {
      _snack('取文件失败：$problem');
    } finally {
      if (mounted) {
        setState(() {
          _importing = false;
          _fetchStage = null;
        });
      }
    }
  }

  Future<void> _openRecent(WeldRecentBoard item) async {
    final ok = await _desk?.openRecent(item) ?? false;
    if (!mounted) return;
    if (!ok) _snack(_desk?.error ?? '打开失败：未知原因');
  }

  Future<void> _open(String path) async {
    final desk = _desk;
    if (desk == null) return;
    final previousPath = desk.htmlPath;
    final ok = await desk.openHtml(path);
    if (!mounted) return;
    if (!ok) {
      _snack(desk.error ?? '打开失败：未知原因');
      return;
    }
    final changed = previousPath != desk.htmlPath;
    setState(() {
      _selectedToken = null;
      if (changed) {
        _mode3d = false;
        _boardReady = false;
        _boardFull = false;
        _listFull = false;
      }
    });
    if ((desk.loadNote ?? '').isNotEmpty) _snack(desk.loadNote!);
  }

  // ---------------- 勾选 ----------------

  WeldSlot? _slotFor(WeldRowMatch item) {
    final picked = _desk?.pickedFor(item.row.token);
    if (picked != null) {
      for (final slot in item.slots) {
        if (slot.boxUid == picked.boxUid &&
            slot.row == picked.row &&
            slot.col == picked.col) {
          return slot;
        }
      }
    }
    return item.slots.isEmpty ? null : item.slots.first;
  }

  Future<void> _toggle(WeldRowMatch item, bool checked) async {
    final desk = _desk;
    if (desk == null) return;
    final slot = _slotFor(item);
    String message;
    try {
      message = await desk.toggle(item, slot: slot, checked: checked);
    } catch (error) {
      if (mounted) _snack('改库存失败：$error');
      return;
    }
    if (!mounted) return;
    if (message.isNotEmpty) _snack(message);
    await _boardKey.currentState?.setWelded(item.row.refs, checked);
  }

  Future<void> _startNextBoard() async {
    final desk = _desk;
    if (desk == null) return;
    final rows = desk.rows.where(desk.isDone).toList();
    if (rows.isEmpty) {
      _snack('还没有勾选任何一行。');
      return;
    }
    final answer = await showDialog<bool>(
      context: context,
      builder: (dialog) => AlertDialog(
        title: const Text('开始下一块板'),
        content: const Text(
          '将清空本板所有勾选记录；已扣减的库存保留（视为已用掉）。\n'
          '要退回库存，请先取消勾选，或在「变动记录」里撤销。',
        ),
        actions: [
          TextButton(
            onPressed: () => Navigator.of(dialog).pop(false),
            child: const Text('取消'),
          ),
          FilledButton(
            onPressed: () => Navigator.of(dialog).pop(true),
            child: const Text('清空勾选'),
          ),
        ],
      ),
    );
    if (answer != true) return;
    final refs = [for (final item in rows) item.row.refs];
    final used = await desk.startNextBoard();
    for (final list in refs) {
      await _boardKey.currentState?.setWelded(list, false);
    }
    if (!mounted) return;
    _snack('已为下一块板做好准备（库存保持已扣 ${formatQtyNumber(used)} 件）');
  }

  void _snack(String text) {
    if (!mounted || text.isEmpty) return;
    ScaffoldMessenger.of(context)
      ..hideCurrentSnackBar()
      ..showSnackBar(SnackBar(content: Text(text)));
  }

  // ---------------- 板图联动 ----------------

  Future<void> _focusBoard(WeldRowMatch item) async {
    setState(() => _selectedToken = item.row.token);
    final board = _boardKey.currentState;
    if (board == null) return;
    final ok = await board.focusRefs(item.row.refs);
    if (!mounted) return;
    if (!ok) _snack('板图里还没出现这一行（页面可能还在加载）。');
  }

  void _onBoardRowTapped(List<String> refs) {
    if (refs.isEmpty) return;
    final wanted = {for (final ref in refs) ref.toUpperCase()};
    WeldRowMatch? hit;
    for (final item in _desk?.rows ?? const <WeldRowMatch>[]) {
      if (item.row.refs.any(wanted.contains)) {
        hit = item;
        break;
      }
    }
    if (hit == null) return;
    final token = hit.row.token;
    setState(() => _selectedToken = token);
    _scrollToToken(token);
  }

  void _scrollToToken(String token) {
    if (!_scroll.hasClients) return;
    final entries = _entries;
    var offset = 0.0;
    for (final entry in entries) {
      if (!entry.isHeader && entry.row!.row.token == token) break;
      offset += entry.isHeader ? _headerExtent : _rowExtent;
    }
    final max = _scroll.position.maxScrollExtent;
    _scroll.animateTo(
      offset.clamp(0.0, max),
      duration: const Duration(milliseconds: 220),
      curve: Curves.easeOut,
    );
  }

  Future<void> _switchMode(bool to3d) async {
    final board = _boardKey.currentState;
    if (board == null) {
      _snack('板图还没准备好。');
      return;
    }
    final ok = await board.clickMode(to3d ? '3D' : '简图');
    if (!mounted) return;
    if (!ok) {
      _snack('页面里的「${to3d ? '3D' : '简图'}」按钮还没出现，稍后再试。');
      return;
    }
    setState(() => _mode3d = to3d);
    if (!to3d) return;
    // 3D 要建 WebGL 上下文；3 秒还没 canvas 就当失败，退回简图
    await Future.delayed(const Duration(seconds: 3));
    if (!mounted) return;
    final drawn = await board.hasCanvas();
    if (!mounted) return;
    if (!drawn) {
      setState(() => _mode3d = false);
      await board.clickMode('简图');
      if (mounted) _snack('3D 没有画出来（可能是 WebGL 不可用），已回到简图。');
    }
  }

  Future<void> _applyWeldedToBoard() async {
    final desk = _desk;
    if (desk == null || !_boardReady) return;
    // 页面表格是异步渲染的：点早了会找不到行，隔一会儿再补几次
    for (var attempt = 0; attempt < 4; attempt++) {
      var missed = 0;
      for (final item in desk.rows) {
        if (!desk.isDone(item)) continue;
        final ok =
            await _boardKey.currentState?.setWelded(item.row.refs, true) ??
            false;
        if (!ok) missed++;
      }
      if (missed == 0) return;
      await Future.delayed(const Duration(milliseconds: 1200));
      if (!mounted || !_boardReady) return;
    }
  }

  // ---------------- 清单 ----------------

  List<WeldRowMatch> get _filtered {
    final desk = _desk;
    if (desk == null) return const [];
    return filterWeldRows(
      desk.rows,
      query: _search.text,
      filter: _filter,
      layer: _layer,
      sort: _sort,
      isDone: desk.isDone,
    );
  }

  List<WeldListEntry> get _entries =>
      buildWeldListEntries(_filtered, sort: _sort, collapsedRanks: _collapsed);

  Future<void> _openSlotSpot(WeldSlot slot) async {
    final db = _app?.database;
    if (db == null) return;
    final box = await db.box(slot.boxUid);
    if (!mounted) return;
    if (box == null) {
      _snack('这个盒子已经不在本地库里了。');
      return;
    }
    await Navigator.of(context).push(
      MaterialPageRoute<void>(
        builder: (_) => BoxGridPage(
          box: box,
          highlightRow: slot.row,
          highlightCol: slot.col,
        ),
      ),
    );
  }

  Future<void> _chooseSlot(WeldRowMatch item) async {
    final desk = _desk;
    if (desk == null) return;
    final picked = desk.pickedFor(item.row.token);
    await showModalBottomSheet<void>(
      context: context,
      showDragHandle: true,
      backgroundColor: AppColors.card,
      builder: (sheet) => SafeArea(
        child: ListView(
          shrinkWrap: true,
          children: [
            ListTile(
              dense: true,
              title: Text(
                item.matched ? '这一行去哪拿料' : '候选库位（仅供参考）',
                style: const TextStyle(
                  fontSize: 13,
                  fontWeight: FontWeight.w700,
                ),
              ),
              subtitle: Text(
                item.matched ? '只改去哪拿料，不动库存；勾选「已焊接」才扣' : '名字像不代表同一颗料，点一下才认这个库位',
                style: const TextStyle(fontSize: 12),
              ),
            ),
            for (final slot in item.slots)
              ListTile(
                dense: true,
                leading: Icon(
                  picked != null &&
                          picked.boxUid == slot.boxUid &&
                          picked.row == slot.row &&
                          picked.col == slot.col
                      ? Icons.radio_button_checked_rounded
                      : Icons.radio_button_unchecked_rounded,
                  size: 18,
                  color: AppColors.accent,
                ),
                title: Text(
                  slot.locationText,
                  style: const TextStyle(fontSize: 13),
                ),
                subtitle: Text(
                  '${slot.pn} ${slot.spec}'
                  '${slot.qty == null ? ' · 数量未知' : ' · ×${formatQty(slot.qty)}'}',
                  style: const TextStyle(fontSize: 12),
                ),
                onTap: () {
                  Navigator.of(sheet).pop();
                  desk.chooseSlot(item, slot);
                },
              ),
            for (final suggestion in item.suggestions)
              ListTile(
                dense: true,
                leading: const Icon(
                  Icons.help_outline_rounded,
                  size: 18,
                  color: AppColors.warn,
                ),
                title: Text(
                  '${suggestion.slot.locationText} · ${suggestion.slot.pn}',
                  style: const TextStyle(fontSize: 13),
                ),
                subtitle: Text(
                  '${suggestion.why}'
                  '${suggestion.slot.qty == null ? '' : ' · ×${formatQty(suggestion.slot.qty)}'}',
                  style: const TextStyle(fontSize: 12),
                ),
                onTap: () {
                  Navigator.of(sheet).pop();
                  desk.chooseSlot(item, suggestion.slot);
                },
              ),
            if (item.slots.isEmpty && item.suggestions.isEmpty)
              const ListTile(
                dense: true,
                title: Text(
                  '库存里没有相近的料',
                  style: TextStyle(fontSize: 13, color: AppColors.muted),
                ),
              ),
          ],
        ),
      ),
    );
  }

  // ---------------- 界面 ----------------

  @override
  Widget build(BuildContext context) {
    final desk = _desk;
    if (desk == null) {
      return const Padding(
        padding: EdgeInsets.all(20),
        child: EmptyHint(text: '本地数据还没准备好，稍候再试。'),
      );
    }
    return Column(
      crossAxisAlignment: CrossAxisAlignment.stretch,
      children: [
        Padding(
          padding: const EdgeInsets.fromLTRB(16, 0, 16, 8),
          child: _SummaryCard(
            desk: desk,
            onImport: _openImportMenu,
            onNextBoard: _startNextBoard,
            onHelp: _showHelp,
          ),
        ),
        if (_importing && _fetchStage != null)
          Padding(
            padding: const EdgeInsets.fromLTRB(16, 0, 16, 8),
            child: _fetchBanner(),
          ),
        if (desk.board == null)
          Expanded(child: _emptyState(desk))
        else ...[
          Padding(
            padding: const EdgeInsets.fromLTRB(16, 0, 16, 6),
            child: _controls(desk),
          ),
          Expanded(child: _body(desk)),
        ],
      ],
    );
  }

  /// 从电脑取文件时的进度条：阶段 + `8.3 / 19.2 MB · 43%`。
  Widget _fetchBanner() {
    final total = _fetchTotal;
    final fraction = total != null && total > 0
        ? (_fetchReceived / total).clamp(0.0, 1.0)
        : null;
    final text = total != null && total > 0
        ? '${sizeText(_fetchReceived)} / ${sizeText(total)}'
            ' · ${((fraction ?? 0) * 100).round()}%'
        : '已收 ${sizeText(_fetchReceived)}';
    return SectionCard(
      padding: const EdgeInsets.fromLTRB(14, 10, 14, 10),
      child: Column(
        crossAxisAlignment: CrossAxisAlignment.start,
        children: [
          Row(
            children: [
              const Icon(
                Icons.downloading_rounded,
                size: 16,
                color: AppColors.accent,
              ),
              const SizedBox(width: 6),
              Text(
                '${_fetchStage ?? '准备'}中…',
                style: const TextStyle(
                  fontSize: 13,
                  fontWeight: FontWeight.w600,
                  color: AppColors.text,
                ),
              ),
              const Spacer(),
              Text(
                text,
                style: const TextStyle(
                  fontSize: 12,
                  color: AppColors.muted,
                ),
              ),
            ],
          ),
          const SizedBox(height: 8),
          ClipRRect(
            borderRadius: BorderRadius.circular(3),
            child: LinearProgressIndicator(
              // 下载按字节有进度；解析说不清百分比，就让它自己转
              value: _fetchStage == '下载' ? fraction : null,
              minHeight: 5,
              backgroundColor: AppColors.lineSoft,
              color: AppColors.accent,
            ),
          ),
        ],
      ),
    );
  }

  Widget _emptyState(WeldDesk desk) {
    return ListView(
      padding: const EdgeInsets.fromLTRB(16, 4, 16, 20),
      children: [
        const SizedBox(height: 24),
        const Icon(Icons.view_in_ar_outlined, size: 46, color: AppColors.muted),
        const SizedBox(height: 12),
        const Center(
          child: Text(
            '还没有导入板子',
            style: TextStyle(
              fontSize: 15,
              fontWeight: FontWeight.w700,
              color: AppColors.text,
            ),
          ),
        ),
        const SizedBox(height: 6),
        const Center(
          child: Text(
            '导入立创「焊接辅助工具 → 导出 → 离线 Html」的文件，\n'
            '就能看板图（3D / 简图）并对着清单焊接。',
            textAlign: TextAlign.center,
            style: TextStyle(
              fontSize: 12.5,
              color: AppColors.muted,
              height: 1.5,
            ),
          ),
        ),
        const SizedBox(height: 16),
        FilledButton.icon(
          onPressed: _openImportMenu,
          icon: const Icon(Icons.file_open_outlined, size: 18),
          label: const Text('导入 HTML'),
        ),
        if (desk.recent.isNotEmpty) ...[
          const SizedBox(height: 18),
          const Text(
            '最近打开的板子',
            style: TextStyle(fontSize: 12.5, color: AppColors.muted),
          ),
          const SizedBox(height: 6),
          for (final item in desk.recent.take(4))
            Card(
              margin: const EdgeInsets.only(bottom: 8),
              color: AppColors.card,
              surfaceTintColor: Colors.transparent,
              shape: RoundedRectangleBorder(
                borderRadius: BorderRadius.circular(kRadius),
                side: const BorderSide(color: AppColors.line),
              ),
              child: ListTile(
                leading: const Icon(Icons.memory_rounded, size: 20),
                title: Text(
                  item.title.isEmpty ? item.key : item.title,
                  style: const TextStyle(fontSize: 13.5),
                ),
                subtitle: Text(
                  '${item.rows} 项',
                  style: const TextStyle(fontSize: 12),
                ),
                trailing: const Icon(Icons.chevron_right_rounded, size: 18),
                onTap: () => _openRecent(item),
              ),
            ),
        ],
      ],
    );
  }

  Widget _controls(WeldDesk desk) {
    final matched = desk.rows.where((item) => item.matched).length;
    return Column(
      crossAxisAlignment: CrossAxisAlignment.start,
      children: [
        TextField(
          controller: _search,
          onChanged: (_) => setState(() {}),
          textInputAction: TextInputAction.search,
          style: const TextStyle(fontSize: 13.5),
          decoration: InputDecoration(
            isDense: true,
            hintText: '搜索位号 / 参数 / 型号 / 封装',
            prefixIcon: const Icon(
              Icons.search_rounded,
              size: 18,
              color: AppColors.muted,
            ),
            suffixIcon: _search.text.isEmpty
                ? null
                : IconButton(
                    icon: const Icon(Icons.close_rounded, size: 16),
                    onPressed: () {
                      _search.clear();
                      setState(() {});
                    },
                  ),
          ),
        ),
        const SizedBox(height: 6),
        SizedBox(
          height: 32,
          child: ListView(
            scrollDirection: Axis.horizontal,
            children: [
              for (final sort in WeldSort.values) ...[
                _Chip(
                  label: sort.label,
                  icon: sort == WeldSort.recommended
                      ? Icons.sort_rounded
                      : Icons.tag_rounded,
                  selected: _sort == sort,
                  onTap: () => setState(() => _sort = sort),
                ),
                const SizedBox(width: 6),
              ],
              const _MiniDivider(),
              for (final filter in WeldFilter.values) ...[
                _Chip(
                  label: filter.label,
                  selected: _filter == filter,
                  onTap: () => setState(() => _filter = filter),
                ),
                const SizedBox(width: 6),
              ],
              const _MiniDivider(),
              for (final layer in WeldLayer.values) ...[
                _Chip(
                  label: layer.label,
                  selected: _layer == layer,
                  onTap: () => setState(() => _layer = layer),
                ),
                const SizedBox(width: 6),
              ],
            ],
          ),
        ),
        const SizedBox(height: 4),
        Row(
          children: [
            Expanded(
              child: Text(
                '${weldSortHint(_sort)}'
                ' · 匹配 $matched / ${desk.rows.length}'
                '${_filtered.length != desk.rows.length ? ' · 当前 ${_filtered.length} 项' : ''}',
                style: const TextStyle(
                  fontSize: 11.5,
                  color: AppColors.placeholder,
                ),
              ),
            ),
          ],
        ),
      ],
    );
  }

  Widget _body(WeldDesk desk) {
    return LayoutBuilder(
      builder: (context, constraints) {
        final height = constraints.maxHeight;
        final showBoard = !_listFull;
        final showList = !_boardFull;
        final boardHeight = showBoard && showList
            ? (height - 24) * _split
            : height;
        return Column(
          children: [
            if (showBoard)
              SizedBox(
                height: boardHeight.clamp(80.0, height).toDouble(),
                child: _boardArea(desk),
              ),
            if (showBoard && showList) _splitter(height),
            if (showList) Expanded(child: _list(desk)),
          ],
        );
      },
    );
  }

  Widget _boardArea(WeldDesk desk) {
    final path = desk.htmlPath;
    final builder = widget.boardBuilder;
    return Container(
      margin: const EdgeInsets.symmetric(horizontal: 12),
      decoration: BoxDecoration(
        color: const Color(0xFF10151F),
        borderRadius: BorderRadius.circular(kRadius),
      ),
      clipBehavior: Clip.antiAlias,
      child: Column(
        children: [
          Container(
            height: 34,
            padding: const EdgeInsets.symmetric(horizontal: 8),
            color: const Color(0xFF171E2A),
            child: Row(
              children: [
                const Icon(
                  Icons.view_in_ar_rounded,
                  size: 15,
                  color: Colors.white54,
                ),
                const SizedBox(width: 6),
                const Expanded(
                  child: Text(
                    '板图（页面自带的 3D / 简图）',
                    style: TextStyle(fontSize: 11.5, color: Colors.white54),
                    overflow: TextOverflow.ellipsis,
                  ),
                ),
                _BoardButton(
                  label: _mode3d ? '简图' : '3D',
                  onTap: () => _switchMode(!_mode3d),
                ),
                const SizedBox(width: 4),
                _BoardButton(
                  icon: Icons.refresh_rounded,
                  tooltip: '重新加载板图',
                  onTap: () {
                    _boardReady = false;
                    _mode3d = false;
                    _boardKey.currentState?.reload();
                  },
                ),
                const SizedBox(width: 4),
                _BoardButton(
                  icon: _boardFull
                      ? Icons.fullscreen_exit_rounded
                      : Icons.fullscreen_rounded,
                  onTap: () => setState(() {
                    _boardFull = !_boardFull;
                    _listFull = false;
                  }),
                ),
                const SizedBox(width: 4),
                _BoardButton(
                  icon: _listFull
                      ? Icons.view_agenda_rounded
                      : Icons.view_agenda_outlined,
                  onTap: () => setState(() {
                    _listFull = !_listFull;
                    _boardFull = false;
                  }),
                ),
              ],
            ),
          ),
          Expanded(
            child: path == null
                ? const Center(
                    child: Text(
                      '没有 HTML 文件',
                      style: TextStyle(color: Colors.white38, fontSize: 12),
                    ),
                  )
                : builder != null
                ? builder(context, path, _onBoardRowTapped)
                : WeldBoardView(
                    key: _boardKey,
                    htmlPath: path,
                    onRowTapped: _onBoardRowTapped,
                    onReady: () {
                      _boardReady = true;
                      _applyWeldedToBoard();
                    },
                  ),
          ),
        ],
      ),
    );
  }

  Widget _splitter(double height) {
    return GestureDetector(
      behavior: HitTestBehavior.opaque,
      onVerticalDragUpdate: (details) {
        if (height <= 0) return;
        setState(() {
          _split = (_split + details.delta.dy / height)
              .clamp(0.15, 0.85)
              .toDouble();
        });
      },
      onVerticalDragEnd: (_) => _saveSplit(),
      child: SizedBox(
        height: 24,
        child: Center(
          child: Container(
            width: 46,
            height: 4,
            decoration: BoxDecoration(
              color: AppColors.line,
              borderRadius: BorderRadius.circular(2),
            ),
          ),
        ),
      ),
    );
  }

  Future<void> _saveSplit() async {
    await _app?.database?.setMetaValue(_splitKey, _split.toString());
  }

  Widget _list(WeldDesk desk) {
    final entries = _entries;
    if (entries.isEmpty) {
      return const Padding(
        padding: EdgeInsets.all(24),
        child: EmptyHint(text: '没有符合条件的行。'),
      );
    }
    return ListView.builder(
      controller: _scroll,
      padding: const EdgeInsets.fromLTRB(12, 0, 12, 20),
      itemCount: entries.length,
      itemBuilder: (context, index) {
        final entry = entries[index];
        if (entry.isHeader) {
          final rank = entry.rank!;
          final collapsed = _collapsed.contains(rank);
          return InkWell(
            onTap: () => setState(() {
              if (collapsed) {
                _collapsed.remove(rank);
              } else {
                _collapsed.add(rank);
              }
            }),
            child: Container(
              height: _headerExtent,
              padding: const EdgeInsets.symmetric(horizontal: 4),
              alignment: Alignment.centerLeft,
              child: Row(
                children: [
                  Icon(
                    collapsed
                        ? Icons.chevron_right_rounded
                        : Icons.expand_more_rounded,
                    size: 16,
                    color: AppColors.muted,
                  ),
                  const SizedBox(width: 2),
                  Text(
                    entry.title,
                    style: const TextStyle(
                      fontSize: 12,
                      fontWeight: FontWeight.w700,
                      color: AppColors.muted,
                    ),
                  ),
                ],
              ),
            ),
          );
        }
        final item = entry.row!;
        return _WeldRowTile(
          key: ValueKey('weld-${item.row.token}'),
          item: item,
          desk: desk,
          selected: _selectedToken == item.row.token,
          onToggle: (value) => _toggle(item, value),
          onTap: () => _focusBoard(item),
          onOpenSlot: _openSlotSpot,
          onChoose: () => _chooseSlot(item),
        );
      },
    );
  }

  void _showHelp() {
    showDialog<void>(
      context: context,
      builder: (dialog) => AlertDialog(
        title: const Text('焊接辅助'),
        content: const SingleChildScrollView(
          child: Text(
            '· 清单是手机自己的，库位匹配/扣库存都在本地完成，离线可用；\n'
            '· 板图只是内嵌你导入的那份立创 HTML，不插列、不改样式、不改结构；\n'
            '· 勾选 = 已焊并从该库位扣这一行用量（库存可为负），取消恢复；\n'
            '· 没匹配上的行只有「已焊」标记，不扣库存；\n'
            '· 同一块板重开不会重复扣（恢复时校验数量），「开始下一块板」清空勾选、库存保持已扣；\n'
            '· 不做：PCB 走线图、往立创页面注入东西、焊接动画。',
            style: TextStyle(fontSize: 13, height: 1.55),
          ),
        ),
        actions: [
          TextButton(
            onPressed: () => Navigator.of(dialog).pop(),
            child: const Text('知道了'),
          ),
        ],
      ),
    );
  }
}

class _SummaryCard extends StatelessWidget {
  const _SummaryCard({
    required this.desk,
    required this.onImport,
    required this.onNextBoard,
    required this.onHelp,
  });

  final WeldDesk desk;
  final VoidCallback onImport;
  final VoidCallback onNextBoard;
  final VoidCallback onHelp;

  @override
  Widget build(BuildContext context) {
    final board = desk.board;
    final total = board?.total ?? 0;
    final done = desk.done;
    final matched = desk.rows.where((item) => item.matched).length;
    return SectionCard(
      padding: const EdgeInsets.fromLTRB(14, 12, 12, 12),
      child: Column(
        crossAxisAlignment: CrossAxisAlignment.start,
        children: [
          Row(
            children: [
              const Icon(
                Icons.handyman_rounded,
                size: 18,
                color: AppColors.accent,
              ),
              const SizedBox(width: 6),
              Expanded(
                child: Text(
                  board?.title ?? '焊接辅助',
                  maxLines: 1,
                  overflow: TextOverflow.ellipsis,
                  style: const TextStyle(
                    fontSize: 15.5,
                    fontWeight: FontWeight.w700,
                    color: AppColors.text,
                  ),
                ),
              ),
              IconButton(
                visualDensity: VisualDensity.compact,
                tooltip: '导入 / 换板',
                onPressed: onImport,
                icon: const Icon(Icons.file_open_outlined, size: 19),
              ),
              IconButton(
                visualDensity: VisualDensity.compact,
                tooltip: '说明',
                onPressed: onHelp,
                icon: const Icon(Icons.help_outline_rounded, size: 19),
              ),
            ],
          ),
          if (board == null)
            const Text(
              '导入立创离线 HTML 后，这里显示进度和库位。',
              style: TextStyle(fontSize: 12, color: AppColors.muted),
            )
          else ...[
            Row(
              children: [
                Text(
                  '已焊 $done / 总 $total',
                  style: const TextStyle(
                    fontSize: 13,
                    fontWeight: FontWeight.w600,
                    color: AppColors.text,
                  ),
                ),
                const Spacer(),
                TextButton(
                  onPressed: onNextBoard,
                  style: TextButton.styleFrom(
                    visualDensity: VisualDensity.compact,
                    padding: const EdgeInsets.symmetric(horizontal: 8),
                  ),
                  child: const Text('开始下一块板', style: TextStyle(fontSize: 12)),
                ),
              ],
            ),
            Text(
              '已匹配 $matched / 未匹配 ${desk.rows.length - matched}',
              style: const TextStyle(fontSize: 12, color: AppColors.muted),
            ),
            const SizedBox(height: 6),
            ClipRRect(
              borderRadius: BorderRadius.circular(3),
              child: LinearProgressIndicator(
                value: total == 0 ? 0 : done / total,
                minHeight: 5,
                backgroundColor: AppColors.lineSoft,
                color: AppColors.accent,
              ),
            ),
            if ((desk.loadNote ?? '').isNotEmpty) ...[
              const SizedBox(height: 6),
              Text(
                desk.loadNote!,
                style: const TextStyle(fontSize: 11.5, color: AppColors.ok),
              ),
            ],
          ],
        ],
      ),
    );
  }
}

class _WeldRowTile extends StatelessWidget {
  const _WeldRowTile({
    super.key,
    required this.item,
    required this.desk,
    required this.selected,
    required this.onToggle,
    required this.onTap,
    required this.onOpenSlot,
    required this.onChoose,
  });

  final WeldRowMatch item;
  final WeldDesk desk;
  final bool selected;
  final ValueChanged<bool> onToggle;
  final VoidCallback onTap;
  final Future<void> Function(WeldSlot slot) onOpenSlot;
  final VoidCallback onChoose;

  @override
  Widget build(BuildContext context) {
    final row = item.row;
    final done = desk.isDone(item);
    final picked = desk.pickedFor(row.token);
    WeldSlot? pickedSlot;
    if (picked != null) {
      for (final slot in item.slots) {
        if (slot.boxUid == picked.boxUid &&
            slot.row == picked.row &&
            slot.col == picked.col) {
          pickedSlot = slot;
          break;
        }
      }
    }
    final slot = pickedSlot ?? (item.slots.isEmpty ? null : item.slots.first);
    return Container(
      height: _WeldPageState._rowExtent,
      margin: const EdgeInsets.only(bottom: 6),
      decoration: BoxDecoration(
        color: selected ? AppColors.accentSoft : AppColors.card,
        borderRadius: BorderRadius.circular(kRadius),
        border: Border.all(
          color: selected ? AppColors.accentLine : AppColors.line,
        ),
      ),
      child: Row(
        crossAxisAlignment: CrossAxisAlignment.stretch,
        children: [
          SizedBox(
            width: 42,
            child: Center(
              child: Checkbox(
                value: done,
                onChanged: (value) => onToggle(value ?? false),
                visualDensity: VisualDensity.compact,
                materialTapTargetSize: MaterialTapTargetSize.shrinkWrap,
              ),
            ),
          ),
          Expanded(
            child: InkWell(
              onTap: onTap,
              borderRadius: BorderRadius.circular(kRadiusSmall),
              child: Padding(
                padding: const EdgeInsets.fromLTRB(0, 7, 8, 6),
                child: Column(
                  crossAxisAlignment: CrossAxisAlignment.start,
                  mainAxisAlignment: MainAxisAlignment.center,
                  children: [
                    Row(
                      children: [
                        Expanded(
                          child: Text(
                            row.refs.isEmpty ? '（无位号）' : row.refs.join(' '),
                            maxLines: 1,
                            overflow: TextOverflow.ellipsis,
                            style: TextStyle(
                              fontSize: 13,
                              fontWeight: FontWeight.w700,
                              color: done ? AppColors.muted : AppColors.text,
                              decoration: done
                                  ? TextDecoration.lineThrough
                                  : null,
                            ),
                          ),
                        ),
                        Text(
                          '×${row.need}',
                          style: const TextStyle(
                            fontSize: 11.5,
                            color: AppColors.muted,
                          ),
                        ),
                      ],
                    ),
                    const SizedBox(height: 2),
                    Text(
                      [
                        if (row.value.isNotEmpty) row.value,
                        if (row.footprint.isNotEmpty) row.footprint,
                        if (row.model.isNotEmpty) row.model,
                      ].join(' · '),
                      maxLines: 1,
                      overflow: TextOverflow.ellipsis,
                      style: const TextStyle(
                        fontSize: 11.5,
                        color: AppColors.muted,
                      ),
                    ),
                    const SizedBox(height: 3),
                    Row(
                      children: [
                        if (item.matched && slot != null) ...[
                          Flexible(
                            child: InkWell(
                              onTap: () => onOpenSlot(slot),
                              child: Text(
                                slot.locationText,
                                maxLines: 1,
                                overflow: TextOverflow.ellipsis,
                                style: TextStyle(
                                  fontSize: 12,
                                  fontWeight: FontWeight.w600,
                                  color: done
                                      ? AppColors.muted
                                      : AppColors.accent,
                                  decoration: TextDecoration.underline,
                                  decorationStyle: TextDecorationStyle.dotted,
                                ),
                              ),
                            ),
                          ),
                          if (item.slots.length > 1)
                            IconButton(
                              visualDensity: VisualDensity.compact,
                              constraints: const BoxConstraints(
                                minWidth: 26,
                                minHeight: 26,
                              ),
                              padding: EdgeInsets.zero,
                              tooltip: '换库位（${item.slots.length} 个）',
                              onPressed: onChoose,
                              icon: const Icon(
                                Icons.swap_horiz_rounded,
                                size: 17,
                                color: AppColors.muted,
                              ),
                            ),
                        ] else if (item.suggestions.isNotEmpty)
                          TextButton(
                            onPressed: onChoose,
                            style: TextButton.styleFrom(
                              visualDensity: VisualDensity.compact,
                              padding: const EdgeInsets.symmetric(
                                horizontal: 4,
                              ),
                              minimumSize: const Size(0, 24),
                            ),
                            child: Text(
                              '候选 ${item.suggestions.length} 个',
                              style: const TextStyle(fontSize: 12),
                            ),
                          )
                        else
                          const Text(
                            '无库位',
                            style: TextStyle(
                              fontSize: 12,
                              color: AppColors.placeholder,
                            ),
                          ),
                        const Spacer(),
                        if (item.manual)
                          const TagChip(
                            '手动',
                            color: AppColors.warn,
                            background: AppColors.warnBg,
                          ),
                      ],
                    ),
                  ],
                ),
              ),
            ),
          ),
        ],
      ),
    );
  }
}

class _Chip extends StatelessWidget {
  const _Chip({
    required this.label,
    required this.selected,
    required this.onTap,
    this.icon,
  });

  final String label;
  final bool selected;
  final VoidCallback onTap;
  final IconData? icon;

  @override
  Widget build(BuildContext context) {
    return InkWell(
      onTap: onTap,
      borderRadius: BorderRadius.circular(kRadiusSmall),
      child: Container(
        padding: const EdgeInsets.symmetric(horizontal: 9, vertical: 5),
        decoration: BoxDecoration(
          color: selected ? AppColors.accentSoft : AppColors.card,
          borderRadius: BorderRadius.circular(kRadiusSmall),
          border: Border.all(
            color: selected ? AppColors.accentLine : AppColors.line,
          ),
        ),
        child: Row(
          mainAxisSize: MainAxisSize.min,
          children: [
            if (icon != null) ...[
              Icon(
                icon,
                size: 13,
                color: selected ? AppColors.accent : AppColors.muted,
              ),
              const SizedBox(width: 3),
            ],
            Text(
              label,
              style: TextStyle(
                fontSize: 12,
                fontWeight: selected ? FontWeight.w600 : FontWeight.w500,
                color: selected ? AppColors.accent : AppColors.muted,
              ),
            ),
          ],
        ),
      ),
    );
  }
}

class _MiniDivider extends StatelessWidget {
  const _MiniDivider();

  @override
  Widget build(BuildContext context) => Container(
    width: 1,
    height: 18,
    margin: const EdgeInsets.symmetric(horizontal: 6),
    color: AppColors.line,
  );
}

class _BoardButton extends StatelessWidget {
  const _BoardButton({
    this.label,
    this.icon,
    this.tooltip,
    required this.onTap,
  });

  final String? label;
  final IconData? icon;
  final String? tooltip;
  final VoidCallback onTap;

  @override
  Widget build(BuildContext context) {
    final button = InkWell(
      onTap: onTap,
      borderRadius: BorderRadius.circular(6),
      child: Container(
        padding: const EdgeInsets.symmetric(horizontal: 7, vertical: 4),
        decoration: BoxDecoration(
          color: Colors.white10,
          borderRadius: BorderRadius.circular(6),
        ),
        child: icon != null
            ? Icon(icon, size: 15, color: Colors.white70)
            : Text(
                label ?? '',
                style: const TextStyle(fontSize: 11.5, color: Colors.white70),
              ),
      ),
    );
    if (tooltip == null) return button;
    return Tooltip(message: tooltip!, child: button);
  }
}
