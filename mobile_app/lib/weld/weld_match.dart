/// 焊接匹配：`stockloc/weld.py` 的 Dart 移植（只做纯数据逻辑）。
///
/// 对拍方式：`tests/vectors/build_weld_vectors.py` 用 Python 实现生成
/// `tests/vectors/weld_match_vectors.json`，Dart 测试逐条跑同一份 JSON。
/// 规则变化只能改这里和 Python 一侧，不能只改一边。
library;

import 'weld_bom.dart';

/// 本机库存里的一个库位（手机端字段取自本地 SQLite）。
class WeldSlot {
  const WeldSlot({
    required this.boxUid,
    required this.boxName,
    required this.row,
    required this.col,
    required this.label,
    required this.pn,
    this.qty,
    this.spec = '',
    this.name = '',
    this.unit = '',
    this.note = '',
    this.voltage = '',
  });

  final String boxUid;
  final String boxName;
  final int row;
  final int col;
  final String label;
  final String pn;
  final double? qty;
  final String spec;
  final String name;
  final String unit;
  final String note;
  final String voltage;

  String get locationText => label.isEmpty ? boxName : '$label · $boxName';

  bool samePlace(WeldSlot other) =>
      boxUid == other.boxUid &&
      row == other.row &&
      col == other.col &&
      pn == other.pn;

  bool samePlaceAs(String box, int r, int c) =>
      boxUid == box && row == r && col == c;
}

/// 没匹配上的行给出的候选库位（只给用户点，不自动用）。
class WeldSuggestion {
  const WeldSuggestion({
    required this.slot,
    required this.score,
    required this.why,
  });

  final WeldSlot slot;
  final double score;
  final String why;
}

class WeldMatchResult {
  const WeldMatchResult(this.slots, this.note);

  final List<WeldSlot> slots;
  final String note;

  static const empty = WeldMatchResult([], '');
}

/// 一行在库存里的匹配结果（UI 用）。
class WeldRowMatch {
  WeldRowMatch({
    required this.row,
    this.slots = const [],
    this.note = '',
    this.suggestions = const [],
    this.manual = false,
  });

  final WeldBomRow row;
  final List<WeldSlot> slots;
  final String note;
  final List<WeldSuggestion> suggestions;
  final bool manual;

  bool get matched => slots.isNotEmpty;

  WeldRowMatch copyWith({
    List<WeldSlot>? slots,
    String? note,
    List<WeldSuggestion>? suggestions,
    bool? manual,
  }) => WeldRowMatch(
    row: row,
    slots: slots ?? this.slots,
    note: note ?? this.note,
    suggestions: suggestions ?? this.suggestions,
    manual: manual ?? this.manual,
  );
}

// ---------------- 文本归一 / 封装 ----------------

const Map<String, String> _pkgAliases = {
  // 贴片尺寸：公制 → 英制
  '1005': '0402',
  '1608': '0603',
  '2012': '0805',
  '3216': '1206',
  '3225': '1210',
  '4532': '1812',
  '5025': '2010',
  '6432': '2512',
  // 二极管 / 三极管 / 小外形封装
  'SMA': 'SMA',
  'DO214AC': 'SMA',
  'SMB': 'SMB',
  'DO214AA': 'SMB',
  'SMC': 'SMC',
  'DO214AB': 'SMC',
  'SOD123': 'SOD123',
  'SOD323': 'SOD323',
  'SOD523': 'SOD523',
  'LL34': 'LL34',
  'SOT23': 'SOT23',
  'SOT233': 'SOT23',
  'SOT235': 'SOT235',
  'SOT236': 'SOT236',
  'SOT223': 'SOT223',
  'SOT89': 'SOT89',
  'SOT893': 'SOT89',
  'SC70': 'SC70',
  'SC705': 'SC705',
  'SC706': 'SC706',
  'MSOP10': 'MSOP10',
  'VSSOP10': 'MSOP10',
  'SOIC8': 'SOIC8',
  'SOIC16': 'SOIC16',
};

final RegExp _pkgSizeRe = RegExp(
  r'(?<!\d)(0201|0402|0603|0805|1206|1210|1812|2010|2512)(?!\d)',
);
final RegExp _noiseSuffixRe = RegExp(r'(详情|查看|更多)+$');
final RegExp _bracketRe = RegExp(r'[（(][^）)]*[）)]');

