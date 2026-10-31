import 'dart:math' as math;

import 'package:flutter/material.dart';

import '../api.dart';
import '../models.dart';
import '../theme.dart';
import '../widgets.dart';
import 'slot_page.dart';

/// 库位图：`GET /api/boxes/{uid}/grid`（契约 §3.6）。
///
/// 格子里的 `label` 一律用服务端给的（分区盒子的「区-序号」不许客户端重算）。
class BoxGridPage extends StatefulWidget {
  const BoxGridPage({super.key, required this.box});

  final BoxSummary box;

  @override
  State<BoxGridPage> createState() => _BoxGridPageState();
}

class _BoxGridPageState extends State<BoxGridPage> {
  BoxGrid? _grid;
  bool _loading = true;
  String? _error;

  @override
  void initState() {
    super.initState();
    _load();
  }

  Future<void> _load() async {
    final api = AppScope.read(context).api;
    if (api == null) return;
    setState(() {
      _loading = _grid == null;
      _error = null;
    });
    try {
      final grid = await api.grid(widget.box.uid);
      if (!mounted) return;
      setState(() {
        _grid = grid;
        _loading = false;
      });
    } on ApiException catch (e) {
      if (!mounted) return;
      setState(() {
        _loading = false;
        _error = friendlyError(e);
      });
    }
  }

  @override
  Widget build(BuildContext context) {
    final box = widget.box;
    return Scaffold(
      appBar: AppBar(
        title: Text(box.name, maxLines: 1, overflow: TextOverflow.ellipsis),
        actions: [
          IconButton(
            tooltip: '刷新',
            onPressed: _load,
            icon: const Icon(Icons.refresh_rounded, size: 20),
          ),
        ],
      ),
      body: RefreshIndicator(
        color: AppColors.accent,
        onRefresh: _load,
        child: ListView(
          physics: const AlwaysScrollableScrollPhysics(),
          padding: const EdgeInsets.fromLTRB(14, 4, 14, 20),
          children: [
            SectionCard(
              child: Row(
                children: [
                  Expanded(
                    child: Column(
                      crossAxisAlignment: CrossAxisAlignment.start,
                      children: [
                        Text(
                          '${box.rows} 行 × ${box.cols} 列'
                          '${box.blocks > 1 ? ' · ${box.blocks} 个分区' : ''}',
                          style: const TextStyle(
                            fontSize: 13,
                            fontWeight: FontWeight.w600,
                            color: AppColors.text,
                          ),
                        ),
                        const SizedBox(height: 4),
                        Text(
                          '已放 ${box.filled} 格 · 空格 ${box.empty} 格'
                          '${box.note.isEmpty ? '' : ' · ${box.note}'}',
                          style: const TextStyle(
                              fontSize: 12, color: AppColors.muted),
                        ),
                      ],
                    ),
                  ),
                  if (box.filled > 0)
                    TagChip('${box.filled}',
                        color: AppColors.accent,
                        background: AppColors.accentSoft),
                ],
              ),
            ),
            const SizedBox(height: 10),
            if (_error != null) ErrorBar(message: _error!, onRetry: _load),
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
              )
            else if (_grid != null) ...[
              SectionCard(
                padding: const EdgeInsets.all(10),
                child: _GridBoard(
                  grid: _grid!,
                  box: box,
                  onTapCell: _openSlot,
                ),
              ),
              const SizedBox(height: 10),
              const Padding(
                padding: EdgeInsets.symmetric(horizontal: 4),
                child: Text(
                  '点格位看详情 · 蓝边格表示有料 · 竖线为盒子的物理分区',
                  style: TextStyle(fontSize: 11.5, color: AppColors.placeholder),
                ),
              ),
            ],
          ],
        ),
      ),
    );
  }

  void _openSlot(GridCell cell) {
    Navigator.of(context).push(
      MaterialPageRoute<void>(
        builder: (_) => SlotPage(
          boxUid: widget.box.uid,
          row: cell.row,
          col: cell.col,
          boxName: widget.box.name,
          label: cell.label,
        ),
      ),
    );
  }
}

class _GridBoard extends StatelessWidget {
  const _GridBoard({
    required this.grid,
    required this.box,
    required this.onTapCell,
  });

  final BoxGrid grid;
  final BoxSummary box;
  final void Function(GridCell cell) onTapCell;

