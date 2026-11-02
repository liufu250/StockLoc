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
  if (_matchesAny(compact, const [
    'DIP',
    'TO220',
    'TO247',
    'CONNTH',
    'CONN',
    'HDR',
    'HEADER',
    'PWRMTH',
    'CAPTH',
    'RESTH',
    'CAPSMD',
    'TERMINAL',
    'SCREW',
    '端子',
    '排针',
    '直插',
    'THT',
    'RELAY',
    'BUZZER',
    'SW',
    'FPC',
    'BAT',
  ])) {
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
  if (_matchesAny(compact, const ['SOT89', 'SOT223', 'SOT227', 'SIP'])) {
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

/// 推荐顺序的比较：尺寸秩 → 用量多的先 → 位号自然序。
int compareWeldRecommended(WeldBomRow a, WeldBomRow b) {
  final rankA = weldPackageRank(a.footprint);
  final rankB = weldPackageRank(b.footprint);
  if (rankA != rankB) return rankA.compareTo(rankB);
  if (a.need != b.need) return b.need.compareTo(a.need);
  final left = a.refs.isEmpty ? a.value : a.refs.first;
  final right = b.refs.isEmpty ? b.value : b.refs.first;
  return naturalCompare(left, right);
}

List<WeldBomRow> sortWeldRecommended(Iterable<WeldBomRow> rows) =>
    rows.toList()..sort(compareWeldRecommended);

/// 推荐顺序里的分组（按秩；组内已排好）。
List<({int rank, String label, List<WeldBomRow> rows})> weldRecommendedGroups(
  Iterable<WeldBomRow> rows,
) {
  final sorted = sortWeldRecommended(rows);
  final out = <({int rank, String label, List<WeldBomRow> rows})>[];
  for (final row in sorted) {
    final rank = weldPackageRank(row.footprint);
    if (out.isEmpty || out.last.rank != rank) {
      out.add((rank: rank, label: weldRankLabels[rank], rows: [row]));
    } else {
      out.last.rows.add(row);
    }
  }
  return out;
}
