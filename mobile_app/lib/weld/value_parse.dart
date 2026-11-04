/// 元件值的简写 / 编码解析（只做纯逻辑，不依赖 Flutter）。
///
/// 同一个字符串可能有多解：`104` 既是 100nF 电容也是 100kΩ 电阻，所以解析结果
/// 永远是一组候选值，比较时按基础单位（F / Ω / H）用相对误差 ≤ 0.05% 判断。
library;

enum ValueKind { capacitance, resistance, inductance }

class ParsedValue {
  const ParsedValue(this.base, this.kind);

  /// 基础单位下的数值：F / Ω / H
  final double base;
  final ValueKind kind;

  @override
  String toString() => '${formatValue(this)} ($kind)';

  @override
  bool operator ==(Object other) =>
      other is ParsedValue &&
      other.kind == kind &&
      (other.base - base).abs() <= _epsilon(base, other.base);

  @override
  int get hashCode => Object.hash(kind, base.toStringAsFixed(12));
}

/// 相对误差 0.05%（0 附近用绝对误差兜住）
///
/// 比 0.5% 更严：`1002`（10kΩ / 1002Ω）不会再顺带命中 1kΩ。
const double _relTolerance = 0.0005;

double _epsilon(double a, double b) {
  final scale = a.abs() > b.abs() ? a.abs() : b.abs();
  if (scale < 1e-18) return 1e-18;
  return scale * _relTolerance;
}

/// 常见封装（含英制/公制），这些值不能被当成「值」去匹配。
const Set<String> _footprints = {
  '0201', '0402', '0603', '0805', '1206', '1210', '1812', '2010', '2512',
  '1005', '1608', '2012', '3216', '3225', '4532', '5025', '6432',
  'sot23', 'sot223', 'sot89', 'sod123', 'sod323', 'sod523', 'sma', 'smb',
  'smc', 'dip8', 'sop8', 'soic8', 'tssop8', 'qfn16', 'lqfp32', 'bga',
};

bool looksLikeFootprint(String raw) =>
    _footprints.contains(raw.trim().toLowerCase());

// ---------------- 解析 ----------------

const Map<String, ValueKind> _kindWords = {
  '电容': ValueKind.capacitance,
  '容值': ValueKind.capacitance,
  '电阻': ValueKind.resistance,
  '阻值': ValueKind.resistance,
  '电感': ValueKind.inductance,
};

const List<String> _noiseWords = ['贴片', '插件', '元件', '参数'];

/// 拆出分类提示，并去掉中文与杂字。
({String text, ValueKind? kind}) _clean(String raw) {
  var text = raw.trim();
  ValueKind? hint;
  for (final entry in _kindWords.entries) {
    if (text.contains(entry.key)) {
      hint ??= entry.value;
      text = text.replaceAll(entry.key, '');
    }
  }
  for (final word in _noiseWords) {
    text = text.replaceAll(word, '');
  }
  text = text
      .replaceAll('µ', 'u')
      .replaceAll('μ', 'u')
      .replaceAll('Ω', 'R')
      .replaceAll(RegExp(r'[\s·,，;；±%*"“”]'), '')
      .toUpperCase();
  return (text: text, kind: hint);
}

const Map<String, double> _multipliers = {
  'P': 1e-12,
  'N': 1e-9,
  'U': 1e-6,
  'K': 1e3,
  'M': 1e6,
  'G': 1e9,
};

const Map<String, double> _bigPrefix = {
  'K': 1e3,
  'M': 1e6,
  'G': 1e9,
};