  @override
  Widget build(BuildContext context) {
    final cols = grid.cols <= 0 ? 1 : grid.cols;
    final rows = grid.rows <= 0 ? 1 : grid.rows;
    final blocks = math.max(1, grid.blocks);
    final blockWidth =
        box.blockWidth > 0 ? box.blockWidth : (cols / blocks).ceil();
    final separators = blocks > 1 ? blocks - 1 : 0;
    const gap = 3.0;
    const blockGap = 12.0;

    final cells = grid.byIndex;
    final ratio = box.cellW > 0 ? box.cellH / box.cellW : 0.88;

    return LayoutBuilder(
      builder: (context, constraints) {
        final available = constraints.maxWidth;
        final rawWidth =
            (available - gap * (cols - 1) - (blockGap - gap) * separators) / cols;
        final cellW = rawWidth.clamp(34.0, 76.0).toDouble();
        final cellH = (cellW * ratio).clamp(46.0, 92.0).toDouble();

        final boardWidth =
            cellW * cols + gap * (cols - 1) + (blockGap - gap) * separators;

        final board = Column(
          mainAxisSize: MainAxisSize.min,
          crossAxisAlignment: CrossAxisAlignment.start,
          children: [
            for (var row = 0; row < rows; row++)
              Padding(
                padding: EdgeInsets.only(bottom: row == rows - 1 ? 0 : gap),
                child: Row(
                  mainAxisSize: MainAxisSize.min,
                  children: [
                    for (var col = 0; col < cols; col++) ...[
                      if (col > 0)
                        _ColumnGap(
                          width: (blocks > 1 && col % blockWidth == 0)
                              ? blockGap
                              : gap,
                          divider: blocks > 1 && col % blockWidth == 0,
                        ),
                      SizedBox(
                        width: cellW,
                        height: cellH,
                        child: _CellTile(
                          cell: cells[row * cols + col],
                          onTap: onTapCell,
                        ),
                      ),
                    ],
                  ],
                ),
              ),
          ],
        );

        if (boardWidth <= available + 0.5) return board;
        return SingleChildScrollView(
          scrollDirection: Axis.horizontal,
          child: board,
        );
      },
    );
  }
}

class _ColumnGap extends StatelessWidget {
  const _ColumnGap({required this.width, required this.divider});

  final double width;
  final bool divider;

  @override
  Widget build(BuildContext context) {
    if (!divider) return SizedBox(width: width);
    return SizedBox(
      width: width,
      child: Center(
        child: Container(width: 1, color: AppColors.block),
      ),
    );
  }
}

class _CellTile extends StatelessWidget {
  const _CellTile({required this.cell, required this.onTap});

  /// `null` = 服务端没给这一格（理论上不会，grid 给全量）
  final GridCell? cell;
  final void Function(GridCell cell) onTap;

  @override
  Widget build(BuildContext context) {
    final item = cell;
    final has = item?.has ?? false;
    return Material(
      color: has ? AppColors.card : AppColors.empty,
      borderRadius: BorderRadius.circular(5),
      child: InkWell(
        onTap: item == null ? null : () => onTap(item),
        borderRadius: BorderRadius.circular(5),
        child: Container(
          padding: const EdgeInsets.symmetric(horizontal: 2, vertical: 2),
          decoration: BoxDecoration(
            borderRadius: BorderRadius.circular(5),
            border: Border.all(
              color: has ? AppColors.accentLine : AppColors.line,
              width: has ? 1.2 : 1,
            ),
          ),
          child: Column(
            crossAxisAlignment: CrossAxisAlignment.center,
            children: [
              Text(
                item?.label ?? '',
                maxLines: 1,
                overflow: TextOverflow.clip,
                style: const TextStyle(
                  fontSize: 8,
                  height: 1.1,
                  color: AppColors.placeholder,
                ),
              ),
              Expanded(
                child: Center(
                  child: Text(
                    has ? item!.pn : '',
                    maxLines: 1,
                    overflow: TextOverflow.ellipsis,
                    textAlign: TextAlign.center,
                    style: const TextStyle(
                      fontSize: 9.5,
                      height: 1.15,
                      fontWeight: FontWeight.w600,
                      color: AppColors.text,
                    ),
                  ),
                ),
              ),
              Text(
                has ? formatQty(item!.qty) : '',
                maxLines: 1,
                style: const TextStyle(
                  fontSize: 8,
                  height: 1.1,
                  color: AppColors.muted,
                ),
              ),
            ],
          ),
        ),
      ),
    );
  }
}
