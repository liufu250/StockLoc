/// 拍照识图的纯逻辑：提示词、AI 返回的 JSON 读取、标签文字归一化、重排移动过滤。
///
/// 规则对齐桌面端 `stockloc/ocr.py:parse_label` 与 `stockloc/ai_client.py`：
/// 模型只负责「读出标签原文 + 大概的料号/小类」，封装、耐压、备注等能本地推出来
/// 的字段由这里补，减少模型判断，也方便单测直接喂字符串。
///
/// 这个文件不依赖 Flutter。
library;

import 'dart:convert';

// ---------------- 标签文字 ----------------

final RegExp _packageRe =
    RegExp(r'(?<!\d)(0201|0402|0603|0805|1206|1210|2512)(?!\d)');
final RegExp _tolRe = RegExp(r'(?<![\d.])(\d+(?:\.\d+)?)\s*%');
final RegExp _voltRe =
    RegExp(r'(?<![\d.])(\d+(?:\.\d+)?)\s*V\b', caseSensitive: false);
final RegExp _capRe =
    RegExp(r'(?<![\d.])(\d+(?:\.\d+)?)\s*(pF|nF|uF|mF)\b', caseSensitive: false);
final RegExp _indRe =
    RegExp(r'(?<![\d.])(\d+(?:\.\d+)?)\s*(nH|uH|mH)\b', caseSensitive: false);
final RegExp _fuseRe =
    RegExp(r'(?<![\d.])(\d+(?:\.\d+)?)\s*A\b', caseSensitive: false);
final RegExp _ledRe = RegExp(r'\bLED[-\s]*([A-Za-z]+)\b', caseSensitive: false);
final RegExp _resCodeRe =
    RegExp(r'(?<![\d.])(\d+)([RrKkMm])(\d+)(?![\d.])');
final RegExp _resKRe = RegExp(
  r'(?<![\d.])(\d+(?:\.\d+)?)\s*([KkMm])(?:\s*(?:R|OHM))?',
  caseSensitive: false,
);
final RegExp _resRRe =
    RegExp(r'(?<![\d.])(\d+(?:\.\d+)?)\s*(?:R|OHM)\b', caseSensitive: false);
final RegExp _chineseRe = RegExp(r'[\u4e00-\u9fff]+');

/// 标签文字归一化：Ω→R、µ→u、「10,000」→「10.000」、数字间的 O/I/l 纠正。
String normalizeLabel(String raw) {
  var text = raw.replaceAll('Ω', 'R').replaceAll('Ω', 'R');
  text = text.replaceAll(RegExp(r'\bOHM\b', caseSensitive: false), 'R');
  text = text.replaceAll('µ', 'u').replaceAll('μ', 'u');
  text = text.replaceAll('，', ',');
  text = text.replaceAllMapped(RegExp(r'(?<=\d),(?=\d)'), (_) => '.');
  text = text.replaceAll(RegExp(r'\s+'), ' ').trim();
  text = text.replaceAllMapped(RegExp(r'(?<=\d)[Oo](?=\d)'), (_) => '0');
  text = text.replaceAllMapped(RegExp(r'(?<=\d)[Il](?=\d)'), (_) => '1');
  text = text.replaceAllMapped(RegExp(r'\b[Oo](?=\.?\d)'), (_) => '0');
  text = text.replaceAllMapped(RegExp(r'\b[Il](?=\.?\d)'), (_) => '1');
  return text;
}

String _trimNumber(String text) =>
    text.endsWith('.0') ? text.substring(0, text.length - 2) : text;

/// 一格标签原文拆出来的字段（与桌面 `parse_label` 同义）。
class ParsedLabel {
  const ParsedLabel({
    this.pn = '',
    this.name = '',
    this.spec = '',
    this.voltage = '',
    this.note = '',
  });

  final String pn;
  final String name;
  final String spec;
  final String voltage;
  final String note;
}

