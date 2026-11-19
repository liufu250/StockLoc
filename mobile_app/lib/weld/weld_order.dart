/// 「推荐焊接顺序」的封装 → 尺寸秩。
///
/// 规则（用户定的工艺顺序，不是电气规则）：
/// 0 0201 → 1 0402 → 2 0603 → 3 0805 → 4 1206 → 5 1210 → 6 1812 →
/// 7 2010 → 8 2512 → 9 小信号管 → 10 中等 IC → 11 大 IC → 12 插件 →
/// 13 大件 / 模块（BGA、屏蔽罩、大连接器、模组）。
///
/// 公制/英制尺寸码按 `stockloc/weld.py` 的 `PKG_ALIASES` 互认：
/// 1005→0402、1608→0603、2012→0805、3216→1206、3225→1210、4532→1812、
/// 5025→2010、6432→2512。`0201` 没有公制别名——公制 0603 就是英制 0201，
/// 但 BOM 里写 `0603` 几乎都是英制 0603，硬把这些并到 0201 会排错顺序。
library;

import 'weld_bom.dart';
import 'weld_match.dart';

/// 尺寸秩的组标题。
const List<String> weldRankLabels = [
  '0201',
  '0402',
  '0603',
  '0805',
  '1206',
  '1210',
  '1812',
  '2010',
  '2512',
  '小信号管',
  '中等 IC',
  '大 IC',
  '插件',
  '大件 / 模块',
];

const Map<String, String> _metricToImperial = {
  '1005': '0402',
  '1608': '0603',
  '2012': '0805',
  '3216': '1206',
  '3225': '1210',
  '4532': '1812',
  '5025': '2010',
  '6432': '2512',
};

const List<String> _sizeOrder = [
  '0201',
  '0402',
  '0603',
  '0805',
  '1206',
  '1210',
  '1812',
  '2010',
  '2512',
];

/// 一行属于哪个封装组：`0603` / `0603S` / `R0603` / `1608` 都是 `0603`。
///
/// 封装认不出来时返回空串，交给 [weldPackageRank] 兜底。
String weldPackageFamily(WeldBomRow row) {
  var family = packageKey(row.footprint);
  if (family.isEmpty) family = packageFromPn(row.value);
  if (family.isEmpty) family = packageFromPn(row.model);
  return family;
}

/// 这个封装组是不是贴片小件（0201~2512，也就是阻容那一档）。
bool weldIsChipFamily(String family) => _sizeOrder.contains(family);

/// 同封装里再按「值」分组：100nF 与 0.1uF 算同一个值，挨在一起。
({int kind, String text, double value}) weldRowValueKey(WeldBomRow row) {
  final passive = parsePassiveText(row.value) ?? parsePassiveText(row.model);
  if (passive != null) {
    return (
      kind: 0,
      text: passive.kind,
      // 12 位有效数字：去掉解析时的浮点尾差
      value: double.parse(passive.value.toStringAsPrecision(12)),
    );
  }
  final text = plainText(row.value).isNotEmpty
      ? plainText(row.value)
      : plainText(row.model);
  return (kind: 1, text: text.toUpperCase(), value: 0);
}

int _compareValueKeys(
  ({int kind, String text, double value}) a,
  ({int kind, String text, double value}) b,
) {
  final byKind = a.kind.compareTo(b.kind);
  if (byKind != 0) return byKind;
  final byText = a.text.compareTo(b.text);
  if (byText != 0) return byText;
  return a.value.compareTo(b.value);
}

/// 去掉封装名里的噪声：`_NEW`、`_L3.5x3.0x1.5` 这类尺寸串、括号注释。
///
/// 只做「认封装」用的归一，不改显示文本（清单里仍然显示 BOM 原样）。
String normalizeFootprint(String raw) {
  final full = _normalizeFull(raw);
  if (full.isEmpty) return '';
  // 结构化封装串只看第一段：SMA_L4.3-W2.6-LS5.0-RD → SMA
  final first = full.split(RegExp(r'[_/\s]+')).where((part) => part.isNotEmpty);
  if (first.isEmpty) return '';
  return first.first.replaceAll(RegExp(r'^[-]+|[-]+$'), '');
}

String _normalizeFull(String raw) {
  var text = raw
      .replaceAll(RegExp(r'[（(][^）)]*[）)]'), ' ')
      .replaceAll('\u00A0', ' ')
      .replaceAll(RegExp(r'\s+'), ' ')
      .trim()
      .toUpperCase();
  if (text.isEmpty) return '';
  // `C0603_NEW` / `R0603_NEW_1`：去掉 _NEW 段
  return text.replaceAll(RegExp(r'(^|_)NEW(?=_|$)'), '');
}