String plainText(Object? text) =>
    cleanText(text).replaceAll(_noiseSuffixRe, '').trim();

/// 封装比较键：优先封装别名（SOD-323/SOD323、0603/1608、SMA/DO-214AC），
/// 认不出来时退回「去掉分隔符的大写串」。
String packageKey(Object? text) {
  final key = packageLookup(text);
  if (key.isNotEmpty) return key;
  final raw = cleanText(text).replaceAll(_bracketRe, '').trim();
  final compact = normToken(raw);
  if (compact.length < 2 || RegExp(r'^\d+$').hasMatch(compact)) return '';
  return compact;
}

/// 从一段文字里认出标准封装键；认不出来返回空串。
String packageLookup(Object? text) {
  final raw = cleanText(text).replaceAll(_bracketRe, '').trim();
  if (raw.isEmpty) return '';
  final match = _pkgSizeRe.firstMatch(raw);
  if (match != null) {
    final size = match.group(1)!;
    return _pkgAliases[size] ?? size;
  }
  final key = normToken(raw);
  final alias = _pkgAliases[key];
  if (alias != null) return alias;
  final head = normToken(raw.split(RegExp(r'[_/,\s]+')).first);
  return _pkgAliases[head] ?? '';
}

String packageFromPn(Object? pn) => packageLookup(pn);

// ---------------- 型号 ----------------

const List<String> _modelPkgSuffixes = [
  'NOPB', 'ROHS', 'PBF', 'REEL', 'TRAY', 'TUBE', '13F', 'TRT', 'TR', //
  'WT', 'WS', 'DR', 'W', 'T', 'R', 'D', 'LF',
];

/// 长后缀先试；等长的保持声明顺序（Python sorted 稳定）。
final List<String> _modelSuffixOrder = _stableSorted(
  _modelPkgSuffixes,
  (a, b) => b.length.compareTo(a.length),
);

const List<String> _modelBrandPrefixes = ['JLCPCB', 'SZLCSC', 'LCSC', 'JLC'];

const List<String> _modelStripPrefixes = [
  'IC', 'MCU', 'MOS', 'D', 'LED', 'SW', 'XTAL', 'HDR', //
  'CON', 'FUSE', 'USB',
];

final RegExp _lcscCodeRe = RegExp(r'^C\d{4,}$');
final RegExp _lcscPrefixRe = RegExp(r'^C\d{4,}\s*,');

const Set<String> skipModels = {'GND', 'NC', 'DNP', 'NA', 'N/A', '测试点'};

/// 型号里的数字骨架：小数点留成 d，别让 4.7 和 47 混成一个。
String digitKey(Object? text) {
  final matches = RegExp(r'\d+(?:\.\d+)?')
      .allMatches((text ?? '').toString())
      .map((match) => match.group(0)!.replaceAll('.', 'd'));
  return matches.join();
}

/// 两个数字骨架是否算同一颗料：完全相同，或只差一段包装码。
bool digitsOk(String left, String right) {
  if (left.isEmpty || right.isEmpty) return false;
  if (left == right) return true;
  final short = left.length <= right.length ? left : right;
  final long = left.length <= right.length ? right : left;
  if (long.length - short.length > 4) return false;
  return long.startsWith(short) || long.endsWith(short);
}

/// 型号末尾的包装/封装码逐级剥掉，返回中间结果（含最后一层）。
List<String> stripModelSuffixes(String core) {
  final out = <String>[];
  var current = core;
  while (true) {
    var matched = false;
    for (final suffix in _modelSuffixOrder) {
      if (current.endsWith(suffix) && current.length - suffix.length >= 5) {
        current = current.substring(0, current.length - suffix.length);
        out.add(current);
        matched = true;
        break;
      }
    }
    if (!matched) return out;
  }
}

