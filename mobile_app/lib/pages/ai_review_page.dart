import 'dart:async';
import 'dart:typed_data';

import 'package:flutter/material.dart';

import '../ai/image_tools.dart';
import '../ai/ocr.dart';
import '../ai/parse.dart';
import '../ai/review_state.dart';
import '../ai/slot_writer.dart';
import '../models.dart';
import '../theme.dart';
import '../widgets.dart';

enum _EditAction { confirm, empty, clear }

class _EditResult {
  const _EditResult(this.action, {this.pn = '', this.qty = ''});

  final _EditAction action;
  final String pn;
  final String qty;
}

/// 逐格确认页：AI 结果按行列摆开，逐格改料号/数量、标空、离线 OCR 对照，
/// 确认后经 [SlotWriter] 写到电脑（或以后的本地库）。
class AiReviewPage extends StatefulWidget {
  const AiReviewPage({
    super.key,
    required this.box,
    required this.analyses,
    required this.photos,
    required this.writer,
    this.ocr,
  });

  final BoxSummary box;
  final List<AiAnalysis> analyses;

  /// 与 [analyses] 一一对应的压缩后照片。
  final List<Uint8List> photos;
  final SlotWriter writer;

  /// 测试用：替换离线 OCR。
  final CellOcr? ocr;

  @override
  State<AiReviewPage> createState() => _AiReviewPageState();
}

class _AiReviewPageState extends State<AiReviewPage> {
  late final ReviewState _state;
  CellOcr? _ownedOcr;
  bool _writing = false;
  String _writeStage = '';

  CellOcr get _ocr => widget.ocr ?? (_ownedOcr ??= MlkitCellOcr());

  @override
  void initState() {
    super.initState();
    _state = ReviewState.fromPhotos(
      rows: widget.box.rows,
      cols: widget.box.cols,
      photos: widget.analyses,
    );
  }

  @override
  void dispose() {
    final owned = _ownedOcr;
    if (owned != null) unawaited(owned.close());
    super.dispose();
  }

  Future<void> _openCell(CellDraft draft) async {
    final result = await showModalBottomSheet<_EditResult>(
      context: context,
      isScrollControlled: true,
      backgroundColor: AppColors.card,
      shape: const RoundedRectangleBorder(
        borderRadius: BorderRadius.vertical(top: Radius.circular(kRadius)),
      ),
      builder: (_) => _CellEditorSheet(
        draft: draft,
        rows: widget.box.rows,
        cols: widget.box.cols,
        photos: widget.photos,
        ocr: _ocr,
      ),
    );
    if (result == null || !mounted) return;
    setState(() {
      switch (result.action) {
        case _EditAction.confirm:
          _state.update(draft, pn: result.pn, qtyText: result.qty);
          if (!_state.confirm(draft)) {
            ScaffoldMessenger.of(context).showSnackBar(
              const SnackBar(content: Text('料号是空的。要清掉这一格请用「标为空」。')),
            );
          }
          break;
        case _EditAction.empty:
          _state.markEmpty(draft);
          break;
        case _EditAction.clear:
          _state.clear(draft);
          break;
      }
    });
  }

  Future<void> _writeConfirmed() async {
    final ready = _state.readyToWrite;
    if (ready.isEmpty) return;
    final empties = ready.where((d) => d.markedEmpty).length;
    final confirmed = await showDialog<bool>(
      context: context,
      builder: (context) => AlertDialog(
        title: const Text('写入电脑？', style: TextStyle(fontSize: 16)),
        content: Text(
          '将写入 ${ready.length} 格'
          '${empties > 0 ? '，其中 $empties 格标为空（会清掉电脑上的这一格）' : ''}。'
          '只写你确认过的格子；写入后到电脑上的库位图里核对。',
          style: const TextStyle(fontSize: 13.5, height: 1.5),
        ),
        actions: [
          TextButton(
            onPressed: () => Navigator.of(context).pop(false),
            child: const Text('取消'),
          ),
          TextButton(
            onPressed: () => Navigator.of(context).pop(true),
            child: const Text('写入'),
          ),
        ],
      ),
    );
    if (confirmed != true || !mounted) return;

    setState(() {
      _writing = true;
      _writeStage = '正在写入…';
    });
    var okCount = 0;
    final failed = <CellDraft>[];
    for (var i = 0; i < ready.length; i++) {
      final draft = ready[i];
      if (!mounted) return;
      setState(() {
        _writeStage = '正在写入 ${i + 1}/${ready.length}（格位 ${draft.label}）…';
      });
      final result = await widget.writer.write(SlotWrite(
        boxUid: widget.box.uid,
        row: draft.row,
        col: draft.col,
        pn: draft.pn,
        qty: ReviewState.parseQty(draft.qtyText),
        intentId: newIntentId(),
      ));
      if (!mounted) return;
      setState(() {
        if (result.ok) {
          okCount += 1;
          _state.markWritten(draft, ok: true);
        } else {
          _state.markWritten(draft, ok: false, message: result.message);
          failed.add(draft);
        }
      });
    }
    if (!mounted) return;
    setState(() {
      _writing = false;
      _writeStage = '';
    });
    await _showWriteSummary(okCount: okCount, failed: failed);
  }

