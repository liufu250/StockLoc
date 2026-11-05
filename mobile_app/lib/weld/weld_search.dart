/// 焊接清单的搜索与卡片文案（纯逻辑，页面只负责画）。
///
/// 搜索分四路，命中原因写进 [WeldSearchHit.reasons] 当列表副标题：
/// - 位号：`C11` 命中位号里带 `C11` 的组；
/// - 型号/料号：子串，`3400` 命中 `AO3400`；
/// - 封装：`SOT` 命中所有 `SOT…`（`0603` 也命中 `R0603`）；
/// - 值归一化：3 位码（`104`）、4 位码（`1002`）、裸数值（`3400`）、
///   字母当小数点（`4R7` / `3k3` / `1M2`）、单位后缀（`100n` / `0.1uF`）。
///
/// `3400` 会同时给出 340Ω 与 3.4kΩ（值通道），与型号通道并列；值比较的
/// 相对误差是 0.05%（见 `value_parse.dart`），`1002` 不会顺带命中 1kΩ。
library;

import 'value_parse.dart';
import 'weld_bom.dart';
import 'weld_match.dart';
import 'weld_order.dart';

/// 命中的通道（测试与副标题都用它）。
enum WeldHitKind { ref, model, footprint, value }

/// 一条搜索结果：行 + 命中原因。
class WeldSearchHit {
  const WeldSearchHit({
    required this.item,
    this.kinds = const {},
    this.reasons = const [],
  });

  final WeldRowMatch item;
  final Set<WeldHitKind> kinds;

  /// 人类可读的命中原因，例如 `位号 R12`、`值 3.4kΩ`；空查询时为空。
  final List<String> reasons;

  /// 列表副标题。
  String get detail => reasons.join(' · ');
}

/// 一行在四路搜索里的命中结果：命中了哪些通道 + 每条通道的说明。
({Set<WeldHitKind> kinds, List<String> reasons}) weldSearchHit(
  WeldBomRow row,
  String query,
) {
  final text = query.trim();
  if (text.isEmpty) {
    return (kinds: const <WeldHitKind>{}, reasons: const <String>[]);
  }
  final upper = text.toUpperCase();
  final compact = _compact(upper);
  final kinds = <WeldHitKind>{};
  final reasons = <String>[];

  // 1) 位号
  for (final ref in row.refs) {
    if (ref.toUpperCase().contains(upper)) {
      kinds.add(WeldHitKind.ref);
      reasons.add('位号 $ref');
      break;
    }
  }

  // 2) 型号 / 料号子串
  if (row.model.isNotEmpty && row.model.toUpperCase().contains(upper)) {
    kinds.add(WeldHitKind.model);
    reasons.add('型号 ${row.model}');
  }

  // 3) 封装（`SOT` → SOT23/SOT-23；`0603` → R0603/C0603）
  if (compact.isNotEmpty && _compact(row.footprint).contains(compact)) {
    kinds.add(WeldHitKind.footprint);
    reasons.add('封装 ${row.footprint.trim()}');
  }

  // 4) 值归一化（封装号不参与值匹配，见 `searchMatchesValue`）
  if (row.value.isNotEmpty && searchMatchesValue(text, row.value)) {
    kinds.add(WeldHitKind.value);
    reasons.add('值 ${_valueLabel(row.value)}');
  }

  return (kinds: kinds, reasons: reasons);
}

/// 搜索：[query] 为空时按推荐顺序列出全部组；否则只留命中的组。
///
/// 已焊的组也在结果里（页面把它们放进「已焊接」分组），顺序统一按推荐顺序：
/// 量大的阻容先，同封装（0603 / 0603S）排在一起。
List<WeldSearchHit> searchWeldRows(Iterable<WeldRowMatch> rows, String query) {
  final ordered = sortWeldRecommendedBy(rows, (item) => item.row);
  final text = query.trim();
  if (text.isEmpty) {
    return [for (final item in ordered) WeldSearchHit(item: item)];
  }
  final out = <WeldSearchHit>[];
  for (final item in ordered) {
    final hit = weldSearchHit(item.row, text);
    if (hit.kinds.isEmpty) continue;
    out.add(WeldSearchHit(item: item, kinds: hit.kinds, reasons: hit.reasons));
  }
  return out;
}

/// 搜索结果按「未焊 / 已焊接」拆开：已焊的按焊完时间倒序。
class WeldSearchSections {
  const WeldSearchSections({required this.active, required this.welded});

  final List<WeldSearchHit> active;
  final List<WeldSearchHit> welded;

  int get total => active.length + welded.length;
  bool get isEmpty => total == 0;
}