/// 型号主体：原样 + 去品牌前缀 + 去包装后缀，所有变体都留着做比较。
Set<String> modelCores(Object? text) {
  final value = plainText(text);
  if (_lcscPrefixRe.hasMatch(value)) return <String>{};
  final raw = normToken(value.replaceAll(RegExp(r',\s*\d+$'), ''));
  if (raw.isEmpty || _lcscCodeRe.hasMatch(raw)) return <String>{};
  var base = raw;
  for (final brand in _modelBrandPrefixes) {
    if (base.startsWith(brand) && base.length > brand.length + 2) {
      base = base.substring(brand.length);
      break;
    }
  }
  final variants = <String>{base};
  for (final prefix in _modelStripPrefixes) {
    if (base.startsWith(prefix) && base.length > prefix.length + 2) {
      variants.add(base.substring(prefix.length));
    }
  }
  final cores = <String>{...variants};
  for (final item in variants) {
    cores.addAll(stripModelSuffixes(item));
  }
  return cores.where((core) => core.length >= 3).toSet();
}

/// 短型号是否只是长型号的前半段（末尾多出的必须先是字母，也就是包装码）。
bool _contained(String short, String longer) {
  if (short.length < 5 || !longer.contains(short)) return false;
  final extra = longer.replaceFirst(short, '');
  return extra.isNotEmpty &&
      extra.length <= 4 &&
      RegExp(r'^[A-Za-z]').hasMatch(extra);
}

// ---------------- 阻容值 ----------------

const Set<String> _nonPassivePrefixes = {
  'L',
  'D',
  'LED',
  'XTAL',
  'FUSE',
  'SW',
  'CON',
  'HDR',
  'USB',
  'MOS',
  'IC',
  'MCU',
  'RELAY',
  'BUZZER',
  'FAN',
  'DC',
  'WIRE',
  'CABLE',
  'CASE',
  'TAPE',
  'HEAT',
  'THERMO',
  'BAT',
  'NUT',
  'WASH',
  'STDOFF',
  'SCR',
  'MAGNET',
  'SPRING',
  'SOCKET',
  'FOAM',
  'LABEL',
  'TIE',
  'SHRINK',
  'KNURL',
  'PIN',
  'ANT',
  'MODULE',
  'MIC',
  'SPK',
  'MOTOR',
  'FPC',
  'KEY',
  'TP',
  'TEST',
  'MH',
  'HOLE',
};

const Map<String, double> _resMult = {'R': 1.0, 'K': 1e3, 'M': 1e6};
const Map<String, double> _capMult = {
  'p': 1e-12,
  'n': 1e-9,
  'u': 1e-6,
  'm': 1e-3,
};

final RegExp _resFullRe = RegExp(
  r'^(\d+(?:\.\d+)?)([RKM])(\d+)?R?$',
  caseSensitive: false,
);
final RegExp _capFullRe = RegExp(
  r'^(\d+(?:\.\d+)?)([pnum])F?$',
  caseSensitive: false,
);
final RegExp _resAnyRe = RegExp(
  r'(?<![A-Za-z0-9_])(\d+(?:\.\d+)?)([RKM])(\d+)?(?![A-Za-z0-9_])',
  caseSensitive: false,
);
final RegExp _capAnyRe = RegExp(
  r'(?<![A-Za-z0-9_])(\d+(?:\.\d+)?)([pnum])F?(?![A-Za-z0-9_])',
  caseSensitive: false,
);
final RegExp _prefixRe = RegExp(r'^\s*([A-Za-z]+)\s*[-_]');
final RegExp _trimParensRe = RegExp(r'^[()（）\[\]【】]+|[()（）\[\]【】]+$');

bool _isZeroText(String text) =>
    text == '0' || text == '0R' || text == '0\u03A9' || text == '0\u2126';

/// 从 BOM 的参数列读电阻/电容值；只接受完整的一个值，避免误读型号。
({String kind, double value})? parsePassiveText(Object? text) {
  var raw = plainText(text);
  raw = raw
      .replaceAll('\u03A9', 'R')
      .replaceAll('\u2126', 'R')
      .replaceAll('\u00B5', 'u')
      .replaceAll('\u03BC', 'u');
  for (var token in raw.split(RegExp(r'[\s,，;；/@]+'))) {
    token = token.replaceAll(_trimParensRe, '');
    if (token.isEmpty) continue;
    final res = _resFullRe.firstMatch(token);
    if (res != null) {
      return (
        kind: 'R',
        value: _resValue(res.group(1)!, res.group(2)!, res.group(3)),
      );
    }
    final cap = _capFullRe.firstMatch(token);
    if (cap != null) {
      return (
        kind: 'C',
        value:
            double.parse(cap.group(1)!) *
            _capMult[cap.group(2)!.toLowerCase()]!,
      );
    }
  }
  return null;
}