  Future<void> _showWriteSummary({
    required int okCount,
    required List<CellDraft> failed,
  }) async {
    await showDialog<void>(
      context: context,
      builder: (context) => AlertDialog(
        title: Text(
          failed.isEmpty ? '写入完成' : '写入完成（${failed.length} 格失败）',
          style: const TextStyle(fontSize: 16),
        ),
        content: SingleChildScrollView(
          child: Column(
            crossAxisAlignment: CrossAxisAlignment.start,
            mainAxisSize: MainAxisSize.min,
            children: [
              Text('成功 $okCount 格。',
                  style: const TextStyle(fontSize: 13.5, height: 1.5)),
              if (failed.isNotEmpty) ...[
                const SizedBox(height: 8),
                for (final draft in failed.take(8))
                  Padding(
                    padding: const EdgeInsets.only(bottom: 4),
                    child: Text(
                      '格位 ${draft.label}：${draft.writeMessage ?? '写入失败'}',
                      style: const TextStyle(
                          fontSize: 12.5, height: 1.4, color: AppColors.danger),
                    ),
                  ),
                const SizedBox(height: 6),
                const Text(
                  '失败的格子还是「已确认」，可以再点「写入已确认」重试；'
                  '提示 409 / 412 的，先回电脑上刷新一下那一格再写。',
                  style: TextStyle(
                      fontSize: 12, height: 1.5, color: AppColors.muted),
                ),
              ] else
                const Padding(
                  padding: EdgeInsets.only(top: 6),
                  child: Text(
                    '到电脑上的库位图里就能看到结果。',
                    style: TextStyle(
                        fontSize: 12, height: 1.5, color: AppColors.muted),
                  ),
                ),
            ],
          ),
        ),
        actions: [
          TextButton(
            onPressed: () => Navigator.of(context).pop(),
            child: const Text('知道了'),
          ),
        ],
      ),
    );
  }

