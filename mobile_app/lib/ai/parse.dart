import 'dart:convert';

import 'errors.dart';

/// 一格识别结果。字段与桌面端 `_clean_cell` 的输出对齐（手机端只保留
/// 写入需要的部分，`spec/voltage/note` 由电脑端按 raw 解析）。
class AiCell {
  const AiCell({
    required this.row,
    required this.col,
    this.raw = '',
    this.pn = '',
    this.name = '',
    this.note = '',
    this.confidence = 0.8,
  });

  final int row;
  final int col;
  final String raw;
  final String pn;
  final String name;
  final String note;
  final double confidence;

  bool get hasContent => pn.isNotEmpty || raw.isNotEmpty;

  @override
  String toString() => 'AiCell($row,$col,$pn)';
}

/// 一次整图识别的结果。`cells` 的键是 `row * cols + col`。
class AiAnalysis {
  AiAnalysis({
    required this.rows,
    required this.cols,
    required this.cells,
    required this.raw,
    this.confidence = 0.7,
  });

  final int rows;
  final int cols;
  final Map<int, AiCell> cells;

  /// 模型原始输出（重试时两段都留着），「查看原文」用。
  final String raw;
  final double confidence;

  int get count => cells.length;

  AiCell? cellAt(int row, int col) {
    if (row < 0 || row >= rows || col < 0 || col >= cols) return null;
    return cells[row * cols + col];
  }

  /// 按行列排序的格子。
  List<AiCell> get sorted {
    final list = cells.values.toList()
      ..sort((a, b) {
        final byRow = a.row.compareTo(b.row);
        return byRow != 0 ? byRow : a.col.compareTo(b.col);
      });
    return list;
  }
}

/// 从模型回复里解析整图识别结果。
///
/// 兼容桌面端出现过的几种形状：
/// - `cells` 是 `[[row, col, raw, pn, name], ...]`（提示词要求的形状）
/// - `cells` 是对象数组（有的模型会自作主张带字段名）
/// - `cells` 是 `{"0,0": {...}}` 这样的映射
/// - 缺 `row/col` 但有 `id: "2-3"`（1 基的盒子印刷编号）
///
/// 多出来的字段（qty/box/qty_text…）一律忽略，不报错。
AiAnalysis parseAnalysis(
  String text, {
  required int rows,
  required int cols,
  String? raw,
}) {
  final display = raw ?? text;
  final Object? data;
  try {
    data = extractJson(text);
  } on AiException catch (error) {
    throw AiException(error.kind, error.message,
        raw: display, status: error.status);
  }
  if (data is! Map) {
    throw AiException(AiErrorKind.parse, '整图识图结果不是 JSON 对象', raw: display);
  }
  final map = Map<String, dynamic>.from(data);

  Object? rawCells = map['cells'];
  if (rawCells is Map) {
    rawCells = rawCells.values.toList();
  }
  final cells = <int, AiCell>{};
  if (rawCells is List) {
    for (final item in rawCells) {
      final cell = _cleanCell(item, rows: rows, cols: cols);
      if (cell == null) continue;
      cells[cell.row * cols + cell.col] = cell;
    }
  }
  if (cells.isEmpty) {
    throw AiException(
      AiErrorKind.empty,
      'AI 没有读到任何格子的元件值。请确认照片里能看清标签、网格框住了整个盒子；'
      '也可以把思考等级切到「低/高」后重试。',
      raw: display,
    );
  }

  final confidence = _clamp01(_double(map['confidence']) ?? 0.7);
  return AiAnalysis(
    rows: rows,
    cols: cols,
    cells: cells,
    raw: display,
    confidence: confidence,
  );
}

AiCell? _cleanCell(Object? item, {required int rows, required int cols}) {
  final Map<String, dynamic> dict;
  if (item is Map) {
    dict = Map<String, dynamic>.from(item);
  } else if (item is List && item.length >= 3) {
    dict = {
      'row': item[0],
      'col': item[1],
      'raw': item[2],
      if (item.length > 3) 'pn': item[3],
      if (item.length > 4) 'name': item[4],
      if (item.length > 5) 'note': item[5],
      if (item.length > 6) 'confidence': item[6],
    };
  } else {
    return null;
  }

  var row = _int(dict['row']);
  var col = _int(dict['col']);
  if (row == null || col == null) {
    final pos = _cellPos((dict['id'] ?? '').toString(), rows, cols);
    if (pos != null) {
      row = pos.row;
      col = pos.col;
    }
  }
  if (row == null || col == null) return null;
  if (row < 0 || row >= rows || col < 0 || col >= cols) return null;

  final raw = _text(dict['raw']);
  final pn = _text(dict['pn']);
  final confidence = _double(dict['confidence']) ?? (raw.isEmpty ? 0.0 : 0.8);
  return AiCell(
    row: row,
    col: col,
    raw: raw,
    pn: pn,
    name: _text(dict['name']),
    note: _text(dict['note']),
    confidence: _clamp01(confidence),
  );
}