double _resValue(String num, String unit, String? frac) {
  final base = frac == null ? double.parse(num) : double.parse('$num.$frac');
  return base * _resMult[unit.toUpperCase()]!;
}

final RegExp _dielectricRe = RegExp(
  r'\b(X5R|X6S|X7R|X7S|X8R|C0G|NP0|Y5V|Z5U)\b',
  caseSensitive: false,
);
final RegExp _toleranceRe = RegExp(
  r'(?:±|\+/-|\+-)\s*\d+(?:\.\d+)?\s*%|(?<![A-Za-z0-9])\d+(?:\.\d+)?\s*%',
);

/// 参数里写了但不参与匹配的信息：介质、容差。
List<String> passiveTraits(Object? value, Object? model) {
  final blob = '${cleanText(value)} ${cleanText(model)}';
  final traits = <String>[];
  final dielectric = _dielectricRe.firstMatch(blob);
  if (dielectric != null) {
    traits.add('介质 ${dielectric.group(1)!.toUpperCase()}');
  }
  final tolerance = _toleranceRe.firstMatch(blob);
  if (tolerance != null) {
    traits.add('容差 ${tolerance.group(0)!.replaceAll(' ', '')}');
  }
  return traits;
}

String _prefixOf(String pn) {
  final match = _prefixRe.firstMatch(pn);
  return match == null ? '' : match.group(1)!.toUpperCase();
}

/// 从料号里读电阻/电容值和类型；带 L-/IC- 等前缀的料不按阻容处理。
({String kind, double value})? passiveFromPn(String pn) {
  final prefix = _prefixOf(pn);
  if (_nonPassivePrefixes.contains(prefix)) return null;
  final kind = (prefix == 'R' || prefix == 'C') ? prefix : '';
  var text = pn
      .replaceAll('\u03A9', 'R')
      .replaceAll('\u2126', 'R')
      .replaceAll('\u00B5', 'u')
      .replaceAll('\u03BC', 'u');
  final res = _resAnyRe.firstMatch(text);
  final cap = _capAnyRe.firstMatch(text);
  if (res != null) {
    final value = _resValue(res.group(1)!, res.group(2)!, res.group(3));
    if (kind.isEmpty || kind == 'R') return (kind: 'R', value: value);
  }
  if (cap != null) {
    final value =
        double.parse(cap.group(1)!) * _capMult[cap.group(2)!.toLowerCase()]!;
    if (kind.isEmpty || kind == 'C') return (kind: 'C', value: value);
  }
  return null;
}

// ---------------- 库存索引 ----------------

class WeldPartEntry {
  WeldPartEntry({
    required this.pn,
    required this.slots,
    required this.kind,
    required this.value,
    required this.package,
    required this.cores,
    required this.digits,
  });

  final String pn;
  final List<WeldSlot> slots;
  final String kind;
  final double? value;
  final String package;
  final Set<String> cores;
  final String digits;
}

/// 把库存格位按料号聚合，按参数/封装或型号找最可能的库位。
class WeldInventoryIndex {
  WeldInventoryIndex(List<WeldSlot> slots) {
    final groups = <String, List<WeldSlot>>{};
    for (final slot in slots) {
      if (slot.pn.trim().isEmpty) continue;
      final package = packageKey(slot.spec).isNotEmpty
          ? packageKey(slot.spec)
          : packageFromPn(slot.pn);
      groups.putIfAbsent('${slot.pn}\u0001$package', () => []).add(slot);
    }
    for (final group in groups.values) {
      final pn = group.first.pn;
      final package = packageKey(group.first.spec).isNotEmpty
          ? packageKey(group.first.spec)
          : packageFromPn(group.first.pn);
      final parsed = passiveFromPn(pn);
      entries.add(
        WeldPartEntry(
          pn: pn,
          slots: group,
          kind: parsed?.kind ?? '',
          value: parsed?.value,
          package: package,
          cores: modelCores(pn),
          digits: digitKey(plainText(pn)),
        ),
      );
    }
  }

