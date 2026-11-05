/// 焊接清单的搜索 / 筛选 / 排序（纯函数，方便单测）。
library;

import 'weld_bom.dart';
import 'weld_match.dart';
import 'weld_order.dart';

enum WeldFilter { all, unwelded, matched, unmatched }

enum WeldLayer { all, top, bottom }

enum WeldSort { byRef, recommended }

extension WeldFilterLabel on WeldFilter {
  String get label => switch (this) {
    WeldFilter.all => '全部',
    WeldFilter.unwelded => '未焊',
    WeldFilter.matched => '已匹配',
    WeldFilter.unmatched => '未匹配',
  };
}

extension WeldLayerLabel on WeldLayer {
  String get label => switch (this) {
    WeldLayer.all => '全部层',
    WeldLayer.top => '顶层',
    WeldLayer.bottom => '底层',
  };
}

extension WeldSortLabel on WeldSort {
  String get label => switch (this) {
    WeldSort.byRef => '按位号',
    WeldSort.recommended => '推荐顺序',
  };
}

/// 搜索：位号 / 参数 / 型号 / 封装，大小写不敏感，子串匹配。
bool weldRowMatchesQuery(WeldBomRow row, String query) {
  final text = query.trim().toLowerCase();
  if (text.isEmpty) return true;
  if (row.refs.any((ref) => ref.toLowerCase().contains(text))) return true;
  return row.value.toLowerCase().contains(text) ||
      row.model.toLowerCase().contains(text) ||
      row.footprint.toLowerCase().contains(text);
}

/// 搜索 + 筛选 + 层 + 排序。`isDone` 由调用方给（已焊的定义在 WeldDesk 里）。
List<WeldRowMatch> filterWeldRows(
  List<WeldRowMatch> rows, {
  String query = '',
  WeldFilter filter = WeldFilter.all,
  WeldLayer layer = WeldLayer.all,
  WeldSort sort = WeldSort.byRef,
  required bool Function(WeldRowMatch row) isDone,
}) {
  final out = <WeldRowMatch>[];
  for (final item in rows) {
    if (!weldRowMatchesQuery(item.row, query)) continue;
    final passesFilter = switch (filter) {
      WeldFilter.all => true,
      WeldFilter.unwelded => !isDone(item),
      WeldFilter.matched => item.matched,
      WeldFilter.unmatched => !item.matched,
    };
    if (!passesFilter) continue;
    final passesLayer = switch (layer) {
      WeldLayer.all => true,
      WeldLayer.top => item.row.hasLayer('top'),
      WeldLayer.bottom => item.row.hasLayer('bottom'),
    };
    if (!passesLayer) continue;
    out.add(item);
  }
  if (sort == WeldSort.recommended) {
    return sortWeldRecommendedBy(out, (item) => item.row);
  }
  return out;
}

/// 清单里的一行：分组头 或 BOM 行。
class WeldListEntry {
  const WeldListEntry.header(this.rank, this.title) : row = null;
  const WeldListEntry.row(this.row) : rank = null, title = '';

  final int? rank;
  final String title;
  final WeldRowMatch? row;

  bool get isHeader => row == null;
}

/// 推荐顺序下按封装插分组头；按位号排序时不插。
List<WeldListEntry> buildWeldListEntries(
  List<WeldRowMatch> rows, {
  WeldSort sort = WeldSort.byRef,
  Set<int> collapsedRanks = const {},
}) {
  if (sort != WeldSort.recommended) {
    return [for (final row in rows) WeldListEntry.row(row)];
  }
  final out = <WeldListEntry>[];
  String? group;
  for (final item in rows) {
    final family = weldPackageFamily(item.row);
    final rank = weldPackageRank(item.row.footprint);
    final chip = weldIsChipFamily(family);
    final key = chip ? 'chip:$family' : 'rank:$rank';
    if (key != group) {
      group = key;
      final total = rows
          .where((other) {
            final otherFamily = weldPackageFamily(other.row);
            if (chip) {
              return weldIsChipFamily(otherFamily) && otherFamily == family;
            }
            return !weldIsChipFamily(otherFamily) &&
                weldPackageRank(other.row.footprint) == rank;
          })
          .fold<int>(0, (sum, other) => sum + other.row.need);
      out.add(
        WeldListEntry.header(
          rank,
          '${chip ? family : weldRankLabels[rank]} · $total 颗',
        ),
      );
    }
    if (collapsedRanks.contains(rank)) continue;
    out.add(WeldListEntry.row(item));
  }
  return out;
}

/// 推荐顺序的一句话说明（页面顶部）。
String weldSortHint(WeldSort sort) => switch (sort) {
  WeldSort.byRef => '按位号自然序（R2 在 R10 前）',
  WeldSort.recommended => '量大的阻容先，同封装排在一起',
};