/// 把一格标签原文拆成料号、名称、封装、耐压/公差和备注。
ParsedLabel parseLabel(String raw) {
  final text = normalizeLabel(raw);
  var pn = '';
  var name = '';
  var spec = '';
  var voltage = '';
  var note = '';

  final pkg = _packageRe.firstMatch(text);
  if (pkg != null) spec = pkg.group(1)!;
  final throughHole = text.contains('直插') || text.contains('插件');
  if (throughHole && spec.isEmpty) spec = '直插';

  final volt = _voltRe.firstMatch(text);
  final tol = _tolRe.firstMatch(text);
  final annotations = <String>[
    if (volt != null) '${_trimNumber(volt.group(1)!)}V',
    if (tol != null) '${_trimNumber(tol.group(1)!)}%',
  ];
  voltage = annotations.join(' ');

  final led = _ledRe.firstMatch(text);
  final fuse = _fuseRe.firstMatch(text);
  final cap = _capRe.firstMatch(text);
  final ind = _indRe.firstMatch(text);
  final resK = _resKRe.firstMatch(text);
  final resR = _resRRe.firstMatch(text);
  final resCode = _resCodeRe.firstMatch(text);
  final upper = text.toUpperCase();

  if (led != null) {
    pn = 'LED-${led.group(1)!.toUpperCase()}';
    name = 'LED';
  } else if (cap != null) {
    final unit = switch (cap.group(2)!.toLowerCase()) {
      'pf' => 'pF',
      'nf' => 'nF',
      'mf' => 'mF',
      _ => 'uF',
    };
    final value = _trimNumber(cap.group(1)!);
    pn = '$value$unit';
    name = 'MLCC';
  } else if (ind != null) {
    final unit = switch (ind.group(2)!.toLowerCase()) {
      'nh' => 'nH',
      'mh' => 'mH',
      _ => 'uH',
    };
    final value = _trimNumber(ind.group(1)!);
    pn = '$value$unit';
    name = '贴片电感';
  } else if (resCode != null) {
    // 4K7 / 1M2 / 4R7 这类印在标签上的 K 码：原样保留，别截成 4K。
    pn = '${resCode.group(1)}${resCode.group(2)!.toUpperCase()}${resCode.group(3)}';
    name = '贴片电阻';
  } else if (resK != null) {
    final value = _trimNumber(resK.group(1)!);
    final unit = resK.group(2)!.toUpperCase();
    pn = '$value$unit';
    name = '贴片电阻';
  } else if (resR != null) {
    final value = _trimNumber(resR.group(1)!);
    pn = '${value}R';
    name = '贴片电阻';
  } else if (fuse != null) {
    pn = 'FUSE-${_trimNumber(fuse.group(1)!)}A';
    name = '保险丝';
  } else {
    name = _nameByKeyword(text, upper, throughHole);
  }

  final late = _lateNameByKeyword(text, upper, throughHole);
  if (late.isNotEmpty) name = late;

  final chinese = _chineseRe
      .allMatches(raw)
      .map((match) => match.group(0)!)
      .toList();
  if (chinese.isNotEmpty) note = chinese.join(' ');
  return ParsedLabel(pn: pn, name: name, spec: spec, voltage: voltage, note: note);
}

String _nameByKeyword(String text, String upper, bool throughHole) {
  if (text.contains('电阻')) return '贴片电阻';
  if (text.contains('电容')) return 'MLCC';
  if (text.contains('保险')) return '保险丝';
  if (upper.contains('LED')) return 'LED';
  if (upper.contains('MCU')) return 'MCU';
  if (upper.contains('IC') || text.contains('芯片')) return '芯片';
  return '';
}