  final List<WeldPartEntry> entries = [];
  final Map<String, List<WeldSuggestion>> _suggestCache = {};

  static ({String kind, double value})? _rowPassive(WeldBomRow row) {
    var passive = parsePassiveText(row.value);
    if (passive == null && _isZeroText(plainText(row.value))) {
      if (RegExp(r'^\s*R', caseSensitive: false).hasMatch(row.footprint)) {
        passive = (kind: 'R', value: 0.0);
      }
    }
    passive ??= parsePassiveText(row.model);
    return passive;
  }

  static bool _sameValue(double left, double right) =>
      (left - right).abs() <= _max(1e-12, right.abs() * 1e-9);

  WeldMatchResult match(WeldBomRow row) {
    final passive = _matchPassive(row);
    if (passive.slots.isNotEmpty) return passive;
    if (_rowPassive(row) != null) {
      // 参数是阻容值：封装对不上就是没货，别退到型号匹配乱认
      return WeldMatchResult(const [], passive.note);
    }
    return _matchModel(row);
  }

  WeldMatchResult _matchPassive(WeldBomRow row) {
    final passive = _rowPassive(row);
    if (passive == null) return WeldMatchResult.empty;
    final kind = passive.kind;
    final value = passive.value;
    var candidates = entries
        .where(
          (entry) =>
              entry.kind == kind &&
              entry.value != null &&
              _sameValue(entry.value!, value),
        )
        .toList();
    if (candidates.isEmpty) return WeldMatchResult.empty;
    final package = packageKey(row.footprint);
    if (package.isNotEmpty) {
      final exact = candidates
          .where((entry) => entry.package == package)
          .toList();
      if (exact.isNotEmpty) {
        candidates = exact;
      } else {
        candidates = candidates
            .where((entry) => entry.package.isEmpty)
            .toList();
      }
    }
    if (candidates.isEmpty) return WeldMatchResult.empty;
    final packages = candidates
        .map((entry) => entry.package)
        .where((item) => item.isNotEmpty)
        .toSet();
    final notes = <String>[if (packages.length > 1) '同值多封装'];
    final traits = passiveTraits(row.value, row.model);
    if (traits.isNotEmpty) notes.add('${traits.join('、')}（未参与匹配）');
    return WeldMatchResult([
      for (final entry in candidates) ...entry.slots,
    ], notes.join('；'));
  }

  WeldMatchResult _matchModel(WeldBomRow row) {
    final variants = <({String origin, Set<String> cores, String digits})>[];
    for (final text in [row.model, row.value]) {
      final origin = normToken(plainText(text));
      if (origin.length < 3 || skipModels.contains(origin)) continue;
      final cores = modelCores(text);
      if (cores.isNotEmpty) {
        variants.add((
          origin: origin,
          cores: cores,
          digits: digitKey(plainText(text)),
        ));
      }
    }
    if (variants.isEmpty) return WeldMatchResult.empty;
    final package = packageKey(row.footprint);
    var bestScore = 0;
    var best = <WeldPartEntry>[];
    var reason = '';
    for (final entry in entries) {
      // 阻容走值匹配；万一参数没读出来，也别把电阻当芯片认
      if (entry.kind.isNotEmpty) continue;
      if (!variants.any((v) => digitsOk(entry.digits, v.digits))) {
        // 数字骨架对不上（SS14/SS34、LM358/LM393、1A/3A…）一律不认
        continue;
      }
      if (package.isNotEmpty &&
          entry.package.isNotEmpty &&
          entry.package != package) {
        // 封装不同：只作为候选给用户确认，不自动匹配
        continue;
      }
      var score = 0;
      var why = '';
      for (final variant in variants) {
        for (final core in _sortedCores(variant.cores, variant.origin)) {
          if (entry.cores.contains(core)) {
            if (score < 100) {
              score = 100;
              why = core == variant.origin
                  ? ''
                  : '型号归一 ${variant.origin}→$core';
            }
            continue;
          }
          if (score >= 100) continue;
          for (final other in entry.cores) {
            if (_contained(core, other) || _contained(other, core)) {
              if (score < 70) {
                score = 70;
                why = '型号相近 $core/$other';
              }
            }
          }
        }
      }
      if (score == 0) continue;
      if (score > bestScore) {
        bestScore = score;
        best = [entry];
        reason = why;
      } else if (score == bestScore) {
        best.add(entry);
      }
    }
    if (bestScore < 70) return WeldMatchResult.empty;
    final base = best.length > 1 ? '同型号多料号' : '';
    final note = [
      if (base.isNotEmpty) base,
      if (reason.isNotEmpty) reason,
    ].join('；');
    return WeldMatchResult([for (final entry in best) ...entry.slots], note);
  }

