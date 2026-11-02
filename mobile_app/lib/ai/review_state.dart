import 'parse.dart';

/// 核对页里的一格草稿：AI 读到的内容 + 用户改过的内容 + 确认状态。
class CellDraft {
  CellDraft({
    required this.row,
    required this.col,
    required this.raw,
    required this.pn,
    required this.name,
    required this.confidence,
    required this.photoIndex,
  });

  final int row;
  final int col;
  final String raw;
  final String name;
  final double confidence;

  /// 这一格来自第几张照片（多选照片时用来裁对应原图）。
  final int photoIndex;

  String pn;
  String qtyText = '';
  String? ocrText;

  /// 用户确认过这一格（只有确认过的才会写入）。
  bool confirmed = false;

  /// 已经写入成功。
  bool wrote = false;

  /// 写入失败的原因。
  String? writeMessage;

  /// 用户标了「空」：写入时 `pn=""`，把电脑上的这一格清掉。
  bool markedEmpty = false;

  bool get isEmpty => pn.trim().isEmpty;

  String get label => '${row + 1}-${col + 1}';
}

/// 逐格确认页的状态（纯 Dart，可单测）。
class ReviewState {
  ReviewState._(this.rows, this.cols, this.drafts);

  /// 多张照片合并：后面的照片覆盖同一格（以最后一张读到的为准）。
  factory ReviewState.fromPhotos({
    required int rows,
    required int cols,
    required List<AiAnalysis> photos,
  }) {
    final byIndex = <int, CellDraft>{};
    for (var photo = 0; photo < photos.length; photo++) {
      for (final cell in photos[photo].sorted) {
        byIndex[cell.row * cols + cell.col] = CellDraft(
          row: cell.row,
          col: cell.col,
          raw: cell.raw,
          pn: cell.pn,
          name: cell.name,
          confidence: cell.confidence,
          photoIndex: photo,
        );
      }
    }
    final list = byIndex.values.toList()
      ..sort((a, b) {
        final byRow = a.row.compareTo(b.row);
        return byRow != 0 ? byRow : a.col.compareTo(b.col);
      });
    return ReviewState._(rows, cols, list);
  }

  final int rows;
  final int cols;
  final List<CellDraft> drafts;

  int get total => drafts.length;

  int get confirmedCount => drafts.where((d) => d.confirmed).length;

  int get writtenCount => drafts.where((d) => d.wrote).length;

  List<CellDraft> get readyToWrite =>
      drafts.where((d) => d.confirmed && !d.wrote).toList();

  CellDraft? cellAt(int row, int col) {
    for (final draft in drafts) {
      if (draft.row == row && draft.col == col) return draft;
    }
    return null;
  }

  /// 改料号/数量：改动后要重新确认。
  void update(CellDraft draft, {String? pn, String? qtyText}) {
    if (pn != null) draft.pn = pn.trim();
    if (qtyText != null) draft.qtyText = qtyText.trim();
    draft.markedEmpty = false;
    draft.confirmed = false;
    draft.wrote = false;
    draft.writeMessage = null;
  }

  /// 确认一格。料号为空时不能确认（清空格位请用 [markEmpty]）。
  bool confirm(CellDraft draft) {
    if (draft.pn.trim().isEmpty && !draft.markedEmpty) return false;
    draft.confirmed = true;
    draft.wrote = false;
    draft.writeMessage = null;
    return true;
  }

  /// 标「空」：确认用 `pn=""` 清掉电脑上的这一格。
  void markEmpty(CellDraft draft) {
    draft.pn = '';
    draft.qtyText = '';
    draft.markedEmpty = true;
    draft.confirmed = true;
    draft.wrote = false;
    draft.writeMessage = null;
  }

  /// 清空输入（不代表写入空）。
  void clear(CellDraft draft) {
    draft.pn = '';
    draft.qtyText = '';
    draft.ocrText = null;
    draft.markedEmpty = false;
    draft.confirmed = false;
    draft.wrote = false;
    draft.writeMessage = null;
  }

  void markWritten(CellDraft draft, {required bool ok, String? message}) {
    draft.wrote = ok;
    draft.writeMessage = ok ? null : (message ?? '写入失败');
  }

  /// `''` → null（不改数量）；非法数字 → null。
  static double? parseQty(String text) {
    final value = text.trim().replaceAll(',', '');
    if (value.isEmpty) return null;
    return double.tryParse(value);
  }

  static bool isQtyValid(String text) {
    final value = text.trim().replaceAll(',', '');
    return value.isEmpty || double.tryParse(value) != null;
  }
}
