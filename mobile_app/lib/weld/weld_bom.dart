/// 立创「焊接辅助工具 → 导出 → 离线 Html」的文件解析。
///
/// 只取数据、不渲染页面：手机端自己画清单，不往 HTML 里注入任何东西。
/// 口径尽量对齐电脑端 `stockloc/weld.py`：
/// - `rows_from_scraped`：页面表格一行 = 一个（立创编号, 封装）组合，
///   位号分顶层/底层，`用量` = 位号个数；
/// - `rows_from_pcbdata`：KiCad InteractiveHtmlBom 的 `pcbdata` 退路。
library;

import 'dart:convert';

import 'package:crypto/crypto.dart';

/// 一行 BOM。`value`/`model`/`footprint` 就是电脑端匹配用的「参数/型号/封装」。
class WeldBomRow {
  WeldBomRow({
    this.topRefs = const [],
    this.bottomRefs = const [],
    this.value = '',
    this.model = '',
    this.footprint = '',
  });

  final List<String> topRefs;
  final List<String> bottomRefs;
  final String value;
  final String model;
  final String footprint;

  List<String> get refs => [...topRefs, ...bottomRefs];
  int get need => topRefs.length + bottomRefs.length;

  /// 与电脑端 `_row_token` 同一个拼法：位号（逗号分隔）|参数|型号|封装。
  /// 这块板子自己的状态（勾选/扣减）就靠它认行。
  ///
  /// 位号先按自然序排好：同一块板重新导出时页面给位号的顺序可能变，
  /// 不能因此把焊接进度认成另一块板。
  String get token {
    final ordered = refs.toList()..sort(naturalCompare);
    return '${ordered.join(',')}|$value|$model|$footprint';
  }

  /// 稳定行 hash：同一份 HTML 重新导出、换文件名，hash 不变。
  late final String key = hash16(token);

  bool hasLayer(String layer) => switch (layer) {
    'top' => topRefs.isNotEmpty,
    'bottom' => bottomRefs.isNotEmpty,
    _ => true,
  };
}

/// 一块板子的 BOM。
class WeldBoard {
  WeldBoard({required this.title, required this.rows, this.sourceName = ''});

  final String title;
  final List<WeldBomRow> rows;

  /// 导入时的文件名（不含路径），用于界面提示。
  final String sourceName;

  /// 板子标识：整张 BOM 的行 token 排序后取 sha256 前 16 位（同电脑端）。
  late final String key = hash16(
    (rows.map((row) => row.token).toList()..sort()).join('\n'),
  );

  int get total => rows.length;
}

/// 解析失败时抛这个；`message` 直接给用户看。
class WeldParseException implements Exception {
  WeldParseException(this.message);

  final String message;

  @override
  String toString() => message;
}

String hash16(String text) =>
    sha256.convert(utf8.encode(text)).toString().substring(0, 16);

String cleanText(Object? value) => value == null
    ? ''
    : value.toString().replaceAll(RegExp(r'\s+'), ' ').trim();

/// 解析一份离线 HTML。
///
/// [sourceName] 只用于板名兜底（HTML 里没写 `pcb_name` 时）。
///
/// 手机上走 [parseWeldHtmlBytes]：整份 19 MB 解码成 Dart 字符串再 `jsonDecode`
/// 峰值太高（读字节 + 字符串 + 解析树三份），所以先在字节上定位，只解码 BOM 那一段。
WeldBoard parseWeldHtml(String html, {String sourceName = ''}) =>
    parseWeldHtmlBytes(utf8.encode(html), sourceName: sourceName);

/// 从文件字节解析（推荐入口）。
///
/// 立创导出的 HTML 里，`window.files` 有 19 MB，其中真正需要的 `bom_merge`
/// 只有 0.2 MB 左右，其余是 3D 模型的 OBJ/MTL 字符串。这里只做两件事：
/// `indexOf` 找到键、按字节切片解码那一段，绝不把 19 MB 全解成字符串。
WeldBoard parseWeldHtmlBytes(List<int> bytes, {String sourceName = ''}) {
  if (bytes.isEmpty || _isBlankSmall(bytes)) {
    throw WeldParseException('文件是空的。请确认导出的是「焊接辅助工具 → 导出 → 离线 Html」。');
  }
  final jlc = _parseJlcBytes(bytes, sourceName);
  if (jlc != null) return jlc;
  final kicad = _parsePcbdataBytes(bytes, sourceName);
  if (kicad != null) return kicad;
  throw WeldParseException(
    '没有在这份 HTML 里读到 BOM。请用立创「焊接辅助工具 → 导出 → 离线 Html」导出的文件。',
  );
}