/// 更具体的类别（与桌面 `parse_label` 的后半段同序，覆盖常见手写标签）。
String _lateNameByKeyword(String text, String upper, bool throughHole) {
  if (text.contains('自恢复') || upper.contains('PPTC')) return '自恢复保险丝';
  if (upper.contains('PTC') && text.contains('保险')) return '自恢复保险丝';
  if (upper.contains('PTC')) return 'PTC热敏电阻';
  if (upper.contains('NTC')) return 'NTC热敏电阻';
  if (text.contains('热敏')) return '热敏电阻';
  if (text.contains('压敏')) return '压敏电阻';
  if (text.contains('光敏电阻')) return '光敏电阻';
  if (text.contains('排阻')) return '排阻';
  if (text.contains('插件电阻') || text.contains('直插电阻')) return '插件电阻';
  if (throughHole && text.contains('独石')) return '直插独石电容(MLCC)';
  if (throughHole && (text.contains('铝电解') || text.contains('电解电容'))) {
    return '直插铝电解电容';
  }
  if (text.contains('插件电容') || text.contains('直插瓷片')) return '直插瓷片电容';
  if (text.contains('钽')) return '钽电容';
  if (text.contains('安规')) return '安规电容';
  if (upper.contains('CBB') || text.contains('聚丙烯')) return '聚丙烯膜电容(CBB)';
  if (text.contains('薄膜')) return '薄膜电容';
  if (text.contains('固态电容')) return '固态电容';
  if (text.contains('超级电容')) return '超级电容器';
  if (text.contains('可调电容')) return '可调电容';
  if (text.contains('排容')) return '排容';
  if (text.contains('云母')) return '云母和PTFE电容';
  if (text.contains('贴片') && (text.contains('铝电解') || text.contains('电解电容'))) {
    return '贴片型铝电解电容';
  }
  if (text.contains('铝电解') || text.contains('电解电容')) return '电解电容';
  if (text.contains('磁珠')) return '磁珠';
  if (text.contains('色环') || text.contains('插件电感') || text.contains('直插电感')) {
    return '色环 / 插件电感';
  }
  if (text.contains('功率电感')) return '功率电感';
  if (text.contains('一体成型')) return '一体成型电感';
  if (text.contains('电感')) return '贴片电感';
  if (text.contains('无源晶振')) return '无源晶振';
  if (text.contains('有源晶振')) return '有源晶振';
  if (text.contains('晶振') || text.contains('晶体')) return '晶振';
  if (text.contains('滤波器')) return '滤波器';
  if (upper.contains('LDO') || text.contains('线性稳压')) return '线性稳压器(LDO)';
  if (upper.contains('DCDC') || upper.contains('DC-DC') || text.contains('降压')) {
    return 'DC-DC电源芯片';
  }
  if (upper.contains('MOS')) return '场效应管(MOSFET)';
  if (text.contains('运放') || text.contains('运算放大')) return '运算放大器';
  if (text.contains('比较器')) return '比较器';
  if (text.contains('可调电阻') || text.contains('电位器')) return '可调电阻 / 电位器';
  if (text.contains('触摸') && (text.contains('芯片') || upper.contains('IC'))) {
    return '触摸芯片';
  }
  return '';
}

/// 料号归一化：Ω→R、µ→u、去掉多余空白。
String cleanPn(String value) => value
    .trim()
    .replaceAll('Ω', 'R')
    .replaceAll('Ω', 'R')
    .replaceAll('µ', 'u')
    .replaceAll('μ', 'u')
    .replaceAll(RegExp(r'\s+'), '');

// ---------------- 识图结果 ----------------

/// 照片里的一格：格位 + 读出来的字段。
class AiCell {
  const AiCell({
    required this.row,
    required this.col,
    this.raw = '',
    this.pn = '',
    this.name = '',
    this.spec = '',
    this.voltage = '',
    this.note = '',
    this.confidence = 0,
  });

  final int row;
  final int col;
  final String raw;
  final String pn;
  final String name;
  final String spec;
  final String voltage;
  final String note;
  final double confidence;