WeldSearchSections splitWeldSearch(
  Iterable<WeldSearchHit> hits, {
  required bool Function(WeldRowMatch item) isWelded,
  Map<String, String> weldedAt = const {},
}) {
  final active = <WeldSearchHit>[];
  final welded = <WeldSearchHit>[];
  for (final hit in hits) {
    (isWelded(hit.item) ? welded : active).add(hit);
  }
  final recommended = <String, int>{};
  final ordered = sortWeldRecommendedBy(welded, (hit) => hit.item.row);
  for (var index = 0; index < ordered.length; index++) {
    recommended[ordered[index].item.row.token] = index;
  }
  // ISO8601 字符串直接比大小就是时间先后；没有记录的排在最后
  welded.sort((a, b) {
    final left = weldedAt[a.item.row.token] ?? '';
    final right = weldedAt[b.item.row.token] ?? '';
    final byTime = right.compareTo(left);
    return byTime != 0
        ? byTime
        : (recommended[a.item.row.token] ?? 0).compareTo(
            recommended[b.item.row.token] ?? 0,
          );
  });
  return WeldSearchSections(active: active, welded: welded);
}

// ---------------- 卡片 / 详情文案 ----------------

/// 卡片标题：阻容用 BOM 里的值（`100nF` / `10K`），其他用型号（`LM358`）。
String weldCardTitle(WeldBomRow row) {
  if (row.value.trim().isNotEmpty) return row.value.trim();
  if (row.model.trim().isNotEmpty) return row.model.trim();
  return row.refs.isEmpty ? '（无位号）' : row.refs.first;
}

/// 卡片次行：`封装 · 精度 · 耐压 · 型号`，没有的项不占位。
String weldSpecLine(WeldBomRow row, {String voltage = ''}) {
  final tolerance = weldTolerance(row.value, row.model);
  final parts = <String>[
    if (row.footprint.trim().isNotEmpty) row.footprint.trim(),
    if (tolerance.isNotEmpty) tolerance,
    if (voltage.trim().isNotEmpty) voltage.trim(),
    if (row.model.trim().isNotEmpty) row.model.trim(),
  ];
  return parts.join(' · ');
}

final RegExp _toleranceRe = RegExp(
  r'(?:±|\+/-|\+-)\s*\d+(?:\.\d+)?\s*%|(?<![A-Za-z0-9])\d+(?:\.\d+)?\s*%',
);

/// 参数/型号里写的容差（`±1%` / `1%`），没有就空串。
String weldTolerance(String value, String model) {
  final blob = '${value.trim()} ${model.trim()}';
  final hit = _toleranceRe.firstMatch(blob);
  return hit == null ? '' : hit.group(0)!.replaceAll(' ', '');
}

/// 详情表第二列的列名：电容 `容值`、电阻 `阻值`、电感 `感值`、其他 `型号`。
String weldValueColumn(WeldBomRow row) {
  final parsed = parseValue(row.value);
  if (parsed.isNotEmpty) {
    return switch (parsed.first.kind) {
      ValueKind.capacitance => '容值',
      ValueKind.resistance => '阻值',
      ValueKind.inductance => '感值',
    };
  }
  final prefix = row.refs.isEmpty
      ? ''
      : row.refs.first.replaceAll(RegExp(r'\d.*$'), '').toUpperCase();
  return switch (prefix) {
    'C' => '容值',
    'R' => '阻值',
    'L' => '感值',
    _ => '型号',
  };
}

/// 位号一行放不下就折成 `R1 R2 R3 … 等 12 个`，`maxWidth` 由调用方按字号算。
String weldRefsLine(WeldBomRow row, {int keep = 6}) {
  final refs = row.refs;
  if (refs.isEmpty) return '（无位号）';
  if (refs.length <= keep) return refs.join(' ');
  return '${refs.take(keep).join(' ')} … 等 ${refs.length} 个';
}

/// 「去库存里找」用的查询串：优先参数值，其次型号。
String weldStockQuery(WeldBomRow row) {
  if (row.value.trim().isNotEmpty) return row.value.trim();
  if (row.model.trim().isNotEmpty) return row.model.trim();
  return row.refs.isEmpty ? '' : row.refs.first;
}

/// 详情表里「需求 vs 库位」的值是否算同一颗料（封装号不参与值比较）。
bool weldValuesEqual(String want, String got) {
  final left = want.trim();
  final right = got.trim();
  if (left.isEmpty || right.isEmpty) return true;
  if (left.toUpperCase() == right.toUpperCase()) return true;
  return searchMatchesValue(left, right) || searchMatchesValue(right, left);
}

/// 详情表里的封装是否一致；一边没登记封装时不算不一致。
bool weldPackagesEqual(String want, String got) {
  final left = packageKey(want);
  final right = packageKey(got);
  if (left.isEmpty || right.isEmpty) return true;
  return left == right;
}

String _valueLabel(String value) {
  final parsed = parseValue(value);
  if (parsed.isEmpty) return value.trim();
  return formatValue(parsed.first);
}

String _compact(String text) =>
    text.toUpperCase().replaceAll(RegExp(r'[^A-Z0-9]+'), '');