/// 小于 1 KB 且全是空白，就当空文件（大文件没必要扫一遍）。
bool _isBlankSmall(List<int> bytes) {
  if (bytes.length > 1024) return false;
  for (final byte in bytes) {
    if (byte != 0x20 && byte != 0x09 && byte != 0x0A && byte != 0x0D) {
      return false;
    }
  }
  return true;
}

// ---------------- 立创导出（window.files.bom_merge） ----------------

WeldBoard? _parseJlcBytes(List<int> bytes, String sourceName) {
  final merge = _decodeNested(_findJsonMember(bytes, 'bom_merge'));
  if (merge is! Map) return null;
  final data = _decodeNested(merge['data']);
  if (data is! Map) return null;

  final info = data['file_info'] is Map ? data['file_info'] as Map : const {};
  final comps = data['comp_info'] is Map ? data['comp_info'] as Map : const {};
  final infos = data['designator_info'];
  if (infos is! List || infos.isEmpty) return null;

  final rows = <String, _JlcRow>{};
  for (final infoItem in infos) {
    if (infoItem is! Map) continue;
    for (final layer in const ['top', 'bottom']) {
      final items = infoItem[layer];
      if (items is! List) continue;
      for (final raw in items) {
        if (raw is! Map) continue;
        final des = cleanText(raw['des']);
        if (des.isEmpty) continue;
        final code = cleanText(raw['lc_code']);
        final footprint = cleanText(raw['ft_name']);
        final comp = comps[code] is Map ? comps[code] as Map : const {};
        final value = cleanText(
          raw['cm'] ?? comp['value'] ?? comp['Value'] ?? '',
        );
        // 立创编号为空时不能只按封装合并：不同参数的料会挤成一行。
        final groupKey =
            '$code\u0001$footprint\u0001${code.isEmpty ? value : ''}';
        final row = rows.putIfAbsent(
          groupKey,
          () => _JlcRow(
            value: value,
            model: cleanText(comp['Manufacturer Part']),
            footprint: footprint,
          ),
        );
        (layer == 'bottom' ? row.bottom : row.top).add(des);
      }
    }
  }
  if (rows.isEmpty) return null;

  final title = cleanText(info['pcb_name'] ?? info['board']);
  final name = title.isNotEmpty ? title : _stem(sourceName);
  return WeldBoard(
    title: name.isEmpty ? '未命名板' : name,
    sourceName: sourceName,
    rows: _sortedRows(rows.values),
  );
}

class _JlcRow {
  _JlcRow({required this.value, required this.model, required this.footprint});

  final String value;
  final String model;
  final String footprint;
  final List<String> top = [];
  final List<String> bottom = [];
}

// ---------------- KiCad InteractiveHtmlBom（pcbdata） ----------------

