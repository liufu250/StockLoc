import 'package:flutter_test/flutter_test.dart';
import 'package:stockloc_mobile/weld/weld_bom.dart';
import 'package:stockloc_mobile/weld/weld_match.dart';
import 'package:stockloc_mobile/weld/weld_search.dart';

/// 造一条清单行（只填搜索/文案要用的字段）。
WeldRowMatch _item(
  String refs, {
  String value = '',
  String model = '',
  String footprint = '',
}) => WeldRowMatch(
  row: WeldBomRow(
    topRefs: refs.split(' '),
    value: value,
    model: model,
    footprint: footprint,
  ),
);

List<String> _refsOf(List<WeldSearchHit> hits) => [
  for (final hit in hits) hit.item.row.refs.first,
];

void main() {
  group('四通道搜索', () {
    final amp = _item(
      'Q1',
      value: 'AO3400',
      model: 'AO3400',
      footprint: 'SOT-23',
    );
    final r340 = _item('R1', value: '340R', footprint: '0603');
    final r34k = _item('R2', value: '3.4k', footprint: '0603');
    final r10k = _item('R3', value: '10K', footprint: '0603');
    final r1k = _item('R4', value: '1K', footprint: '0603');
    final c100n = _item('C1', value: '100nF', footprint: 'C0603');
    final c100k = _item('R9', value: '100k', footprint: '0603');
    final sot223 = _item(
      'U1',
      value: 'LM358',
      model: 'LM358',
      footprint: 'SOT-223',
    );
    final all = [amp, r340, r34k, r10k, r1k, c100n, c100k, sot223];

    test('3400：340Ω + 3.4kΩ（值通道）与 AO3400（型号通道）并列', () {
      final hits = searchWeldRows(all, '3400');
      expect(_refsOf(hits), ['R1', 'R2', 'Q1']);
      expect(hits[0].kinds, {WeldHitKind.value});
      expect(hits[0].reasons, ['值 340Ω']);
      expect(hits[1].kinds, {WeldHitKind.value});
      expect(hits[1].reasons, ['值 3.4kΩ']);
      expect(hits[2].kinds, {WeldHitKind.model});
      expect(hits[2].reasons, ['型号 AO3400']);
    });

    test('1002 命中 10kΩ，不再顺带命中 1kΩ（0.05% 容差）', () {
      final hits = searchWeldRows([r10k, r1k], '1002');
      expect(_refsOf(hits), ['R3']);
      expect(hits.single.kinds, {WeldHitKind.value});
    });

    test('104：100nF 与 100k 都是值命中，10k 不算', () {
      final hits = searchWeldRows([c100n, c100k, r10k], '104');
      expect(_refsOf(hits), ['C1', 'R9']);
      expect(hits.first.reasons.first, startsWith('值 '));
    });

    test('100n / 0.1uF / 100000pF 都是同一个值', () {
      for (final query in ['100n', '100nF', '0.1uF', '100000pF']) {
        final hits = searchWeldRows([c100n], query);
        expect(_refsOf(hits), ['C1'], reason: query);
        expect(hits.single.kinds, {WeldHitKind.value}, reason: query);
      }
    });

    test('4R7 / 3k3 / 1M2 字母当小数点', () {
      final rows = [
        _item('R5', value: '4.7R', footprint: '0603'),
        _item('R6', value: '3.3k', footprint: '0603'),
        _item('R7', value: '1.2M', footprint: '0603'),
      ];
      expect(_refsOf(searchWeldRows(rows, '4R7')), ['R5']);
      expect(_refsOf(searchWeldRows(rows, '3k3')), ['R6']);
      expect(_refsOf(searchWeldRows(rows, '1M2')), ['R7']);
    });

    test('SOT 命中所有 SOT 开头封装', () {
      final hits = searchWeldRows([amp, sot223, c100n], 'SOT');
      expect(_refsOf(hits), ['Q1', 'U1']);
      expect(
        hits.every((hit) => hit.kinds.contains(WeldHitKind.footprint)),
        isTrue,
      );
      expect(hits.first.reasons, contains('封装 SOT-23'));
    });

    test('AO3400 型号子串，大小写不敏感', () {
      expect(_refsOf(searchWeldRows(all, 'ao3400')), ['Q1']);
      expect(_refsOf(searchWeldRows(all, 'AO3')), ['Q1']);
    });

    test('位号命中', () {
      final hits = searchWeldRows(all, 'c1');
      expect(_refsOf(hits), ['C1']);
      expect(hits.single.kinds, contains(WeldHitKind.ref));
    });

    test('型号与值可以同时命中同一行', () {
      final row = _item(
        'R12',
        value: '100R',
        model: 'RC0603-100R',
        footprint: 'R0603',
      );
      final hit = searchWeldRows([row], '100r').single;
      expect(hit.kinds, {WeldHitKind.model, WeldHitKind.value});
      expect(hit.detail, contains('型号 RC0603-100R'));
      expect(hit.detail, contains('值 100Ω'));
    });

    test('0603 只走封装，不当成值', () {
      final hits = searchWeldRows([c100n, amp], '0603');
      expect(_refsOf(hits), ['C1']);
      expect(hits.single.kinds, {WeldHitKind.footprint});
    });

    test('没命中就是空结果；空查询列全部', () {
      expect(searchWeldRows(all, 'zzz'), isEmpty);
      expect(searchWeldRows(all, '   '), hasLength(all.length));
    });
  });

  group('顺序与分组', () {
    final small = _item('R1', value: '1K', footprint: '0402');
    final bigUse = _item('R2 R3 R4', value: '2K2', footprint: 'R0603');
    final smallUse = _item('R5', value: '3K3', footprint: 'C0603');
    final ic = _item('U1', value: 'LM358', model: 'LM358', footprint: 'SOP-8');

    test('空查询按推荐顺序：量大的阻容先，同封装用量多的先', () {
      final hits = searchWeldRows([smallUse, bigUse, small, ic], '');
      expect(_refsOf(hits), ['R2', 'R5', 'R1', 'U1']);
      expect(hits.every((hit) => hit.reasons.isEmpty), isTrue);
    });

    test('命中结果也保持推荐顺序', () {
      final a0402 = _item(
        'R1',
        value: '1K',
        model: 'RC0402',
        footprint: '0402',
      );
      final b0603 = _item(
        'R2 R3 R4',
        value: '2K2',
        model: 'RC0603',
        footprint: 'R0603',
      );
      final c0603 = _item(
        'R5',
        value: '3K3',
        model: 'RC0603B',
        footprint: 'C0603',
      );
      final hits = searchWeldRows([ic, c0603, b0603, a0402], 'RC');
      expect(_refsOf(hits), ['R2', 'R5', 'R1']);
    });

    test('已焊的组单列，按焊完时间倒序', () {
      final a = _item('R1', value: '1K', footprint: '0402');
      final b = _item('R2', value: '2K2', footprint: '0402');
      final c = _item('R3', value: '3K3', footprint: '0402');
      final hits = searchWeldRows([a, b, c], '');
      final sections = splitWeldSearch(
        hits,
        isWelded: (item) => item.row.refs.first != 'R2',
        weldedAt: {
          a.row.token: '2026-11-03T10:00:00Z',
          c.row.token: '2026-11-03T11:00:00Z',
        },
      );
      expect(sections.total, 3);
      expect(_refsOf(sections.active), ['R2']);
      expect(_refsOf(sections.welded), ['R3', 'R1']);
    });
  });

  group('卡片 / 详情文案', () {
    test('标题：先值后型号', () {
      expect(
        weldCardTitle(_item('C1', value: '100nF', model: 'CL10B').row),
        '100nF',
      );
      expect(
        weldCardTitle(_item('U1', value: '', model: 'LM358').row),
        'LM358',
      );
      expect(weldCardTitle(_item('J1').row), 'J1');
    });

    test('次行：封装 · 精度 · 耐压 · 型号', () {
      final row = _item(
        'C1',
        value: '100nF ±1%',
        model: 'CL10B',
        footprint: '0603',
      ).row;
      expect(weldSpecLine(row), '0603 · ±1% · CL10B');
      expect(weldSpecLine(row, voltage: '50V'), '0603 · ±1% · 50V · CL10B');
      expect(weldTolerance('100nF', 'X7R 10%'), '10%');
      expect(weldTolerance('100nF', ''), '');
    });

    test('第二列列名按分类换', () {
      expect(weldValueColumn(_item('C1', value: '100nF').row), '容值');
      expect(weldValueColumn(_item('R1', value: '10K').row), '阻值');
      expect(weldValueColumn(_item('L1', value: '10uH').row), '感值');
      expect(weldValueColumn(_item('U1', value: 'LM358').row), '型号');
      expect(weldValueColumn(_item('D1', value: 'SS34').row), '型号');
    });

    test('位号太长折成「等 N 个」', () {
      expect(weldRefsLine(_item('R1 R2').row), 'R1 R2');
      final many = _item('R1 R2 R3 R4 R5 R6 R7 R8').row;
      expect(weldRefsLine(many), 'R1 R2 R3 R4 R5 R6 … 等 8 个');
    });

    test('需求 vs 库位：值按归一化比、封装按别名比', () {
      expect(weldValuesEqual('100nF', '104'), isTrue);
      expect(weldValuesEqual('10K', '10k'), isTrue);
      expect(weldValuesEqual('10K', '100K'), isFalse);
      expect(weldValuesEqual('', '10K'), isTrue, reason: '一边空：不算不一致');
      expect(weldPackagesEqual('R0603', '0603'), isTrue);
      expect(weldPackagesEqual('0603', '1608'), isTrue);
      expect(weldPackagesEqual('0603', '0805'), isFalse);
      expect(weldPackagesEqual('SOT-23', 'SOT23'), isTrue);
      expect(weldPackagesEqual('', '0805'), isTrue);
    });
  });
}