  AiCell copyWith({
    String? pn,
    String? name,
    String? spec,
    String? voltage,
    String? note,
  }) =>
      AiCell(
        row: row,
        col: col,
        raw: raw,
        pn: pn ?? this.pn,
        name: name ?? this.name,
        spec: spec ?? this.spec,
        voltage: voltage ?? this.voltage,
        note: note ?? this.note,
        confidence: confidence,
      );
}

/// 重排：一条已有格位应该挪到哪。
class AiMove {
  const AiMove({
    required this.id,
    required this.row,
    required this.col,
    this.photo = '',
  });

  /// 原格位的 `row,col`（与提示词里的 id 一致）。
  final String id;
  final int row;
  final int col;

  /// 照片上那一格的标签原文，方便人工核对。
  final String photo;
}

/// 松散标签照片里的一件元件（「拍照入待入库」用）。
class AiItem {
  const AiItem({
    this.pn = '',
    this.name = '',
    this.spec = '',
    this.voltage = '',
    this.note = '',
    this.qty,
    this.raw = '',
  });

  final String pn;
  final String name;
  final String spec;
  final String voltage;
  final String note;
  final double? qty;
  final String raw;

  AiItem copyWith({
    String? pn,
    String? name,
    String? spec,
    String? voltage,
    String? note,
    double? qty,
  }) =>
      AiItem(
        pn: pn ?? this.pn,
        name: name ?? this.name,
        spec: spec ?? this.spec,
        voltage: voltage ?? this.voltage,
        note: note ?? this.note,
        qty: qty ?? this.qty,
        raw: raw,
      );
}

// ---------------- 提示词 ----------------

const String _jsonHeader = '只返回 JSON，不要 Markdown、不要解释。';

/// 整盒识图：一次看完整张照片，返回四角 + 每格。
String cellPrompt({required int rows, required int cols}) => '''
你在读取电子元件库位盒照片。照片里是一个规则的行列格子盒，可能旋转、斜拍或透视。
$_jsonHeader
{"corners":[[x,y],[x,y],[x,y],[x,y]],"confidence":0.0,"cells":[{"row":0,"col":0,"raw":"标签原文","pn":"料号或型号","name":"","spec":"","voltage":"","note":"","confidence":0.8}]}
规则：
1. row/col 从 0 开始，只返回读得出内容的格子；空格和完全读不清的直接省略，不要占位。
2. raw 是标签原文；pn 只写值或型号（如 10K、100nF、SY8301ABC），不要带封装、耐压。
3. spec 是封装（0603、0805、LQFP48）；voltage 是耐压/额定电压（50V、16V）；note 放公差、极性、替代型号等其余标注。
4. name 只填你能确定的立创实际小类（如 贴片电阻、MLCC、稳压二极管、单片机(MCU / MPU / SOC)）；普通贴片电阻/电容/电感可以留空，程序会补。
5. 电阻值归一化：0.1Ω→0.1R、51Ω→51R、1KΩ→1K；电容 0.1uF→100nF。不要猜、不要补全，读不清的留空。
6. corners 顺序是左上、右上、右下、左下，坐标用整张照片 0~1 归一化比例；不要框托盘外沿，要框最外圈格子的边界；识别不出就给空数组 []。
这个盒子是 $rows 行 × $cols 列，共 ${rows * cols} 格。''';

/// 第一次输出被截断 / 为空时的短重试提示。
String retryCellPrompt({required int rows, required int cols}) => '''
你在读取电子元件库位盒照片。$_jsonHeader
{"corners":[[x,y],[x,y],[x,y],[x,y]],"confidence":0.0,"cells":[{"row":0,"col":0,"raw":"标签原文","pn":"料号或型号","name":"","spec":"","voltage":"","note":""}]}
row/col 从 0 开始；只返回有内容的格子；raw 是标签原文；pn 只写值或型号；name 只填确定的实际小类，不确定留空。
corners 顺序左上、右上、右下、左下，用整张照片 0~1 归一化比例。
这个盒子是 $rows 行 × $cols 列，共 ${rows * cols} 格。''';