/// `id: "2-3"` → (row: 1, col: 2)，与桌面端 `_cell_pos` 一样按 1 基编号。
({int row, int col})? _cellPos(String id, int rows, int cols) {
  final numbers = RegExp(r'\d+')
      .allMatches(id)
      .map((m) => int.tryParse(m.group(0) ?? ''))
      .whereType<int>()
      .toList();
  if (numbers.length != 2) return null;
  final row = numbers[0] - 1;
  final col = numbers[1] - 1;
  if (row < 0 || row >= rows || col < 0 || col >= cols) return null;
  return (row: row, col: col);
}

int? _int(Object? value) {
  if (value is int) return value;
  if (value is num) return value.toInt();
  if (value is String) return int.tryParse(value.trim());
  return null;
}

double? _double(Object? value) {
  if (value is num) return value.toDouble();
  if (value is String) return double.tryParse(value.trim());
  return null;
}

String _text(Object? value) => value == null ? '' : value.toString().trim();

double _clamp01(double value) => value < 0 ? 0 : (value > 1 ? 1 : value);

/// 尽量从模型回复里抠出 JSON；兼容代码块、前后说明、尾逗号。
/// 与桌面端 `_extract_json` 同一套策略。
Object? extractJson(String text) {
  final source = text.trim().replaceAll('\ufeff', '');
  final candidates = <String>[];
  for (final match in RegExp(r'```(?:json)?\s*([\s\S]*?)```',
          caseSensitive: false)
      .allMatches(source)) {
    final block = (match.group(1) ?? '').trim();
    if (block.isNotEmpty) candidates.add(block);
  }
  candidates.add(source);

  for (final candidate in candidates) {
    final values = <String>[
      candidate.trim(),
      balancedJson(candidate),
      balancedJson(candidate, arrays: true),
    ];
    for (final value in values) {
      if (value.isEmpty) continue;
      for (final fixed in <String>[value, _stripTrailingCommas(value)]) {
        try {
          final data = jsonDecode(fixed);
          if (data is String) {
            final inner = data.trimLeft();
            if (inner.startsWith('{') || inner.startsWith('[')) {
              try {
                return jsonDecode(data);
              } on FormatException {
                continue;
              }
            }
          }
          return data;
        } on FormatException {
          continue;
        }
      }
    }
  }

  final preview = source.replaceAll(RegExp(r'\s+'), ' ').trim();
  final cut = preview.length > 300 ? preview.substring(0, 300) : preview;
  throw AiException(
    AiErrorKind.parse,
    'AI 返回的内容不是有效 JSON（开头：${cut.isEmpty ? '空' : cut}）',
    raw: text,
  );
}

/// 第一个完整的顶层 JSON 对象/数组；跳过字符串里的括号。
String balancedJson(String text, {bool arrays = false}) {
  final opener = arrays ? '[' : '{';
  final closer = arrays ? ']' : '}';
  var start = -1;
  var depth = 0;
  var inString = false;
  var escape = false;
  for (var index = 0; index < text.length; index++) {
    final ch = text[index];
    if (inString) {
      if (escape) {
        escape = false;
      } else if (ch == '\\') {
        escape = true;
      } else if (ch == '"') {
        inString = false;
      }
      continue;
    }
    if (ch == '"') {
      inString = true;
    } else if (ch == opener) {
      if (depth == 0) start = index;
      depth += 1;
    } else if (ch == closer && depth > 0) {
      depth -= 1;
      if (depth == 0 && start >= 0) {
        return text.substring(start, index + 1);
      }
    }
  }
  return '';
}

String _stripTrailingCommas(String text) => text.replaceAllMapped(
      RegExp(r',\s*([}\]])'),
      (match) => match.group(1) ?? '',
    );
