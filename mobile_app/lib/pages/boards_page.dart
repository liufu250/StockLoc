import 'dart:convert';

import 'package:flutter/material.dart';

import '../session.dart';
import '../theme.dart';
import '../widgets.dart';

/// 板子库：电脑/手机上焊过、导过的每份 BOM 都会出现在这里。
///
/// 数据来自本地库 `boards` 表（坚果云同步会把它跟电脑对齐），所以**离线也能看**；
/// 板图只有哈希，字节按内容寻址从 WebDAV 取（取不到就显示纯 BOM，不影响看板）。
class BoardsPage extends StatefulWidget {
  const BoardsPage({super.key});

  @override
  State<BoardsPage> createState() => _BoardsPageState();
}

class _BoardsPageState extends State<BoardsPage> {
  List<Map<String, Object?>> _boards = const [];
  bool _loading = true;
  String _query = '';
  String _kind = '';

  AppState? _app;
  bool _started = false;
  int _seenVersion = -1;

  @override
  void didChangeDependencies() {
    super.didChangeDependencies();
    if (_started) return;
    _started = true;
    _app = AppScope.read(context);
    _app!.addListener(_onAppChanged);
    _load();
  }

  void _onAppChanged() {
    final version = _app!.dataVersion;
    if (version == _seenVersion) return;
    _seenVersion = version;
    _load();
  }

  @override
  void dispose() {
    _app?.removeListener(_onAppChanged);
    super.dispose();
  }

  Future<void> _load() async {
    final db = _app?.database;
    if (db == null) {
      setState(() {
        _loading = false;
        _boards = const [];
      });
      return;
    }
    try {
      final rows = await db.boards(kind: _kind, search: _query);
      if (!mounted) return;
      setState(() {
        _boards = rows;
        _loading = false;
      });
    } catch (_) {
      if (!mounted) return;
      setState(() {
        _boards = const [];
        _loading = false;
      });
    }
  }

  Future<void> _refresh() async {
    final app = _app;
    if (app == null) return;
    await app.syncNow();
    await _load();
  }

  @override
  Widget build(BuildContext context) {
    final palette = ApplePalette.of(context);
    return Scaffold(
      appBar: AppBar(
        title: const Text('板子库'),
        backgroundColor: palette.background,
        surfaceTintColor: Colors.transparent,
      ),
      body: Column(
        children: [
          Padding(
            padding: const EdgeInsets.fromLTRB(14, 0, 14, 6),
            child: TextField(
              onChanged: (value) {
                _query = value;
                _load();
              },
              style: const TextStyle(fontSize: 14),
              decoration: const InputDecoration(
                hintText: '搜索名字 / 根件 / 来源',
                prefixIcon: Icon(Icons.search_rounded, size: 20),
              ),
            ),
          ),
          Padding(
            padding: const EdgeInsets.fromLTRB(14, 0, 14, 6),
            child: SegmentedButton<String>(
              segments: const [
                ButtonSegment(value: '', label: Text('全部')),
                ButtonSegment(value: 'weld', label: Text('焊接')),
                ButtonSegment(value: 'bom', label: Text('BOM')),
              ],
              selected: {_kind},
              showSelectedIcon: false,
              onSelectionChanged: (values) {
                setState(() => _kind = values.first);
                _load();
              },
            ),
          ),
          if (_loading)
            const LinearProgressIndicator(minHeight: 2),
          Expanded(
            child: RefreshIndicator(
              color: AppColors.accent,
              onRefresh: _refresh,
              child: _boards.isEmpty
                  ? ListView(
                      physics: const AlwaysScrollableScrollPhysics(),
                      children: const [
                        EmptyHint(
                          icon: Icons.memory_rounded,
                          text: '还没有板子。\n'
                              '电脑上导入 BOM、或焊接辅助读到板子时会自动存一份；'
                              '同步之后这里也能看到。',
                        ),
                      ],
                    )
                  : ListView.separated(
                      physics: const AlwaysScrollableScrollPhysics(),
                      padding: const EdgeInsets.fromLTRB(14, 4, 14, 20),
                      itemCount: _boards.length,
                      separatorBuilder: (_, _) => const SizedBox(height: 8),
                      itemBuilder: (context, index) {
                        final board = _boards[index];
                        return _BoardTile(
                          board: board,
                          onTap: () => Navigator.of(context).push(
                            MaterialPageRoute<void>(
                              builder: (_) => BoardDetailPage(board: board),
                            ),
                          ),
                        );
                      },
                    ),
            ),
          ),
        ],
      ),
    );
  }
}