/// 松散照片（包装袋、编带、订单小票）：逐件读元件，用于加入待入库。
String itemPrompt() => '''
照片里是买回来的电子元件（包装袋、编带、料盘或订单小票）。请逐件读出元件。
$_jsonHeader
{"items":[{"raw":"标签原文","pn":"料号或型号","name":"","spec":"0603","voltage":"50V","qty":10,"note":""}]}
规则：
1. 只返回照片里真实存在的元件；看不清或不是元件的商品直接省略。
2. pn 是料号、型号或值（如 10K、100nF、STM32F103C8T6、C25804），不要带封装；spec 是封装（0603、0805、LQFP48）。
3. qty 只有照片上明确写了数量才填数字，否则留空，不要猜。
4. name 只填确定的立创实际小类；不确定留空。
5. note 放公差、耐压之外的其余标注（极性、替代型号等），没有就留空。''';

/// 拍照重排：按照片给已有格位数据对位。
String reorderPrompt({
  required int rows,
  required int cols,
  required String entriesJson,
}) =>
    '''
你在核对电子元件库位盒：照片是这个盒子的实际摆放，数据库里的格位数据顺序被打乱了。
这个盒子是 $rows 行 × $cols 列，共 ${rows * cols} 格；row/col 从 0 开始，从左上角数起。
下面是数据库里的现有格位（id 就是 row,col；label 是盒子印刷的格位编号）：
$entriesJson
请逐条对照照片：每条格位数据应该属于照片里标签内容与它相同的那一格，把那个位置记下来。
$_jsonHeader
{"moves":[{"id":"0,0","row":1,"col":2,"photo":"10K 0805"}]}
规则：
1. 只返回能明确对上的格位；照片里看不清、或没有对应标签的，直接省略，不要猜。
2. row/col 必须在 0<=row<$rows、0<=col<$cols 内，两条记录不能指向同一格；id 原样带回。
3. photo 写照片上那一格的标签原文（便于人工核对），读不清就留空。
4. 格位本来就在正确位置时也照样返回。''';

// ---------------- 宽松 JSON ----------------

/// 从模型回复里抠出第一个完整的 JSON 对象/数组。
///
/// 模型经常带 ```json 围栏、前后解释或思考，不能直接 jsonDecode。
String? extractJson(String text) {
  var body = text;
  final fence =
      RegExp(r'```(?:json)?\s*([\s\S]*?)```').firstMatch(body);
  if (fence != null) body = fence.group(1)!;
  final start = body.indexOf(RegExp(r'[\[{]'));
  if (start < 0) return null;
  final first = body[start];
  final expectsObject = first == '{';
  var depth = 0;
  var inString = false;
  var escaped = false;
  for (var i = start; i < body.length; i++) {
    final ch = body[i];
    if (inString) {
      if (escaped) {
        escaped = false;
      } else if (ch == r'\') {
        escaped = true;
      } else if (ch == '"') {
        inString = false;
      }
      continue;
    }
    if (ch == '"') {
      inString = true;
      continue;
    }
    if (ch == '{' || ch == '[') depth++;
    if (ch == '}' || ch == ']') {
      depth--;
      if (depth == 0) {
        final piece = body.substring(start, i + 1);
        if (expectsObject == piece.startsWith('{')) return piece;
        return piece;
      }
    }
  }
  return null;
}

Object? decodeJsonLoose(String text) {
  final json = extractJson(text);
  if (json == null) return null;
  try {
    return jsonDecode(json);
  } catch (_) {
    return null;
  }
}

// ---------------- 解析：格位 ----------------

int? _intOf(Object? value) {
  if (value is int) return value;
  if (value is num) return value.toInt();
  return int.tryParse('${value ?? ''}'.trim());
}

double? _doubleOf(Object? value) {
  if (value is num) return value.toDouble();
  return double.tryParse('${value ?? ''}'.trim());
}

String _textOf(Object? value) => value == null ? '' : '$value'.trim();

