import 'package:flutter_test/flutter_test.dart';
import 'package:stockloc_mobile/weld/weld_bom.dart';
import 'package:stockloc_mobile/weld/weld_match.dart';
import 'package:stockloc_mobile/weld/weld_view.dart';

WeldRowMatch _item(WeldBomRow row, {bool matched = false}) => WeldRowMatch(
  row: row,
  slots: matched
      ? [
          WeldSlot(
            boxUid: 'box',
            boxName: '盒子',
            row: 0,
            col: 0,
            label: '1-1',
            pn: row.value,
            spec: row.footprint,
          ),
        ]
      : const [],
);

WeldBomRow _row(
  String refs, {
  String value = '',
  String model = '',
  String footprint = '',
  bool bottom = false,
}) => WeldBomRow(
  topRefs: bottom ? const [] : refs.split(','),
  bottomRefs: bottom ? refs.split(',') : const [],
  value: value,
  model: model,
  footprint: footprint,
);

void main() {
  group('搜索', () {
    final row = _row(
      'R1,R2',
      value: '10K',
      model: '0603WAF1002',
      footprint: 'R0603',
    );

    test('位号 / 参数 / 型号 / 封装，大小写不敏感', () {
      expect(weldRowMatchesQuery(row, ''), isTrue);
      expect(weldRowMatchesQuery(row, 'r1'), isTrue);
      expect(weldRowMatchesQuery(row, 'R2'), isTrue);
      expect(weldRowMatchesQuery(row, '10k'), isTrue);
      expect(weldRowMatchesQuery(row, 'waf1002'), isTrue);
      expect(weldRowMatchesQuery(row, 'r0603'), isTrue);
      expect(weldRowMatchesQuery(row, '  R1  '), isTrue);
      expect(weldRowMatchesQuery(row, 'zzz'), isFalse);
      expect(weldRowMatchesQuery(row, 'R11'), isFalse);
    });
  });

  group('筛选', () {
    final rows = [
      _item(_row('R1', value: '10K', footprint: 'R0603'), matched: true),
      _item(_row('U1', value: 'NOMATCH', footprint: 'SOP-8')),
      _item(_row('C1', value: '100nF', footprint: 'C0603'), matched: true),
      _item(_row('D1', value: 'SS34', footprint: 'SMA', bottom: true)),
    ];
    final done = {rows[0].row.token, rows[2].row.token};

    List<String> refs(List<WeldRowMatch> items) => [
      for (final item in items) item.row.refs.first,
    ];

    test('全部 / 未焊 / 已匹配 / 未匹配', () {
      expect(
        refs(filterWeldRows(rows, isDone: (r) => done.contains(r.row.token))),
        ['R1', 'U1', 'C1', 'D1'],
      );
      expect(
        refs(
          filterWeldRows(
            rows,
            filter: WeldFilter.unwelded,
            isDone: (r) => done.contains(r.row.token),
          ),
        ),
        ['U1', 'D1'],
      );
      expect(
        refs(
          filterWeldRows(
            rows,
            filter: WeldFilter.matched,
            isDone: (r) => false,
          ),
        ),
        ['R1', 'C1'],
      );
      expect(
        refs(
          filterWeldRows(
            rows,
            filter: WeldFilter.unmatched,
            isDone: (r) => false,
          ),
        ),
        ['U1', 'D1'],
      );
    });

    test('顶层 / 底层', () {
      expect(
        refs(filterWeldRows(rows, layer: WeldLayer.top, isDone: (r) => false)),
        ['R1', 'U1', 'C1'],
      );
      expect(
        refs(
          filterWeldRows(rows, layer: WeldLayer.bottom, isDone: (r) => false),
        ),
        ['D1'],
      );
      expect(
        refs(
          filterWeldRows(rows, layer: WeldLayer.bottom, isDone: (r) => false),
        ),
        hasLength(1),
      );
    });

    test('搜索 + 筛选 + 层一起用', () {
      final out = filterWeldRows(
        rows,
        query: 'sop',
        filter: WeldFilter.unmatched,
        isDone: (r) => false,
      );
      expect(refs(out), ['U1']);
    });
  });

  group('推荐顺序清单', () {
    final rows = [
      _item(_row('R10', value: '1K', footprint: 'R0603')),
      _item(_row('C1,C2', value: '100nF', footprint: 'C0603')),
      _item(_row('R1', value: '2K2', footprint: 'R0603'), matched: true),
      _item(_row('U1', value: 'MCU', footprint: 'LQFP-48')),
      _item(_row('C9', value: '1uF', footprint: '0402')),
    ];

    test('按封装分组，组内按用量、再区位号', () {
      final sorted = filterWeldRows(
        rows,
        sort: WeldSort.recommended,
        isDone: (r) => false,
      );
      expect(
        [for (final item in sorted) item.row.refs.first],
        ['C1', 'R10', 'R1', 'C9', 'U1'],
      );
      final entries = buildWeldListEntries(sorted, sort: WeldSort.recommended);
      expect(entries.first.isHeader, isTrue);
      expect(entries.first.title, '0603 · 4 颗');
      expect(
        [
          for (final entry in entries)
            if (entry.isHeader) entry.title,
        ],
        ['0603 · 4 颗', '0402 · 1 颗', '大 IC · 1 颗'],
      );
    });

    test('折叠只藏组内的行，组头还在', () {
      final sorted = filterWeldRows(
        rows,
        sort: WeldSort.recommended,
        isDone: (r) => false,
      );
      final entries = buildWeldListEntries(
        sorted,
        sort: WeldSort.recommended,
        collapsedRanks: {2},
      );
      expect(entries.where((entry) => entry.isHeader).length, 3);
      expect(
        entries
            .where((entry) => !entry.isHeader)
            .map((entry) => entry.row!.row.refs.first),
        ['C9', 'U1'],
      );
    });

    test('按位号排序时不插分组头', () {
      final entries = buildWeldListEntries(rows);
      expect(entries.every((entry) => !entry.isHeader), isTrue);
      expect(entries.length, rows.length);
    });

    test('两种模式的说明文字', () {
      expect(weldSortHint(WeldSort.recommended), contains('量大的阻容'));
      expect(weldSortHint(WeldSort.byRef), contains('自然序'));
    });
  });
}