class _BoardTile extends StatelessWidget {
  const _BoardTile({required this.board, required this.onTap});

  final Map<String, Object?> board;
  final VoidCallback onTap;

  @override
  Widget build(BuildContext context) {
    final palette = ApplePalette.of(context);
    final name = '${board['name'] ?? ''}';
    final created = '${board['created_at'] ?? ''}';
    final rows = board['row_count'] is num
        ? (board['row_count'] as num).toInt()
        : 0;
    final kind = '${board['kind'] ?? 'bom'}';
    final source = '${board['source'] ?? ''}';
    final hasImage = '${board['image_sha1'] ?? ''}'.isNotEmpty;
    return Material(
      color: palette.card,
      borderRadius: BorderRadius.circular(kRadius),
      child: InkWell(
        onTap: onTap,
        borderRadius: BorderRadius.circular(kRadius),
        child: Container(
          padding: const EdgeInsets.all(12),
          decoration: BoxDecoration(
            borderRadius: BorderRadius.circular(kRadius),
            border: Border.all(color: palette.separator),
          ),
          child: Column(
            crossAxisAlignment: CrossAxisAlignment.start,
            children: [
              Row(
                children: [
                  Icon(
                    kind == 'weld'
                        ? Icons.handyman_rounded
                        : Icons.account_tree_outlined,
                    size: 18,
                    color: kind == 'weld' ? palette.accent : palette.textSecondary,
                  ),
                  const SizedBox(width: 6),
                  Expanded(
                    child: Text(
                      name.isEmpty ? '未命名 BOM' : name,
                      maxLines: 1,
                      overflow: TextOverflow.ellipsis,
                      style: TextStyle(
                        fontSize: 14.5,
                        fontWeight: FontWeight.w600,
                        color: palette.text,
                      ),
                    ),
                  ),
                  if (hasImage)
                    Icon(
                      Icons.image_outlined,
                      size: 15,
                      color: palette.textTertiary,
                    ),
                ],
              ),
              const SizedBox(height: 4),
              Text(
                [
                  created,
                  '$rows 行',
                  kind == 'weld' ? '焊接' : 'BOM',
                  if (source.isNotEmpty) source,
                ].where((text) => text.isNotEmpty).join(' · '),
                maxLines: 1,
                overflow: TextOverflow.ellipsis,
                style: TextStyle(fontSize: 12, color: palette.textSecondary),
              ),
            ],
          ),
        ),
      ),
    );
  }
}

/// 一份板子的明细：BOM 行、位号、封装、用量。缺图时只显示清单。
class BoardDetailPage extends StatefulWidget {
  const BoardDetailPage({super.key, required this.board});

  final Map<String, Object?> board;

  @override
  State<BoardDetailPage> createState() => _BoardDetailPageState();
}

class _BoardDetailPageState extends State<BoardDetailPage> {
  List<Map<String, dynamic>> _rows = const [];
  bool _loading = true;
  String _query = '';

  AppState? _app;

  @override
  void didChangeDependencies() {
    super.didChangeDependencies();
    _app = AppScope.read(context);
    if (_loading) _load();
  }

  Future<void> _load() async {
    final db = _app?.database;
    final uid = '${widget.board['uid'] ?? ''}';
    if (db == null || uid.isEmpty) {
      setState(() => _loading = false);
      return;
    }
    final rows = await db.boardRows(uid);
    if (!mounted) return;
    setState(() {
      _rows = rows;
      _loading = false;
    });
  }