  /// 没匹配上的行：在库存里找最像的几个库位，只给用户点，不自动用。
  List<WeldSuggestion> suggest(WeldBomRow row, {int limit = 3}) {
    final key =
        '${plainText(row.value)}\u0001${plainText(row.model)}'
        '\u0001${plainText(row.footprint)}';
    final cached = _suggestCache[key];
    final found =
        cached ??
        (_rowPassive(row) != null ? _suggestPassive(row) : _suggestModel(row));
    _suggestCache[key] = found;
    return found.take(limit).toList();
  }

  List<WeldSuggestion> _suggestPassive(WeldBomRow row) {
    final passive = _rowPassive(row);
    if (passive == null) return const [];
    final kind = passive.kind;
    final value = passive.value;
    final package = packageKey(row.footprint);
    final out = <WeldSuggestion>[];
    final seen = <String>{};
    for (final entry in entries) {
      if (entry.kind != kind || entry.value == null) continue;
      if (!_sameValue(entry.value!, value)) continue;
      if (seen.contains(entry.pn)) continue;
      if (package.isNotEmpty &&
          entry.package.isNotEmpty &&
          entry.package == package) {
        // 封装也对得上，正常匹配就该命中，不该走到这里
        continue;
      }
      String why;
      double score;
      if (package.isNotEmpty && entry.package.isNotEmpty) {
        why = '同值但封装不同（BOM ${row.footprint} / 库存 ${entry.package}）';
        score = 0.60;
      } else {
        why = '同值，库存没登记封装';
        score = 0.70;
      }
      seen.add(entry.pn);
      out.add(WeldSuggestion(slot: entry.slots.first, score: score, why: why));
    }
    return _stableSorted(out, (a, b) => b.score.compareTo(a.score));
  }

  List<WeldSuggestion> _suggestModel(WeldBomRow row) {
    final variants = <({String origin, Set<String> cores, String digits})>[];
    for (final text in [row.model, row.value]) {
      final origin = normToken(plainText(text));
      final cores = modelCores(text).where((core) => core.length >= 4).toSet();
      if (cores.isEmpty || skipModels.contains(origin)) continue;
      variants.add((
        origin: origin,
        cores: cores,
        digits: digitKey(plainText(text)),
      ));
    }
    if (variants.isEmpty) return const [];
    final package = packageKey(row.footprint);
    final ranked =
        <String, ({WeldSlot slot, double rank, double score, String why})>{};
    for (final entry in entries) {
      if (entry.kind.isNotEmpty || entry.cores.isEmpty) continue;
      if (!variants.any((v) => digitsOk(entry.digits, v.digits))) continue;
      var score = 0.0;
      for (final variant in variants) {
        for (final core in variant.cores) {
          for (final other in entry.cores) {
            if (other.length < 4) continue;
            final ratio = sequenceRatio(core, other);
            if (ratio > score) score = ratio;
          }
        }
      }
      if (score < 0.80) continue;
      String why;
      double rank;
      if (package.isNotEmpty && entry.package.isNotEmpty) {
        final pkgOk = entry.package == package;
        why = pkgOk
            ? '型号相似 ${_fixed2(score)}，封装一致'
            : '型号相似 ${_fixed2(score)}，封装不同（BOM ${row.footprint} / 库存 ${entry.package}）';
        rank = score + (pkgOk ? 0.03 : -0.03);
      } else {
        why = '型号相似 ${_fixed2(score)}，封装未登记';
        rank = score;
      }
      final old = ranked[entry.pn];
      if (old == null || rank > old.rank) {
        ranked[entry.pn] = (
          slot: entry.slots.first,
          rank: rank,
          score: score,
          why: why,
        );
      }
    }
    final ordered = _stableSorted(ranked.values.toList(), (a, b) {
      final byRank = b.rank.compareTo(a.rank);
      return byRank != 0 ? byRank : b.score.compareTo(a.score);
    });
    return [
      for (final item in ordered)
        WeldSuggestion(
          slot: item.slot,
          score: _round2(item.score),
          why: item.why,
        ),
    ];
  }
}