  Future<void> _showRaw() async {
    final text = widget.analyses
        .map((analysis) => analysis.raw)
        .where((raw) => raw.trim().isNotEmpty)
        .join('\n\n—— 下一张 ——\n\n');
    await showDialog<void>(
      context: context,
      builder: (context) => AlertDialog(
        title: const Text('AI 原文', style: TextStyle(fontSize: 16)),
        content: SizedBox(
          width: double.maxFinite,
          child: SingleChildScrollView(
            child: SelectableText(
              text.isEmpty ? '（没有原文）' : text,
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

  @override
  Widget build(BuildContext context) {
    final box = widget.box;
    final confirmed = _state.confirmedCount;
    final total = _state.total;
    final ready = _state.readyToWrite.length;
    return Scaffold(
      appBar: AppBar(
        title: const Text('核对识别结果'),
        actions: [
          IconButton(
            tooltip: 'AI 原文',
            onPressed: _showRaw,
            icon: const Icon(Icons.description_outlined, size: 20),
          ),
        ],
      ),
      body: ListView(
        padding: const EdgeInsets.fromLTRB(14, 4, 14, 24),
        children: [
          SectionCard(
            child: Column(
              crossAxisAlignment: CrossAxisAlignment.start,
              children: [
                Row(
                  children: [
                    Expanded(
                      child: Text(
                        box.name,
                        maxLines: 1,
                        overflow: TextOverflow.ellipsis,
                        style: const TextStyle(
                          fontSize: 14,
                          fontWeight: FontWeight.w700,
                          color: AppColors.text,
                        ),
                      ),
                    ),
                    TagChip('AI ${(_state.drafts.isEmpty ? 0 : (_state.drafts.map((d) => d.confidence).reduce((a, b) => a + b) / _state.drafts.length * 100).round())}%'),
                  ],
                ),
                const SizedBox(height: 4),
                Text(
                  '${box.rows} 行 × ${box.cols} 列 · 识别到 $total 格'
                  '${_state.writtenCount > 0 ? ' · 已写入 ${_state.writtenCount} 格' : ''}',
                  style: const TextStyle(fontSize: 12, color: AppColors.muted),
                ),
                const SizedBox(height: 10),
                ClipRRect(
                  borderRadius: BorderRadius.circular(3),
                  child: LinearProgressIndicator(
                    value: total == 0 ? 0 : confirmed / total,
                    minHeight: 6,
                    backgroundColor: AppColors.lineSoft,
                  ),
                ),
                const SizedBox(height: 10),
                Row(
                  children: [
                    Expanded(
                      child: Text(
                        '已确认 $confirmed/$total',
                        style: TextStyle(
                          fontSize: 13,
                          fontWeight: FontWeight.w600,
                          color: confirmed == total && total > 0
                              ? AppColors.ok
                              : AppColors.text,
                        ),
                      ),
                    ),
                    FilledButton(
                      onPressed:
                          _writing || ready == 0 ? null : _writeConfirmed,
                      style: FilledButton.styleFrom(
                        minimumSize: const Size(0, 40),
                        padding: const EdgeInsets.symmetric(horizontal: 14),
                        textStyle: const TextStyle(
                            fontSize: 13.5, fontWeight: FontWeight.w600),
                      ),
                      child: Text(_writing ? '写入中…' : '写入已确认（$ready）'),
                    ),
                  ],
                ),
              ],
            ),
          ),
          const SizedBox(height: 10),
          if (_writing) ...[
            SectionCard(
              child: Column(
                crossAxisAlignment: CrossAxisAlignment.start,
                children: [
                  const LinearProgressIndicator(minHeight: 4),
                  const SizedBox(height: 8),
                  Text(
                    _writeStage.isEmpty ? '正在写入…' : _writeStage,
                    style: const TextStyle(fontSize: 12.5),
                  ),
                ],
              ),
            ),
            const SizedBox(height: 10),
          ],
          SectionCard(
            padding: const EdgeInsets.all(10),
            child: _ReviewGrid(
              state: _state,
              box: box,
              onTap: _writing ? null : _openCell,
            ),
          ),
          const SizedBox(height: 8),
          const Padding(
            padding: EdgeInsets.symmetric(horizontal: 4),
            child: Text(
              '点格子看大图和逐格修改 · 蓝边=待确认 · 绿边=已确认 · 灰格=AI 没读到',
              style: TextStyle(fontSize: 11.5, color: AppColors.placeholder),
            ),
          ),
          const SizedBox(height: 10),
          const Text(
            '只写入你确认过的格子；空料号用「标为空」才会清掉电脑上的那一格。'
            '写入成功后到电脑上的库位图里核对。',
            style: TextStyle(
                fontSize: 11.5, height: 1.5, color: AppColors.placeholder),
          ),
        ],
      ),
    );
  }
}

class _ReviewGrid extends StatelessWidget {
  const _ReviewGrid({
    required this.state,
    required this.box,
    required this.onTap,
  });

  final ReviewState state;
  final BoxSummary box;
  final void Function(CellDraft draft)? onTap;

  @override
  Widget build(BuildContext context) {
    final rows = state.rows <= 0 ? 1 : state.rows;
    final cols = state.cols <= 0 ? 1 : state.cols;
    final ratio = box.cellW > 0 ? (box.cellW / box.cellH) : 1.0;
    return GridView.count(
      crossAxisCount: cols,
      shrinkWrap: true,
      physics: const NeverScrollableScrollPhysics(),
      mainAxisSpacing: 3,
      crossAxisSpacing: 3,
      childAspectRatio: ratio.clamp(0.55, 1.4).toDouble(),
      children: [
        for (var row = 0; row < rows; row++)
          for (var col = 0; col < cols; col++)
            _DraftTile(
              draft: state.cellAt(row, col),
              onTap: onTap,
            ),
      ],
    );
  }
}

class _DraftTile extends StatelessWidget {
  const _DraftTile({required this.draft, this.onTap});

  final CellDraft? draft;
  final void Function(CellDraft draft)? onTap;

  @override
  Widget build(BuildContext context) {
    final item = draft;
    if (item == null) {
      return Container(
        decoration: BoxDecoration(
          color: AppColors.empty,
          borderRadius: BorderRadius.circular(5),
          border: Border.all(color: AppColors.line),
        ),
      );
    }
    final Color border;
    final Color background;
    if (item.wrote) {
      border = AppColors.ok;
      background = const Color(0xFFEAF6F0);
    } else if (item.confirmed) {
      border = AppColors.ok.withValues(alpha: 0.55);
      background = AppColors.accentSoft;
    } else {
      border = AppColors.accentLine;
      background = AppColors.card;
    }
    return Material(
      color: background,
      borderRadius: BorderRadius.circular(5),
      child: InkWell(
        onTap: onTap == null ? null : () => onTap!(item),
        borderRadius: BorderRadius.circular(5),
        child: Container(
          padding: const EdgeInsets.symmetric(horizontal: 2, vertical: 2),
          decoration: BoxDecoration(
            borderRadius: BorderRadius.circular(5),
            border: Border.all(color: border, width: item.confirmed ? 1.3 : 1),
          ),
          child: Column(
            crossAxisAlignment: CrossAxisAlignment.center,
            children: [
              Text(
                item.label,
                maxLines: 1,
                style: const TextStyle(
                  fontSize: 7.5,
                  height: 1.1,
                  color: AppColors.placeholder,
                ),
              ),
              Expanded(
                child: Center(
                  child: Text(
                    item.markedEmpty ? '空' : (item.pn.isEmpty ? '?' : item.pn),
                    maxLines: 1,
                    overflow: TextOverflow.ellipsis,
                    textAlign: TextAlign.center,
                    style: TextStyle(
                      fontSize: 9.5,
                      height: 1.15,
                      fontWeight: FontWeight.w600,
                      color: item.pn.isEmpty && !item.markedEmpty
                          ? AppColors.placeholder
                          : AppColors.text,
                    ),
                  ),
                ),
              ),
              Text(
                item.qtyText.isEmpty ? '' : item.qtyText,
                maxLines: 1,
                style: const TextStyle(
                  fontSize: 7.5,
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

class _CellEditorSheet extends StatefulWidget {
  const _CellEditorSheet({
    required this.draft,
    required this.rows,
    required this.cols,
    required this.photos,
    required this.ocr,
  });

  final CellDraft draft;
  final int rows;
  final int cols;
  final List<Uint8List> photos;
  final CellOcr ocr;

  @override
  State<_CellEditorSheet> createState() => _CellEditorSheetState();
}

class _CellEditorSheetState extends State<_CellEditorSheet> {
  late final TextEditingController _pn;
  late final TextEditingController _qty;
  Uint8List? _crop;
  String? _cropError;
  bool _ocrBusy = false;
  String? _ocrText;
  String? _ocrError;
  String? _error;

  @override
  void initState() {
    super.initState();
    _pn = TextEditingController(text: widget.draft.pn);
    _qty = TextEditingController(text: widget.draft.qtyText);
    _loadCrop();
  }

  @override
  void dispose() {
    _pn.dispose();
    _qty.dispose();
    super.dispose();
  }

  Future<void> _loadCrop() async {
    if (widget.photos.isEmpty) {
      setState(() => _cropError = '没有原图可裁');
      return;
    }
    final index = widget.draft.photoIndex;
    final photo = index >= 0 && index < widget.photos.length
        ? widget.photos[index]
        : widget.photos.first;
    try {
      final bytes = await cropCell(
        photo,
        rows: widget.rows,
        cols: widget.cols,
        row: widget.draft.row,
        col: widget.draft.col,
      );
      if (!mounted) return;
      setState(() => _crop = bytes);
    } catch (error) {
      if (!mounted) return;
      setState(() => _cropError = '裁图失败：$error');
    }
  }

  Future<void> _runOcr() async {
    setState(() {
      _ocrBusy = true;
      _ocrError = null;
    });
    try {
      var bytes = _crop;
      if (bytes == null) {
        bytes = await cropCell(
          widget.photos.isEmpty ? Uint8List(0) : widget.photos.first,
          rows: widget.rows,
          cols: widget.cols,
          row: widget.draft.row,
          col: widget.draft.col,
        );
        if (mounted) setState(() => _crop = bytes);
      }
      final text = await widget.ocr.read(bytes);
      if (!mounted) return;
      setState(() {
        _ocrText = text.trim().isEmpty ? '' : text.trim();
      });
    } catch (error) {
      if (!mounted) return;
      setState(() => _ocrError = '离线识别失败：$error');
    } finally {
      if (mounted) setState(() => _ocrBusy = false);
    }
  }

  void _submitConfirm() {
    if (!ReviewState.isQtyValid(_qty.text)) {
      setState(() => _error = '数量只能填数字（或留空表示不改数量）。');
      return;
    }
    if (_pn.text.trim().isEmpty) {
      setState(() => _error = '料号是空的。要清掉这一格请点「标为空」。');
      return;
    }
    Navigator.of(context).pop(
      _EditResult(_EditAction.confirm, pn: _pn.text, qty: _qty.text),
    );
  }

  @override
  Widget build(BuildContext context) {
    final draft = widget.draft;
    final maxHeight = MediaQuery.sizeOf(context).height * 0.9;
    return Padding(
      padding: EdgeInsets.only(bottom: MediaQuery.viewInsetsOf(context).bottom),
      child: SafeArea(
        top: false,
        child: ConstrainedBox(
          constraints: BoxConstraints(maxHeight: maxHeight),
          child: SingleChildScrollView(
            padding: const EdgeInsets.fromLTRB(16, 10, 16, 16),
            child: Column(
              crossAxisAlignment: CrossAxisAlignment.start,
              mainAxisSize: MainAxisSize.min,
              children: [
                Row(
                  children: [
                    Expanded(
                      child: Text(
                        '格位 ${draft.label}',
                        style: const TextStyle(
                          fontSize: 16,
                          fontWeight: FontWeight.w700,
                          color: AppColors.text,
                        ),
                      ),
                    ),
                    TagChip('AI ${(draft.confidence * 100).round()}%'),
                  ],
                ),
                const SizedBox(height: 10),
                ClipRRect(
                  borderRadius: BorderRadius.circular(kRadiusSmall),
                  child: Container(
                    height: 168,
                    width: double.infinity,
                    color: AppColors.empty,
                    child: _crop != null
                        ? InteractiveViewer(
                            maxScale: 4,
                            child: Image.memory(
                              _crop!,
                              fit: BoxFit.contain,
                              gaplessPlayback: true,
                            ),
                          )
                        : _cropError != null
                            ? Center(
                                child: Text(
                                  _cropError!,
                                  style: const TextStyle(
                                      fontSize: 12, color: AppColors.muted),
                                ),
                              )
                            : const Center(
                                child: SizedBox(
                                  width: 18,
                                  height: 18,
                                  child:
                                      CircularProgressIndicator(strokeWidth: 2),
                                ),
                              ),
                  ),
                ),
                const SizedBox(height: 4),
                const Text(
                  '双指可以放大这块裁剪图（按盒子行列从本地照片裁的）',
                  style: TextStyle(
                      fontSize: 10.5, color: AppColors.placeholder),
                ),
                const SizedBox(height: 10),
                Row(
                  crossAxisAlignment: CrossAxisAlignment.start,
                  children: [
                    const Padding(
                      padding: EdgeInsets.only(top: 2),
                      child: Text(
                        'AI 原文',
                        style:
                            TextStyle(fontSize: 12, color: AppColors.muted),
                      ),
                    ),
                    const SizedBox(width: 8),
                    Expanded(
                      child: SelectableText(
                        draft.raw.isEmpty ? '（AI 没读到文字）' : draft.raw,
                        style: const TextStyle(
                            fontSize: 12.5, height: 1.5, color: AppColors.text),
                      ),
                    ),
                    if (draft.raw.isNotEmpty)
                      TextButton(
                        onPressed: () => setState(() => _pn.text = draft.raw),
                        style: TextButton.styleFrom(
                          minimumSize: const Size(40, 28),
                          padding: const EdgeInsets.symmetric(horizontal: 6),
                        ),
                        child: const Text('用原文',
                            style: TextStyle(fontSize: 12)),
                      ),
                  ],
                ),
                const SizedBox(height: 10),
                LabeledField(
                  label: '料号 / 型号',
                  child: TextField(
                    controller: _pn,
                    autocorrect: false,
                    enableSuggestions: false,
                    textInputAction: TextInputAction.next,
                    decoration: const InputDecoration(
                      hintText: '例如 10K、100nF、SY8301ABC',
                    ),
                  ),
                ),
                const SizedBox(height: 10),
                LabeledField(
                  label: '数量',
                  hint: '留空 = 不改电脑上的数量。',
                  child: TextField(
                    controller: _qty,
                    keyboardType:
                        const TextInputType.numberWithOptions(decimal: true),
                    decoration: const InputDecoration(hintText: '例如 100'),
                  ),
                ),
                const SizedBox(height: 10),
                Row(
                  children: [
                    OutlinedButton.icon(
                      onPressed: _ocrBusy ? null : _runOcr,
                      icon: const Icon(Icons.document_scanner_outlined,
                          size: 18),
                      label: Text(_ocrBusy ? '识别中…' : '离线识别这一格'),
                      style: OutlinedButton.styleFrom(
                        minimumSize: const Size(0, 40),
                      ),
                    ),
                    const SizedBox(width: 8),
                    const Expanded(
                      child: Text(
                        '不联网，只在这台手机上跑',
                        style: TextStyle(
                            fontSize: 10.5, color: AppColors.placeholder),
                      ),
                    ),
                  ],
                ),
                if (_ocrError != null) ...[
                  const SizedBox(height: 6),
                  Text(
                    _ocrError!,
                    style: const TextStyle(
                        fontSize: 11.5, color: AppColors.danger),
                  ),
                ],
                if (_ocrText != null) ...[
                  const SizedBox(height: 8),
                  Container(
                    width: double.infinity,
                    padding: const EdgeInsets.fromLTRB(10, 8, 4, 8),
                    decoration: BoxDecoration(
                      color: AppColors.lineSoft,
                      borderRadius: BorderRadius.circular(kRadiusSmall),
                    ),
                    child: Row(
                      crossAxisAlignment: CrossAxisAlignment.start,
                      children: [
                        Expanded(
                          child: SelectableText(
                            _ocrText!.isEmpty ? '（没识别到文字）' : _ocrText!,
                            style: const TextStyle(
                                fontSize: 12.5, height: 1.5),
                          ),
                        ),
                        if (_ocrText!.isNotEmpty)
                          TextButton(
                            onPressed: () => setState(() {
                              _pn.text = _ocrText!.split('\n').first.trim();
                            }),
                            style: TextButton.styleFrom(
                              minimumSize: const Size(40, 28),
                              padding:
                                  const EdgeInsets.symmetric(horizontal: 6),
                            ),
                            child: const Text('用作料号',
                                style: TextStyle(fontSize: 12)),
                          ),
                      ],
                    ),
                  ),
                ],
                if (_error != null) ...[
                  const SizedBox(height: 8),
                  Text(
                    _error!,
                    style: const TextStyle(
                        fontSize: 12, color: AppColors.danger),
                  ),
                ],
                const SizedBox(height: 12),
                Row(
                  children: [
                    Expanded(
                      child: TextButton(
                        onPressed: () => Navigator.of(context)
                            .pop(const _EditResult(_EditAction.clear)),
                        child: const Text('清空'),
                      ),
                    ),
                    const SizedBox(width: 6),
                    Expanded(
                      child: OutlinedButton(
                        onPressed: () => Navigator.of(context)
                            .pop(const _EditResult(_EditAction.empty)),
                        style: OutlinedButton.styleFrom(
                          foregroundColor: AppColors.danger,
                          side: const BorderSide(color: AppColors.danger),
                          minimumSize: const Size(0, 44),
                          textStyle: const TextStyle(fontSize: 13.5),
                        ),
                        child: const Text('标为空'),
                      ),
                    ),
                    const SizedBox(width: 6),
                    Expanded(
                      child: FilledButton(
                        onPressed: _submitConfirm,
                        style: FilledButton.styleFrom(
                          minimumSize: const Size(0, 44),
                          textStyle: const TextStyle(fontSize: 13.5),
                        ),
                        child: const Text('确认'),
                      ),
                    ),
                  ],
                ),
              ],
            ),
          ),
        ),
      ),
    );
  }
}