  @override
  Widget build(BuildContext context) {
    final palette = ApplePalette.of(context);
    final name = '${widget.board['name'] ?? ''}';
    final created = '${widget.board['created_at'] ?? ''}';
    final query = _query.trim().toLowerCase();
    final shown = query.isEmpty
        ? _rows
        : _rows.where((row) {
            final haystack = [
              row['refs'],
              row['value'],
              row['model'],
              row['footprint'],
              row['child'],
              row['name'],
            ].join(' ').toLowerCase();
            return haystack.contains(query);
          }).toList();
    return Scaffold(
      appBar: AppBar(
        title: Text(name.isEmpty ? '未命名 BOM' : name),
        backgroundColor: palette.background,
        surfaceTintColor: Colors.transparent,
      ),
      body: Column(
        children: [
          Padding(
            padding: const EdgeInsets.fromLTRB(14, 0, 14, 6),
            child: Column(
              crossAxisAlignment: CrossAxisAlignment.start,
              children: [
                Text(
                  created.isEmpty ? '${_rows.length} 行' : '$created · ${_rows.length} 行',
                  style: TextStyle(fontSize: 12, color: palette.textSecondary),
                ),
                const SizedBox(height: 6),
                TextField(
                  onChanged: (value) => setState(() => _query = value),
                  style: const TextStyle(fontSize: 14),
                  decoration: const InputDecoration(
                    hintText: '搜索位号 / 值 / 型号 / 封装',
                    prefixIcon: Icon(Icons.search_rounded, size: 20),
                  ),
                ),
              ],
            ),
          ),
          if (_loading) const LinearProgressIndicator(minHeight: 2),
          Expanded(
            child: shown.isEmpty
                ? ListView(
                    children: const [
                      EmptyHint(
                        icon: Icons.list_alt_rounded,
                        text: '这份档案没有可显示的行。\n'
                            '纯 BOM 档案只有父件/子件/用量，到电脑的「BOM 分析」里看齐套。',
                      ),
                    ],
                  )
                : ListView.separated(
                    padding: const EdgeInsets.fromLTRB(14, 4, 14, 20),
                    itemCount: shown.length,
                    separatorBuilder: (_, _) => const SizedBox(height: 6),
                    itemBuilder: (context, index) => _RowTile(row: shown[index]),
                  ),
          ),
        ],
      ),
    );
  }
}

class _RowTile extends StatelessWidget {
  const _RowTile({required this.row});

  final Map<String, dynamic> row;

  @override
  Widget build(BuildContext context) {
    final palette = ApplePalette.of(context);
    final refs = row['refs'] is List ? (row['refs'] as List).join(', ') : '';
    final value = '${row['value'] ?? ''}';
    final model = '${row['model'] ?? ''}';
    final footprint = '${row['footprint'] ?? ''}';
    final child = '${row['child'] ?? ''}';
    final qty = row['qty'] is num ? (row['qty'] as num) : null;
    final title = model.isNotEmpty ? model : (value.isNotEmpty ? value : child);
    final bits = [
      if (value.isNotEmpty && model.isNotEmpty) value,
      if (footprint.isNotEmpty) footprint,
      if (qty != null) '用量 ${_num(qty)}',
    ];
    return Container(
      padding: const EdgeInsets.fromLTRB(12, 9, 12, 9),
      decoration: BoxDecoration(
        color: palette.card,
        borderRadius: BorderRadius.circular(kRadius),
        border: Border.all(color: palette.separator),
      ),
      child: Column(
        crossAxisAlignment: CrossAxisAlignment.start,
        children: [
          Row(
            children: [
              Expanded(
                child: Text(
                  title.isEmpty ? '（没有型号）' : title,
                  maxLines: 1,
                  overflow: TextOverflow.ellipsis,
                  style: TextStyle(
                    fontSize: 14,
                    fontWeight: FontWeight.w600,
                    color: palette.text,
                  ),
                ),
              ),
              if (bits.isNotEmpty)
                Text(
                  bits.join(' · '),
                  style: TextStyle(fontSize: 12, color: palette.textSecondary),
                ),
            ],
          ),
          if (refs.isNotEmpty) ...[
            const SizedBox(height: 3),
            Text(
              refs,
              maxLines: 2,
              overflow: TextOverflow.ellipsis,
              style: TextStyle(fontSize: 12, color: palette.textTertiary),
            ),
          ],
        ],
      ),
    );
  }

  static String _num(num value) {
    if (value == value.roundToDouble()) return value.toStringAsFixed(0);
    return value.toString();
  }
}

/// 调试/导出用：把本地 boards 表转成 JSON 文本。
String boardJson(List<Map<String, Object?>> boards) => jsonEncode(boards);