// ---------------- difflib.SequenceMatcher.ratio() ----------------

/// Python `difflib.SequenceMatcher(None, a, b).ratio()` 的移植。
///
/// 字符串都很短（型号 < 200 字符），不会触发 difflib 的 autojunk。
double sequenceRatio(String a, String b) {
  final left = a.runes.toList();
  final right = b.runes.toList();
  final total = left.length + right.length;
  if (total == 0) return 1.0;
  final matches = _matchingSize(left, right);
  return 2.0 * matches / total;
}

int _matchingSize(List<int> a, List<int> b) {
  final positions = <int, List<int>>{};
  for (var j = 0; j < b.length; j++) {
    positions.putIfAbsent(b[j], () => []).add(j);
  }
  var total = 0;
  final queue = <List<int>>[
    [0, a.length, 0, b.length],
  ];
  while (queue.isNotEmpty) {
    final region = queue.removeLast();
    final alo = region[0], ahi = region[1], blo = region[2], bhi = region[3];
    final best = _longestMatch(a, b, positions, alo, ahi, blo, bhi);
    if (best.size > 0) {
      total += best.size;
      if (alo < best.a && blo < best.b) {
        queue.add([alo, best.a, blo, best.b]);
      }
      final aEnd = best.a + best.size;
      final bEnd = best.b + best.size;
      if (aEnd < ahi && bEnd < bhi) {
        queue.add([aEnd, ahi, bEnd, bhi]);
      }
    }
  }
  return total;
}

({int a, int b, int size}) _longestMatch(
  List<int> a,
  List<int> b,
  Map<int, List<int>> positions,
  int alo,
  int ahi,
  int blo,
  int bhi,
) {
  var bestA = alo, bestB = blo, bestSize = 0;
  var previous = <int, int>{};
  for (var i = alo; i < ahi; i++) {
    final current = <int, int>{};
    for (final j in positions[a[i]] ?? const <int>[]) {
      if (j < blo) continue;
      if (j >= bhi) break;
      final size = (previous[j - 1] ?? 0) + 1;
      current[j] = size;
      if (size > bestSize) {
        bestA = i - size + 1;
        bestB = j - size + 1;
        bestSize = size;
      }
    }
    previous = current;
  }
  // 往前/往后把紧挨着的相同字符也算进来（没有 junk 元素）
  while (bestA > alo && bestB > blo && a[bestA - 1] == b[bestB - 1]) {
    bestA--;
    bestB--;
    bestSize++;
  }
  while (bestA + bestSize < ahi &&
      bestB + bestSize < bhi &&
      a[bestA + bestSize] == b[bestB + bestSize]) {
    bestSize++;
  }
  return (a: bestA, b: bestB, size: bestSize);
}

// ---------------- 小工具 ----------------

List<String> _sortedCores(Set<String> cores, String origin) =>
    _stableSorted(cores.toList(), (a, b) {
      final left = a == origin ? 0 : 1;
      final right = b == origin ? 0 : 1;
      if (left != right) return left.compareTo(right);
      final byLength = a.length.compareTo(b.length);
      // Python 这里用 set 的迭代顺序，不稳定；Dart 用字典序把平局定死，
      // 只有「多个同长度 core 同时命中」时说明文字可能和 Python 不同。
      return byLength != 0 ? byLength : a.compareTo(b);
    });

List<T> _stableSorted<T>(List<T> items, int Function(T a, T b) compare) {
  final indexed = [for (var i = 0; i < items.length; i++) (i, items[i])];
  indexed.sort((a, b) {
    final result = compare(a.$2, b.$2);
    return result != 0 ? result : a.$1.compareTo(b.$1);
  });
  return [for (final item in indexed) item.$2];
}

double _max(double a, double b) => a > b ? a : b;

double _round2(double value) => (value * 100).roundToDouble() / 100;

/// Python `f"{value:.2f}"`（四舍五入到 2 位，用于说明文字）。
String _fixed2(double value) => value.toStringAsFixed(2);