WeldBoard? _parsePcbdataBytes(List<int> bytes, String sourceName) {
  final found = _findJsonMember(bytes, 'pcbdata', quoted: false);
  final data = _decodeNested(found);
  if (data is! Map) return null;
  final bom = data['bom'];
  if (bom is! Map) return null;

  final layers = <String>[];
  final footprints = data['footprints'];
  if (footprints is List) {
    for (final item in footprints) {
      layers.add(item is Map ? cleanText(item['layer']) : cleanText(item));
    }
  }

  final rawEntries = <({Object? entry, String layer})>[];
  final both = bom['both'];
  if (both is List && both.isNotEmpty) {
    for (final entry in both) {
      rawEntries.add((entry: entry, layer: ''));
    }
  } else {
    for (final layer in const ['F', 'B']) {
      final items = bom[layer];
      if (items is! List) continue;
      for (final entry in items) {
        rawEntries.add((entry: entry, layer: layer));
      }
    }
  }

  final rows = <String, _JlcRow>{};
  for (final item in rawEntries) {
    final entry = item.entry;
    String value;
    String footprint;
    List<Object?> refs;
    List<Object?> extras;
    if (entry is Map) {
      value = cleanText(entry['value'] ?? entry['comment'] ?? '');
      footprint = cleanText(entry['footprint'] ?? entry['package'] ?? '');
      refs = entry['refs'] is List
          ? entry['refs'] as List
          : entry['designators'] is List
          ? entry['designators'] as List
          : const [];
      extras = entry['extra'] is List
          ? entry['extra'] as List
          : entry['fields'] is List
          ? entry['fields'] as List
          : const [];
    } else if (entry is List) {
      value = entry.length > 1 ? cleanText(entry[1]) : '';
      footprint = entry.length > 2 ? cleanText(entry[2]) : '';
      refs = entry.length > 3 && entry[3] is List ? entry[3] as List : const [];
      extras = entry.length > 4 && entry[4] is List
          ? entry[4] as List
          : const [];
    } else {
      continue;
    }

    final top = <String>[];
    final bottom = <String>[];
    for (final ref in refs) {
      String name;
      int? index;
      if (ref is List) {
        name = ref.isEmpty ? '' : cleanText(ref[0]);
        if (ref.length > 1 && ref[1] is int) index = ref[1] as int;
      } else {
        name = cleanText(ref);
      }
      if (!_refPattern.hasMatch(name)) continue;
      var layer = item.layer;
      if (index != null && index >= 0 && index < layers.length) {
        final fromFootprint = layers[index];
        if (fromFootprint.isNotEmpty) layer = fromFootprint;
      }
      if (_layerOf(layer) == 'bottom') {
        bottom.add(name.toUpperCase());
      } else {
        top.add(name.toUpperCase());
      }
    }
    if (top.isEmpty && bottom.isEmpty) continue;

    var model = '';
    for (final extra in extras) {
      final text = cleanText(extra);
      if (text.isEmpty) continue;
      if (normToken(text) == normToken(value) ||
          normToken(text) == normToken(footprint)) {
        continue;
      }
      model = text;
      break;
    }
    final model_ = model;
    final groupKey = '$value\u0001$footprint\u0001$model_';
    final row = rows.putIfAbsent(
      groupKey,
      () => _JlcRow(value: value, model: model_, footprint: footprint),
    );
    row.top.addAll(top);
    row.bottom.addAll(bottom);
  }
  if (rows.isEmpty) return null;
  final name = _stem(sourceName);
  return WeldBoard(
    title: name.isEmpty ? '未命名板' : name,
    sourceName: sourceName,
    rows: _sortedRows(rows.values),
  );
}

// ---------------- 公共 ----------------

final RegExp _refPattern = RegExp(r'^[A-Za-z]{1,4}\d{1,4}$');

String _layerOf(String text) {
  switch (text.trim().toUpperCase()) {
    case 'B':
    case 'BOTTOM':
    case 'BACK':
    case '2':
      return 'bottom';
    default:
      return 'top';
  }
}

List<WeldBomRow> _sortedRows(Iterable<_JlcRow> rows) {
  final out = rows
      .map(
        (row) => WeldBomRow(
          topRefs: List.unmodifiable(row.top),
          bottomRefs: List.unmodifiable(row.bottom),
          value: row.value,
          model: row.model,
          footprint: row.footprint,
        ),
      )
      .toList();
  out.sort((a, b) {
    final left = a.refs.isEmpty ? a.value : a.refs.first;
    final right = b.refs.isEmpty ? b.value : b.refs.first;
    return naturalCompare(left, right);
  });
  return out;
}

String _stem(String name) {
  final base = name.replaceAll('\\', '/').split('/').last;
  final dot = base.lastIndexOf('.');
  return dot > 0 ? base.substring(0, dot) : base;
}

/// 在字节流里找 JSON 成员 [key] 的值并解码。
///
/// [quoted] 为真时找带引号的键（`"bom_merge"`），否则找裸标识符（`pcbdata`，
/// 前面可能有 `var` / `=`）。键可能出现在 3D 数据字符串里，所以最多试 4 处，
/// 解不出 JSON 就继续往后找。
Object? _findJsonMember(
  List<int> bytes,
  String key, {
  bool quoted = true,
}) {
  final needle = quoted ? '"$key"' : key;
  var from = 0;
  for (var attempt = 0; attempt < 4; attempt++) {
    final at = _indexOfAscii(bytes, needle, from);
    if (at < 0) return null;
    final value = _jsonValueAt(bytes, at + needle.length);
    if (value != null) return value;
    from = at + needle.length;
  }
  return null;
}

/// 从 [start] 起跳过 `:` / `=` 与空白，读出一个 JSON 值。
///
/// 字符串值（立创把 `bom_merge` 存成字符串）返回解码后的文本；
/// 对象/数组返回 `jsonDecode` 的结果。
Object? _jsonValueAt(List<int> bytes, int start) {
  var index = start;
  while (index < bytes.length && _isJsonSpace(bytes[index])) {
    index++;
  }
  if (index < bytes.length && (bytes[index] == 0x3A || bytes[index] == 0x3D)) {
    index++; // `:` 或 `=`
    while (index < bytes.length && _isJsonSpace(bytes[index])) {
      index++;
    }
  }
  if (index >= bytes.length) return null;
  final open = bytes[index];
  if (open == 0x22) {
    // 字符串：只解这一小段，19 MB 里的其他内容原样留在磁盘上
    final end = _stringEnd(bytes, index);
    if (end < 0) return null;
    return _decodeSlice(bytes, index, end + 1);
  }
  if (open != 0x7B && open != 0x5B) return null; // `{` / `[`
  final end = _balancedEndBytes(bytes, index);
  if (end < 0) return null;
  return _decodeSlice(bytes, index, end);
}