final RegExp _sizeRe = RegExp(
  r'(?<!\d)(0201|0402|0603|0805|1206|1210|1812|2010|2512|1005|1608|2012|3216|3225|4532|5025|6432)(?!\d)',
);

final RegExp _pinRe = RegExp(r'(\d{1,3})');

/// 贴装方式标记：明确写 SMD/SMT/SMTD 当贴片；明确写 TH/THT/直插/通孔当直插。
const Set<String> _smdSegments = {'SMD', 'SMT', 'SMTD', 'SMDT'};
const Set<String> _thSegments = {'TH', 'THT', 'PTH'};

/// 能上回流焊台的封装族：判定贴片/直插看这个，而不是看零散关键词。
const List<String> _reflowFamilies = [
  'SMD', 'SMT', 'SMTD', 'SMDT',
  'SOT', 'SOD', 'SC70', 'SC88', 'SC75', 'MELF', 'LL34',
  'SMA', 'SMB', 'SMC', 'DO214',
  'SOIC', 'SOP', 'SSOP', 'MSOP', 'TSSOP', 'VSSOP', 'ESSOP', 'HSOP', 'QSOP',
  'LFCSP', 'QFN', 'DFN', 'VQFN', 'WQFN', 'TDFN',
  'QFP', 'LQFP', 'TQFP', 'PQFP', 'MQFP',
  'BGA', 'WLCSP', 'CSP', 'LGA',
  'TO252', 'TO263', 'DPAK', 'D2PAK',
];

/// 按 - _ / 空格 切段并大写；`SMD_4P` → {SMD, 4P}。
Set<String> _footprintSegments(String raw) => raw
    .split(RegExp(r'[^A-Za-z0-9]+'))
    .where((segment) => segment.isNotEmpty)
    .toSet();

/// 能不能上回流焊台：true 能 / false 不能 / null 认不出。
bool? _reflowCapable(String raw) {
  final full = _normalizeFull(raw);
  final compact =
      _normalizeFull(raw).replaceAll(RegExp(r'[^A-Z0-9]+'), '');
  final segments = _footprintSegments(full);
  if (segments.any(_smdSegments.contains)) return true;
  if (const ['贴片', '表面贴装', '表面安装', '片式'].any(full.contains)) {
    return true;
  }
  if (_matchesAny(compact, _reflowFamilies)) return true;
  if (segments.any(_thSegments.contains)) return false;
  if (const ['直插', '插件', '通孔'].any(full.contains)) return false;
  return null;
}