List<ParsedValue> parseValue(String raw) {
  final cleaned = _clean(raw);
  final text = cleaned.text;
  if (text.isEmpty) return const [];
  final hint = cleaned.kind;

  final out = <ParsedValue>[];
  void add(double base, ValueKind kind) {
    if (base.isNaN || base.isInfinite || base < 0) return;
    final value = ParsedValue(base, kind);
    if (!out.any((v) => v.kind == kind && v == value)) out.add(value);
  }

  // 4R7 / 3K3 / 1M2：字母当小数点
  final sep = RegExp(r'^(\d+)([RKM])(\d+)$').firstMatch(text);
  if (sep != null) {
    final whole = sep.group(1)!;
    final mark = sep.group(2)!;
    final frac = sep.group(3)!;
    final number = double.parse('$whole.$frac');
    final base = number * (mark == 'R' ? 1.0 : _bigPrefix[mark]!);
    if (mark == 'R') {
      add(base, ValueKind.resistance);
    } else {
      add(base, ValueKind.resistance);
    }
  }

  if (out.isEmpty) {
    // 3 位编码：104 → 100nF（电容）+ 100kΩ（电阻）
    if (RegExp(r'^\d{3}$').hasMatch(text)) {
      final digits = text.split('').map(int.parse).toList();
      final base = (digits[0] * 10 + digits[1]) * _pow10(digits[2]);
      add(base * 1e-12, ValueKind.capacitance);
      add(base.toDouble(), ValueKind.resistance);
    }
    // 4 位编码：1002 → 10kΩ；同时保留裸数值 1002Ω
    if (RegExp(r'^\d{4}$').hasMatch(text)) {
      final digits = text.split('').map(int.parse).toList();
      final coded =
          (digits[0] * 100 + digits[1] * 10 + digits[2]) * _pow10(digits[3]);
      add(coded.toDouble(), ValueKind.resistance);
    }
    // 普通写法：100n / 100nF / 0.1uF / 4.7k / 0R / 3400
    final plain = RegExp(
      r'^(\d*\.?\d+)([PNUMKGR])?(F|R|H|OHM)?$',
    ).firstMatch(text);
    if (plain != null) {
      final number = double.parse(plain.group(1)!);
      final prefix = plain.group(2);
      final unit = plain.group(3);
      // `0R` / `0.1R`：R 既是单位也是「小数点前的单位」
      final ohmMark = prefix == 'R';
      final mult = prefix == null || ohmMark ? 1.0 : _multipliers[prefix]!;
      final base = number * mult;
      if (unit == 'F') {
        add(base, ValueKind.capacitance);
      } else if (unit == 'R' || unit == 'OHM' || ohmMark) {
        add(base, ValueKind.resistance);
      } else if (unit == 'H') {
        add(base, ValueKind.inductance);
      } else if (prefix == null) {
        // 裸数字：Ω / F / H 都产出一份
        add(base, ValueKind.resistance);
        add(base, ValueKind.capacitance);
        add(base, ValueKind.inductance);
      } else if (_bigPrefix.containsKey(prefix)) {
        add(base, ValueKind.resistance);
      } else {
        // p / n / u / m：默认按电容理解（电感也有，但焊接 BOM 里极少）
        add(base, ValueKind.capacitance);
        add(base, ValueKind.inductance);
      }
    }
  }

  if (hint == null) return out;
  final filtered = [for (final v in out) if (v.kind == hint) v];
  return filtered;
}

double _pow10(int exponent) {
  var result = 1.0;
  for (var i = 0; i < exponent; i++) {
    result *= 10;
  }
  return result;
}

// ---------------- 比较 / 显示 ----------------

/// 两个值的候选集合是否有交集（相对误差 0.05%）。
bool valuesMatch(String a, String b) {
  final left = parseValue(a);
  final right = parseValue(b);
  if (left.isEmpty || right.isEmpty) return false;
  for (final l in left) {
    for (final r in right) {
      if (l.kind != r.kind) continue;
      final scale = l.base.abs() > r.base.abs() ? l.base.abs() : r.base.abs();
      if (scale < 1e-18) return true;
      if ((l.base - r.base).abs() <= scale * _relTolerance) return true;
    }
  }
  return false;
}

/// 搜索用：查询串（可能带空格 / 中文分类词）是否命中这一行的值。
///
/// 封装号（0603 等）不参与值匹配。
bool searchMatchesValue(String query, String rowValue) {
  final trimmed = query.trim();
  if (trimmed.isEmpty) return false;
  if (looksLikeFootprint(trimmed)) return false;
  // 整串能解析就用整串（`104 电容` 会先被清成 `104` 并带上分类）
  final whole = parseValue(trimmed);
  if (whole.isNotEmpty) return valuesMatch(trimmed, rowValue);
  // 否则按词取「任一命中」
  final tokens = trimmed.split(RegExp(r'[\s·,，;；]+'));
  for (final token in tokens) {
    if (token.isEmpty || looksLikeFootprint(token)) continue;
    if (parseValue(token).isEmpty) continue;
    if (valuesMatch(token, rowValue)) return true;
  }
  return false;
}

/// 归一化后的显示：`100nF` / `100kΩ` / `4.7Ω` / `3.4kΩ`。
String formatValue(ParsedValue value) => formatBase(value.base, value.kind);

String formatBase(double base, ValueKind kind) {
  final unit = switch (kind) {
    ValueKind.capacitance => 'F',
    ValueKind.resistance => 'Ω',
    ValueKind.inductance => 'H',
  };
  if (base == 0) return '0$unit';
  const steps = <(double, String)>[
    (1e9, 'G'),
    (1e6, 'M'),
    (1e3, 'k'),
    (1.0, ''),
    (1e-3, 'm'),
    (1e-6, 'u'),
    (1e-9, 'n'),
    (1e-12, 'p'),
  ];
  for (final step in steps) {
    if (base >= step.$1) {
      return '${_trim(base / step.$1)}${step.$2}$unit';
    }
  }
  return '${_trim(base * 1e15)}f$unit';
}

String _trim(double v) {
  if (v.abs() >= 100) return v.toStringAsFixed(0);
  if (v.abs() >= 10) return _strip(v.toStringAsFixed(1));
  return _strip(v.toStringAsFixed(2));
}

String _strip(String s) {
  if (!s.contains('.')) return s;
  var out = s;
  while (out.endsWith('0')) {
    out = out.substring(0, out.length - 1);
  }
  if (out.endsWith('.')) out = out.substring(0, out.length - 1);
  return out;
}

/// 查询里是否给出了分类（`104电容` → 电容）。
ValueKind? kindHintOf(String raw) => _clean(raw).kind;
