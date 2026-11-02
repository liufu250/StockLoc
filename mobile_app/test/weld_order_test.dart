import 'package:flutter_test/flutter_test.dart';
import 'package:stockloc_mobile/weld/weld_bom.dart';
import 'package:stockloc_mobile/weld/weld_order.dart';

WeldBomRow _row(String refs, String footprint, {String value = ''}) =>
    WeldBomRow(topRefs: refs.split(','), value: value, footprint: footprint);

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
    test('尺寸小的先、同秩用量多的先、用量相同位号自然序', () {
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
        'C1', // 0402
        'C10', // 0603，3 个
        'R1', // 0603，2 个
        'R2', // 0603，1 个，R2 在 R10 前
        'R10',
        'U1', // 大 IC 最后
      ]);
    });

    test('未匹配的行照常待在它的尺寸秩里，不会被丢到最后', () {
      // 排序只看封装/用量/位号，不看有没有匹配到库位
      final unmatchedSmall = _row('R5', '0402', value: '1K');
      final matchedBig = _row('C1', '0603', value: '100nF');
      final sorted = sortWeldRecommended([matchedBig, unmatchedSmall]);
      expect(sorted.first.refs, ['R5']);
      expect(sorted.last.refs, ['C1']);
    });

    test('分组头：秩 + 组内颗数', () {
      final groups = weldRecommendedGroups([
        _row('C1,C2', '0603', value: '100nF'),
        _row('R1', '0402', value: '1K'),
        _row('C3', '0603', value: '1uF'),
        _row('U1', 'LQFP-48'),
      ]);
      expect(groups.map((group) => group.label).toList(), [
        '0402',
        '0603',
        '大 IC',
      ]);
      expect(groups[1].rows.length, 2);
      expect(groups[1].rows.fold<int>(0, (sum, row) => sum + row.need), 3);
    });
  });
}