/// 封装 → 尺寸秩（0 最小 … 13 最后焊）。
int weldPackageRank(String footprint) {
  final full = _normalizeFull(footprint);
  final core = normalizeFootprint(footprint);
  if (core.isEmpty) return 11; // 没写封装：当「大 IC」一档，别抢小件的顺序
  final compact = core.replaceAll(RegExp(r'[^A-Z0-9]+'), '');
  final fullCompact = full.replaceAll(RegExp(r'[^A-Z0-9]+'), '');

  // 1) 贴片阻容尺寸：BOM 里写成 C0603 / 0603 / 1608 / LED_0805 都认
  final size = _sizeRe.firstMatch(fullCompact);
  if (size != null) {
    final code = size.group(1)!;
    final imperial = _metricToImperial[code] ?? code;
    final index = _sizeOrder.indexOf(imperial);
    if (index >= 0) return index;
  }

  // 贴装方式：能上回流焊台的一律算贴片；明确通孔/直插的才算直插。
  final reflow = _reflowCapable(full);

  // 2) 最后焊：BGA / 屏蔽罩 / 大连接器 / 模组
  if (_matchesAny(compact, const [
    'BGA',
    'WLCSP',
    'CSP',
    'LGA',
    'SHIELD',
    '屏蔽',
    'MODULE',
    'WIRELM',
    'PWRM',
    'WROOM',
    '模组',
    'TFT',
    'LCD',
    'OLED',
    'HDMI',
    'RJ45',
    'SIM',
    'USBC',
    'TYPEC',
    'DCJACK',
    'SDCARD',
    'OUT2',
  ])) {
    return 13;
  }

  // 3) 插件（直插 / 通孔 / 端子 / 排针 / 大电解）
  if (reflow == false ||
      (reflow == null &&
          _matchesAny(compact, const [
            'DIP',
            'SIP',
            'TO220',
            'TO247',
            'TO92',
            'CONNTH',
            'CONN',
            'HDR',
            'HEADER',
            'PWRMTH',
            'CAPTH',
            'RESTH',
            'TERMINAL',
            'SCREW',
            '端子',
            '排针',
            '直插',
            'THT',
            'RELAY',
            'BUZZER',
            'SWTH',
            'DIPSW',
            'FPCTH',
            'BAT',
          ]))) {
    return 12;
  }

  // 4) 大 IC：LQFP/QFP、SOIC/SOP 14 脚以上、大 QFN、TO-252/DPAK/TO-263
  if (_matchesAny(compact, const ['LQFP', 'TQFP', 'PQFP', 'MQFP', 'QFP'])) {
    return 11;
  }
  if (_matchesAny(compact, const ['TO252', 'TO263', 'DPAK', 'D2PAK'])) {
    return 11;
  }
  // TSSOP/MSOP 系列先认，否则会被 SSOP 的脚数规则误判成大 IC
  if (_matchesAny(compact, const [
    'MSOP',
    'TSSOP',
    'VSSOP',
    'ESSOP',
    'HSOP',
    'QSOP',
    'LFCSP',
  ])) {
    return 10;
  }
  if (_matchesAny(compact, const ['SOIC', 'SOP', 'SSOP'])) {
    final pins = _pinCount(compact);
    if (pins != null && pins >= 14) return 11;
    return 10;
  }
  if (_matchesAny(compact, const ['QFN', 'DFN', 'VQFN', 'WQFN', 'TDFN'])) {
    final pins = _pinCount(compact);
    return (pins != null && pins > 32) ? 11 : 10;
  }

  // 5) 中等 IC
  if (_matchesAny(compact, const ['SOT89', 'SOT223', 'SOT227'])) {
    return 10;
  }

  // 6) 小信号管 / 二极管 / 小外形
  if (_matchesAny(compact, const [
    'SOT23',
    'SOT323',
    'SOT523',
    'SOT363',
    'SOT416',
    'SOT563',
    'SOD123',
    'SOD323',
    'SOD523',
    'SOD923',
    'SMA',
    'SMB',
    'SMC',
    'DO214',
    'LL34',
    'MELF',
    'SC70',
    'SC88',
    'SC75',
    'MINIMELF',
  ])) {
    return 9;
  }

  // 7) 认不出来的封装：放在「大 IC」一档，比小件后、比插件前
  return 11;
}

/// 能不能上回流焊台：能回流的算贴片，不能的算直插。
bool weldCanReflow(String footprint) {
  final reflow = _reflowCapable(footprint);
  if (reflow != null) return reflow;
  return weldPackageRank(footprint) != 12;
}

/// 不能上回流焊台（直插/通孔）返回 true。
bool weldIsThroughHole(String footprint) => !weldCanReflow(footprint);

/// BOM 行所在的板面：`top` / `bottom` / `both` / 空（没有位号）。
const String weldSideTop = 'top';
const String weldSideBottom = 'bottom';

String weldRowSide(WeldBomRow row) {
  final top = row.topRefs.isNotEmpty;
  final bottom = row.bottomRefs.isNotEmpty;
  if (top && bottom) return 'both';
  if (bottom) return weldSideBottom;
  if (top) return weldSideTop;
  return '';
}

/// 卡片上显示的板面：正面 / 反面 / 双面 / 直插。
String weldSideLabel(WeldBomRow row) {
  if (weldIsThroughHole(row.footprint)) return '直插';
  switch (weldRowSide(row)) {
    case weldSideTop:
      return '正面';
    case weldSideBottom:
      return '反面';
    case 'both':
      return '正反面';
    default:
      return '';
  }
}

/// 推荐阶段：0 先贴的一面 / 1 另一面 / 2 直插。
///
/// 正反两面都有位号的行放到第二面（翻板后一起做）。
int weldRowPhase(WeldBomRow row, {String firstSide = weldSideTop}) {
  if (weldIsThroughHole(row.footprint)) return 2;
  final side = weldRowSide(row);
  if (side == 'both') return 1;
  final first = firstSide == weldSideBottom ? weldSideBottom : weldSideTop;
  if (side.isEmpty || side == first) return 0;
  return 1;
}

int? _pinCount(String compact) {
  // SOT-23-6 / QFN-32 / SOIC-16：取最后一个 1~3 位数字
  final matches = _pinRe.allMatches(compact).toList();
  if (matches.isEmpty) return null;
  return int.tryParse(matches.last.group(1)!);
}

bool _matchesAny(String compact, List<String> needles) {
  for (final needle in needles) {
    if (compact.contains(needle)) return true;
  }
  return false;
}