/// 把模型返回的 `cells` 整理成有界的格位列表（越界、重复、空行都丢掉）。
List<AiCell> parseCells(
  Object? data, {
  required int rows,
  required int cols,
}) {
  final source = data is Map ? data['cells'] : data;
  if (source is! List) return const [];
  final byKey = <String, AiCell>{};
  for (final item in source) {
    final cell = _cellOf(item, rows: rows, cols: cols);
    if (cell == null) continue;
    byKey['${cell.row},${cell.col}'] = cell;
  }
  final cells = byKey.values.toList()
    ..sort((a, b) => a.row != b.row ? a.row - b.row : a.col - b.col);
  return cells;
}

AiCell? _cellOf(Object? item, {required int rows, required int cols}) {
  int? row;
  int? col;
  String raw = '';
  String pn = '';
  String name = '';
  String spec = '';
  String voltage = '';
  String note = '';
  double? confidence;

  if (item is List) {
    if (item.length < 3) return null;
    row = _intOf(item[0]);
    col = _intOf(item[1]);
    raw = _textOf(item[2]);
    if (item.length > 3) pn = _textOf(item[3]);
    if (item.length > 4) name = _textOf(item[4]);
    if (item.length > 5) spec = _textOf(item[5]);
    if (item.length > 6) voltage = _textOf(item[6]);
    if (item.length > 7) note = _textOf(item[7]);
  } else if (item is Map) {
    row = _intOf(item['row']);
    col = _intOf(item['col']);
    if (row == null || col == null) {
      final id = _textOf(item['id']);
      final parts = id.split(',');
      if (parts.length == 2) {
        row = _intOf(parts[0]);
        col = _intOf(parts[1]);
      }
    }
    raw = _textOf(item['raw']);
    pn = _textOf(item['pn']);
    name = _textOf(item['name']);
    spec = _textOf(item['spec']);
    voltage = _textOf(item['voltage']);
    note = _textOf(item['note']);
    confidence = _doubleOf(item['confidence']);
  } else {
    return null;
  }
  if (row == null || col == null) return null;
  if (row < 0 || row >= rows || col < 0 || col >= cols) return null;

  final parsed = parseLabel(raw);
  pn = cleanPn(pn);
  // 模型偶尔把封装写进料号（10K-0603），拆开。
  if (spec.isEmpty) {
    final dash = pn.lastIndexOf('-');
    if (dash > 0 && dash < pn.length - 1) {
      final tail = pn.substring(dash + 1);
      if (_packageRe.hasMatch(tail)) {
        spec = tail;
        pn = pn.substring(0, dash);
      }
    }
  }
  if (pn.isEmpty) pn = cleanPn(parsed.pn);
  if (spec.isEmpty) spec = parsed.spec;
  if (voltage.isEmpty) voltage = parsed.voltage;
  if (note.isEmpty) note = parsed.note;
  if (name.isEmpty) name = parsed.name;
  if (pn.isEmpty && name.isEmpty && raw.isEmpty) return null;

  return AiCell(
    row: row,
    col: col,
    raw: raw,
    pn: pn,
    name: name,
    spec: spec,
    voltage: voltage,
    note: note,
    confidence: (confidence ?? (raw.isEmpty ? 0 : 0.8)).clamp(0, 1).toDouble(),
  );
}

/// 照片四角（左上、右上、右下、左下），归一化 0~1。没有/不合法就返回 null。
List<(double, double)>? parseCorners(Object? data) {
  if (data is! Map) return null;
  final raw = data['corners'] ?? data['quad'];
  if (raw is! List || raw.length != 4) return null;
  final points = <(double, double)>[];
  for (final item in raw) {
    if (item is! List || item.length < 2) return null;
    final x = _doubleOf(item[0]);
    final y = _doubleOf(item[1]);
    if (x == null || y == null) return null;
    points.add((x, y));
  }
  return points;
}