Object? _decodeSlice(List<int> bytes, int start, int end) {
  try {
    return jsonDecode(utf8.decode(bytes.sublist(start, end), allowMalformed: true));
  } on FormatException {
    return null;
  }
}

bool _isJsonSpace(int byte) =>
    byte == 0x20 || byte == 0x09 || byte == 0x0A || byte == 0x0D;

/// 朴素子串查找：十九 MB 上只有一次线性扫描，不会像正则那样回溯。
int _indexOfAscii(List<int> bytes, String needle, [int from = 0]) {
  if (needle.isEmpty) return from <= bytes.length ? from : -1;
  final first = needle.codeUnitAt(0);
  final last = bytes.length - needle.length;
  for (var i = from; i <= last; i++) {
    if (bytes[i] != first) continue;
    var hit = true;
    for (var k = 1; k < needle.length; k++) {
      if (bytes[i + k] != needle.codeUnitAt(k)) {
        hit = false;
        break;
      }
    }
    if (hit) return i;
  }
  return -1;
}

/// 从引号 [start] 找到配对的引号（跳过 `\"`）。
int _stringEnd(List<int> bytes, int start) {
  var escape = false;
  for (var i = start + 1; i < bytes.length; i++) {
    final byte = bytes[i];
    if (escape) {
      escape = false;
    } else if (byte == 0x5C) {
      escape = true;
    } else if (byte == 0x22) {
      return i;
    }
  }
  return -1;
}

/// 找配对的 `}`/`]`，返回**不含**的结束位置；跳过字符串里的括号。
/// 字符串里的 UTF-8 多字节（≥0x80）不会和这些 ASCII 撞上，可以整段当字节扫。
int _balancedEndBytes(List<int> bytes, int start) {
  final stack = <int>[];
  var inString = false;
  var escape = false;
  for (var i = start; i < bytes.length; i++) {
    final byte = bytes[i];
    if (inString) {
      if (escape) {
        escape = false;
      } else if (byte == 0x5C) {
        escape = true;
      } else if (byte == 0x22) {
        inString = false;
      }
      continue;
    }
    if (byte == 0x22) {
      inString = true;
    } else if (byte == 0x7B) {
      stack.add(0x7D);
    } else if (byte == 0x5B) {
      stack.add(0x5D);
    } else if (byte == 0x7D || byte == 0x5D) {
      if (stack.isEmpty || stack.removeLast() != byte) return -1;
      if (stack.isEmpty) return i + 1;
    }
  }
  return -1;
}

/// 立创把参数套了两三层字符串，逐层解开；已经是对象就原样返回。
Object? _decodeNested(Object? value) {
  var current = value;
  for (var depth = 0; depth < 4 && current is String; depth++) {
    final text = current.trim();
    if (text.isEmpty) return null;
    try {
      current = jsonDecode(text);
    } on FormatException {
      return null;
    }
  }
  return current;
}

/// 自然序：`R2` 在 `R10` 前。和 `stockloc/bom.py` 的 `natural_key` 一致。
int naturalCompare(String a, String b) {
  final left = _naturalParts(a);
  final right = _naturalParts(b);
  for (var i = 0; i < left.length && i < right.length; i++) {
    final x = left[i];
    final y = right[i];
    if (x is int && y is int) {
      if (x != y) return x.compareTo(y);
    } else {
      final result = x.toString().compareTo(y.toString());
      if (result != 0) return result;
    }
  }
  return left.length.compareTo(right.length);
}

List<Object> _naturalParts(String text) {
  final out = <Object>[];
  final matches = RegExp(r'\d+').allMatches(text);
  var last = 0;
  for (final match in matches) {
    if (match.start > last) {
      out.add(text.substring(last, match.start).toLowerCase());
    }
    out.add(int.parse(match.group(0)!));
    last = match.end;
  }
  if (last < text.length) {
    out.add(text.substring(last).toLowerCase());
  }
  return out;
}

// 解析器内部也要用 normToken；放在这里避免循环 import。
String normToken(Object? text) => (text ?? '')
    .toString()
    .replaceAll(RegExp(r'[^A-Za-z0-9]+'), '')
    .toUpperCase();