/// 推荐顺序：先贴的一面 → 另一面 → 直插；量大的阻容先，同封装（`0603` / `0603S`）始终排在一起。
///
/// - 第一段：先贴的那一面（默认正面）的贴片，阻容小件按「整组用量」从多到少；
/// - 第二段：另一面的贴片，规则同上；
/// - 第三段：直插/通孔件，保持原来的工艺顺序（小信号管 → IC → 插件 → 大件）。
List<WeldBomRow> sortWeldRecommended(
  Iterable<WeldBomRow> rows, {
  String firstSide = weldSideTop,
}) {
  final list = rows.toList();
  final families = Map<WeldBomRow, String>.identity();
  final values =
      Map<WeldBomRow, ({int kind, String text, double value})>.identity();
  final valueIds = Map<WeldBomRow, String>.identity();
  final phases = Map<WeldBomRow, int>.identity();
  final totals = <String, int>{};
  final valueTotals = <String, int>{};
  for (final row in list) {
    final family = weldPackageFamily(row);
    final value = weldRowValueKey(row);
    final valueId =
        '$family\u0001${value.kind}\u0001${value.text}\u0001${value.value}';
    families[row] = family;
    values[row] = value;
    valueIds[row] = valueId;
    phases[row] = weldRowPhase(row, firstSide: firstSide);
    if (weldIsChipFamily(family)) {
      totals[family] = (totals[family] ?? 0) + row.need;
    }
    valueTotals[valueId] = (valueTotals[valueId] ?? 0) + row.need;
  }

  int compare(WeldBomRow a, WeldBomRow b) {
    final familyA = families[a]!;
    final familyB = families[b]!;
    // 先按「先贴面 / 另一面 / 直插」分三段。
    final phaseA = phases[a]!;
    final phaseB = phases[b]!;
    if (phaseA != phaseB) return phaseA.compareTo(phaseB);
    final chipA = weldIsChipFamily(familyA);
    final chipB = weldIsChipFamily(familyB);
    if (chipA != chipB) return chipA ? -1 : 1;
    if (chipA) {
      final byTotal = (totals[familyB] ?? 0).compareTo(totals[familyA] ?? 0);
      if (byTotal != 0) return byTotal;
      final bySize = _sizeOrder
          .indexOf(familyA)
          .compareTo(_sizeOrder.indexOf(familyB));
      if (bySize != 0) return bySize;
    } else {
      final byRank = weldPackageRank(a.footprint)
          .compareTo(weldPackageRank(b.footprint));
      if (byRank != 0) return byRank;
    }
    final byFamily = familyA.compareTo(familyB);
    if (byFamily != 0) return byFamily;
    final byValueTotal = (valueTotals[valueIds[b]] ?? 0).compareTo(
      valueTotals[valueIds[a]] ?? 0,
    );
    if (byValueTotal != 0) return byValueTotal;
    final byValue = _compareValueKeys(values[a]!, values[b]!);
    if (byValue != 0) return byValue;
    if (a.need != b.need) return b.need.compareTo(a.need);
    final left = a.refs.isEmpty ? a.value : a.refs.first;
    final right = b.refs.isEmpty ? b.value : b.refs.first;
    return naturalCompare(left, right);
  }

  list.sort(compare);
  return list;
}

/// 把任意「带一行 BOM」的列表按推荐顺序排好，返回同一批对象。
List<T> sortWeldRecommendedBy<T>(
  Iterable<T> items,
  WeldBomRow Function(T item) rowOf, {
  String firstSide = weldSideTop,
}) {
  final list = items.toList();
  final order = Map<WeldBomRow, int>.identity();
  final sorted = sortWeldRecommended(list.map(rowOf), firstSide: firstSide);
  for (var index = 0; index < sorted.length; index++) {
    order[sorted[index]] = index;
  }
  list.sort((a, b) => order[rowOf(a)]!.compareTo(order[rowOf(b)]!));
  return list;
}

/// 推荐顺序里的分组：贴片小件按封装组（0603/0603S 同组），其余按尺寸秩。
List<({int rank, String label, List<WeldBomRow> rows})> weldRecommendedGroups(
  Iterable<WeldBomRow> rows, {
  String firstSide = weldSideTop,
}) {
  final sorted = sortWeldRecommended(rows, firstSide: firstSide);
  final out = <({int rank, String label, List<WeldBomRow> rows})>[];
  String? group;
  for (final row in sorted) {
    final family = weldPackageFamily(row);
    final rank = weldPackageRank(row.footprint);
    final chip = weldIsChipFamily(family);
    final key = chip ? 'chip:$family' : 'rank:$rank';
    if (key != group) {
      group = key;
      out.add((
        rank: rank,
        label: chip ? family : weldRankLabels[rank],
        rows: [row],
      ));
    } else {
      out.last.rows.add(row);
    }
  }
  return out;
}