/// 模型给出的整体置信度。
double parseConfidence(Object? data) {
  if (data is! Map) return 0;
  final value = _doubleOf(data['confidence']);
  if (value == null) return 0;
  return value.clamp(0, 1).toDouble();
}

// ---------------- 解析：松散元件 ----------------

/// 把模型返回的 `items` 整理成待入库候选。
List<AiItem> parseItems(Object? data) {
  final source = data is Map ? data['items'] ?? data['rows'] : data;
  if (source is! List) return const [];
  final out = <AiItem>[];
  for (final item in source) {
    if (item is! Map) continue;
    var pn = cleanPn(_textOf(item['pn']));
    final raw = _textOf(item['raw']);
    final parsed = parseLabel(raw);
    var spec = _textOf(item['spec']);
    var voltage = _textOf(item['voltage']);
    var name = _textOf(item['name']);
    var note = _textOf(item['note']);
    var qty = _doubleOf(item['qty']);
    if (spec.isEmpty) {
      final dash = pn.lastIndexOf('-');
      if (dash > 0 && dash < pn.length - 1) {
        final tail = pn.substring(dash + 1);
        if (_packageRe.hasMatch(tail)) {
          spec = tail;
          pn = pn.substring(0, dash);
        }
      }
    }
    if (pn.isEmpty) pn = cleanPn(parsed.pn);
    if (spec.isEmpty) spec = parsed.spec;
    if (voltage.isEmpty) voltage = parsed.voltage;
    if (name.isEmpty) name = parsed.name;
    if (note.isEmpty) note = parsed.note;
    if (pn.isEmpty) continue;
    if (qty != null && (!qty.isFinite || qty < 0)) qty = null;
    out.add(AiItem(
      pn: pn,
      name: name,
      spec: spec,
      voltage: voltage,
      note: note,
      qty: qty,
      raw: raw,
    ));
  }
  return out;
}

// ---------------- 解析：重排 ----------------

/// 校验模型给的对位结果：id 必须已知，row/col 合法且互不重复。
List<AiMove> parseMoves(
  Object? data, {
  required Set<String> knownIds,
  required int rows,
  required int cols,
}) {
  final source = data is Map ? data['moves'] : data;
  if (source is! List && source is! Map) return const [];
  final items = source is Map
      ? [
          for (final entry in source.entries)
            {'id': entry.key, ...?(entry.value is Map ? entry.value as Map : null)},
        ]
      : source;
  final seen = <String>{};
  final used = <String>{};
  final moves = <AiMove>[];
  for (final item in items) {
    if (item is! Map) continue;
    final id = _textOf(item['id']);
    if (!knownIds.contains(id) || seen.contains(id)) continue;
    final row = _intOf(item['row']);
    final col = _intOf(item['col']);
    if (row == null || col == null) continue;
    if (row < 0 || row >= rows || col < 0 || col >= cols) continue;
    final key = '$row,$col';
    if (used.contains(key)) continue;
    seen.add(id);
    used.add(key);
    moves.add(AiMove(
      id: id,
      row: row,
      col: col,
      photo: _textOf(item['photo']).isEmpty
          ? _textOf(item['raw'])
          : _textOf(item['photo']),
    ));
  }
  return moves;
}

/// 只保留目标空格、或目标格自己也会挪走的移动（与桌面 `_free_moves` 同义）。
///
/// [moves]：原格位 `row,col` → 目标 `row,col`；[occupied]：现在有料的格位。
Map<String, String> freeMoves(
  Map<String, String> moves,
  Set<String> occupied,
) {
  final accepted = Map<String, String>.from(moves);
  while (accepted.isNotEmpty) {
    final used = <String>{};
    final bad = <String>[];
    accepted.forEach((src, dst) {
      if (used.contains(dst) ||
          (occupied.contains(dst) && !accepted.containsKey(dst))) {
        bad.add(src);
      }
      used.add(dst);
    });
    if (bad.isEmpty) break;
    for (final src in bad) {
      accepted.remove(src);
    }
  }
  return accepted;
}
