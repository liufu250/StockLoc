import 'package:flutter_test/flutter_test.dart';
import 'package:stockloc_mobile/weld/weld_bom.dart';
import 'package:stockloc_mobile/weld/weld_order.dart';

WeldBomRow _row(String refs, String footprint, {String value = ''}) =>
    WeldBomRow(topRefs: refs.split(','), value: value, footprint: footprint);

WeldBomRow _bottomRow(String refs, String footprint, {String value = ''}) =>
    WeldBomRow(bottomRefs: refs.split(','), value: value, footprint: footprint);

void main() {
  group('封装归一', () {
    test('去 _NEW、去尾部尺寸串、大小写与分隔符统一', () {
      expect(normalizeFootprint('0603_NEW'), '0603');
      expect(normalizeFootprint('R0603_NEW'), 'R0603');
      expect(normalizeFootprint('C0603_new'), 'C0603');
      expect(normalizeFootprint('SOD-323_L1.8-W1.3-LS2.5-RD'), 'SOD-323');
      expect(normalizeFootprint('QFN-32_5x5'), 'QFN-32');
      expect(normalizeFootprint('C0603（手焊）'), 'C0603');
      expect(normalizeFootprint('  '), '');
    });
  });

  group('尺寸秩', () {
    test('贴片公制/英制同秩', () {
      final rank = weldPackageRank('0603');
      expect(rank, 2);
      expect(weldPackageRank('0603_NEW'), rank);
      expect(weldPackageRank('C0603'), rank);
      expect(weldPackageRank('R0603'), rank);
      expect(weldPackageRank('1608'), rank);
      expect(weldPackageRank('0201'), 0);
      expect(weldPackageRank('1005'), 1);
      expect(weldPackageRank('0402'), 1);
      expect(weldPackageRank('0805'), 3);
      expect(weldPackageRank('2012'), 3);
      expect(weldPackageRank('1206'), 4);
      expect(weldPackageRank('3216'), 4);
      expect(weldPackageRank('1210'), 5);
      expect(weldPackageRank('1812'), 6);
      expect(weldPackageRank('2010'), 7);
      expect(weldPackageRank('2512'), 8);
      expect(weldPackageRank('F1206'), 4, reason: '保险丝按 1206 尺寸走');
      expect(weldPackageRank('LED_0805'), 3);
    });

    test('小信号管 / 中等 IC / 大 IC / 插件 / 大件', () {
      expect(weldPackageRank('SOD-323'), 9);
      expect(weldPackageRank('SOD323'), 9);
      expect(weldPackageRank('SOT-23-6_L2.9'), 9);
      expect(weldPackageRank('SMA_L4.3-W2.6'), 9);
      expect(weldPackageRank('LL-34_L3.5'), 9);
      expect(weldPackageRank('SC-70-5_L2.1'), 9);

      expect(weldPackageRank('SOT-89-3'), 10);
      expect(weldPackageRank('SOT-223'), 10);
      expect(weldPackageRank('SOIC-8_L4.9'), 10);
      expect(weldPackageRank('MSOP-10_L3.0'), 10);
      expect(weldPackageRank('TSSOP-24_L7.8'), 10);
      expect(weldPackageRank('QFN-32_5x5'), 10);
      expect(weldPackageRank('VQFN-20_L5.0'), 10);

      expect(weldPackageRank('SOIC-16_L9.9'), 11);
      expect(weldPackageRank('LQFP-48'), 11);
      expect(weldPackageRank('QFN-48_7x7'), 11);
      expect(weldPackageRank('TO-252-2'), 11);

      expect(weldPackageRank('DIP-8'), 12);
      expect(weldPackageRank('TO-220'), 12);
      expect(weldPackageRank('CONN-TH_2P-P5.08'), 12);
      expect(weldPackageRank('CAP-TH_L6.5'), 12);
      expect(weldPackageRank('RES-TH_L16.5'), 12);

      // 判据：能不能上回流焊台。能回流的一律算贴片
      expect(weldPackageRank('SW-SMD_4P-L4.2'), lessThan(12));
      expect(weldPackageRank('FPC-SMD_6P-P0.50'), lessThan(12));
      expect(weldPackageRank('CAP-SMD_BD6.3'), lessThan(12));
      expect(weldPackageRank('SW-4.5x4.5'), lessThan(12));
      expect(weldPackageRank('SMTD-CONN-2P'), lessThan(12));
      expect(weldPackageRank('CONN-表面贴装-2P'), lessThan(12));
      expect(weldPackageRank('CONN-SMD_1.0T-4P-WT'), lessThan(12));
      expect(weldPackageRank('FPC_P1.00-10P_软排'), lessThan(12));
      expect(weldPackageRank('SOT-89-3'), lessThan(12));
      expect(weldPackageRank('SOIC-8_L5.3'), lessThan(12));
      expect(weldPackageRank('QFN-32_L4.0'), lessThan(12));
      expect(weldPackageRank('USB-C_SMD-TYPE-C'), isNot(12));
      expect(weldPackageRank('SW-TH_4.5'), 12);
      expect(weldPackageRank('HDR-TH_1P-V-M'), 12);
      expect(weldPackageRank('SIP-3'), 12);
      // 模组/大件仍排在最后（13），不被 TH 标记抢到 12 之前
      expect(weldPackageRank('PWRM-TH_B0505S-1WR3'), 13);

      expect(weldPackageRank('BGA-64'), 13);
      expect(weldPackageRank('WLCSP-9'), 13);
      expect(weldPackageRank('WIRELM-SMD_ESP32-S3-WROOM-1U'), 13);
      expect(weldPackageRank('OUT2  RGBTFT  7寸'), 13);
    });

    test('认不出的封装不抢小件的位置', () {
      expect(weldPackageRank(''), 11);
      expect(weldPackageRank('M3螺丝'), 11);
    });
  });

  group('推荐顺序', () {
    test('量大的阻容先、同封装用量多的先、用量相同位号自然序', () {
      final rows = [
        _row('C10,C11,C12', 'C0603', value: '100nF'),
        _row('R1,R2', 'R0603', value: '10K'),
        _row('C1', '0402', value: '1uF'),
        _row('U1', 'LQFP-48'),
        _row('R10', 'R0603', value: '1K'),
        _row('R2', 'R0603', value: '2K2'),
      ];
      final sorted = sortWeldRecommended(rows);
      expect(sorted.map((row) => row.refs.first).toList(), [
        'C10', // 0603 整组 7 颗，最多
        'R1', // 组内 10K 共 2 颗
        'R10', // 组内 1K 与 2K2 各 1 颗，按值从小到大
        'R2',
        'C1', // 0402 整组只有 1 颗
        'U1', // 非阻容最后
      ]);
    });

    test('0603 与 0603S 算同一个封装组，排在一起', () {
      final sorted = sortWeldRecommended([
        _row('C1', '0603S', value: '100nF'),
        _row('R1', '0603', value: '10K'),
        _row('U1', 'LQFP-48'),
        _row('R2', '0805', value: '1K'),
      ]);
      expect(sorted.map((row) => row.refs.first).toList(), [
        'C1', // 0603/0603S 同组，整组 2 颗
        'R1',
        'R2', // 0805 整组 1 颗
        'U1',
      ]);
      expect(weldPackageFamily(sorted[0]), weldPackageFamily(sorted[1]));
    });

    test('同封装同值放一起（100nF / 0.1uF 算同一个值）', () {
      final sorted = sortWeldRecommended([
        _row('C19,C21', 'C0603', value: '100nF'),
        _row('C1,C2,C3', 'C0603', value: '10uF'),
        _row('C37,C40,C41,C42', 'C0603_NEW', value: '100nF'),
        _row('C5', 'C0603', value: '0.1uF'),
      ]);
      expect(sorted.map((row) => row.refs.first).toList(), [
        'C37', // 100nF/0.1uF 值组共 6 颗
        'C19',
        'C5',
        'C1', // 10uF 值组 3 颗
      ]);
    });

    test('未匹配的行照常待在它的封装组里，不会被丢到最后', () {
      // 排序只看封装/用量/位号，不看有没有匹配到库位
      final unmatchedSmall = _row('R5', '0402', value: '1K');
      final matchedBig = _row('C1', '0603', value: '100nF');
      final sorted = sortWeldRecommended([matchedBig, unmatchedSmall]);
      expect(sorted.first.refs, ['R5']);
      expect(sorted.last.refs, ['C1']);
    });

    test('能上回流焊的全部排在直插之前', () {
      final sorted = sortWeldRecommended([
        _row('J1', 'HDR-TH_1P-V-M'),
        _row('U1', 'LQFP-48'),
        _row('CN1', 'CONN-SMD_1.0T-4P-WT'),
        _row('R3', 'RES-TH_L16.5-W3.5'),
        _row('FPC1', 'FPC_P1.00-10P_软排'),
        _row('C1', '0603', value: '100nF'),
      ]);
      final order = sorted.map((row) => row.refs.first).toList();
      expect(order.sublist(order.length - 2), ['J1', 'R3']);
      expect(order.first, 'C1');
    });

    test('正反面分开排：先贴面 → 另一面 → 直插', () {
      final top = _row('R1', '0603', value: '10K');
      final bottom = _bottomRow('R9', '0603', value: '4K7');
      final through = _row('J1', 'HDR-TH_1P-V-M');
      final topFirst = sortWeldRecommended([through, bottom, top]);
      expect(topFirst.map((row) => row.refs.first).toList(), ['R1', 'R9', 'J1']);

      final bottomFirst = sortWeldRecommended(
        [through, bottom, top],
        firstSide: weldSideBottom,
      );
      expect(
        bottomFirst.map((row) => row.refs.first).toList(),
        ['R9', 'R1', 'J1'],
      );
    });

    test('板面标签与阶段：正/反/正反面/直插', () {
      final top = _row('R1', '0603', value: '10K');
      final bottom = _bottomRow('R9', '0603', value: '4K7');
      final both = WeldBomRow(
        topRefs: const ['R2'],
        bottomRefs: const ['R3'],
        footprint: '0603',
      );
      final through = _row('J1', 'HDR-TH_1P-V-M');
      expect(weldSideLabel(top), '正面');
      expect(weldSideLabel(bottom), '反面');
      expect(weldSideLabel(both), '正反面');
      expect(weldSideLabel(through), '直插');
      expect(weldRowPhase(top), 0);
      expect(weldRowPhase(bottom), 1);
      expect(weldRowPhase(both), 1);
      expect(weldRowPhase(through), 2);
      expect(weldRowPhase(bottom, firstSide: weldSideBottom), 0);
    });

    test('分组头：0603/0603S 同组 + 组内颗数', () {
      final groups = weldRecommendedGroups([
        _row('C1,C2', '0603', value: '100nF'),
        _row('R1', '0402', value: '1K'),
        _row('C3', '0603S', value: '1uF'),
        _row('U1', 'LQFP-48'),
      ]);
      expect(groups.map((group) => group.label).toList(), [
        '0603',
        '0402',
        '大 IC',
      ]);
      expect(groups[0].rows.length, 2);
      expect(groups[0].rows.fold<int>(0, (sum, row) => sum + row.need), 3);
    });
  });
}
