import 'dart:io';

import 'package:flutter_test/flutter_test.dart';
import 'package:stockloc_mobile/weld/weld_bom.dart';

import 'weld_fixtures.dart';

/// 真文件在 `data/exports/`（gitignored 的用户导出）。没有就跳过，
/// 其余用例用同样结构的最小 HTML。
File? _realHtml() {
  for (final path in const [
    '../data/exports/InteractiveBOM_PCB1_2026-10-30.html',
    'data/exports/InteractiveBOM_PCB1_2026-10-30.html',
  ]) {
    final file = File(path);
    if (file.existsSync()) return file;
  }
  return null;
}

void main() {
  group('真实立创 HTML', () {
    final file = _realHtml();
    test('82 行、188 个位号、字段口径与电脑端一致', () {
      if (file == null) {
        markTestSkipped('没有 data/exports/InteractiveBOM_PCB1_2026-10-30.html');
        return;
      }
      final board = parseWeldHtml(
        file.readAsStringSync(),
        sourceName: file.path,
      );
      expect(board.title, 'PCB1');
      expect(board.total, 82);
      expect(
        board.rows.fold<int>(0, (sum, row) => sum + row.need),
        188,
        reason: 'check_info.assembler_total_num = 188',
      );

      final row = board.rows.firstWhere(
        (item) =>
            item.value == '100nF' &&
            item.footprint == 'C0603' &&
            item.refs.contains('C2'),
      );
      expect(row.need, 15);
      expect(row.model, 'CL10B104KB8NNNC');
      expect(row.bottomRefs, isEmpty);

      // 阻容行按 (编号, 封装) 合并：同编号不同封装 C0603 / C0603_NEW 不合并
      final footprints = board.rows
          .where((item) => item.value == '4.7uF')
          .map((item) => item.footprint)
          .toSet();
      expect(footprints, containsAll(['C0603_NEW']));

      // hash 稳定：同一份文件再解析一次，行 key 与板子 key 完全一样
      final again = parseWeldHtml(file.readAsStringSync());
      expect(
        again.rows.map((item) => item.key).toList(),
        board.rows.map((item) => item.key).toList(),
      );
      expect(again.key, board.key);
    });
  });

  group('解析（不依赖真实文件）', () {
    test('立创导出：位号合并、顶层/底层、参数/型号/封装', () {
      final html = jlcHtml(
        designators: [
          {
            'des': 'R1',
            'lc_code': 'C25804,10kΩ',
            'ft_name': 'R0603',
            'cm': '10kΩ',
          },
          {
            'des': 'R2',
            'lc_code': 'C25804,10kΩ',
            'ft_name': 'R0603',
            'cm': '10kΩ',
          },
          {
            'des': 'C7',
            'lc_code': 'C1591,100nF',
            'ft_name': 'C0603',
            'cm': '100nF',
          },
        ],
        comps: {
          'C25804,10kΩ': {
            'value': '10kΩ',
            'Manufacturer Part': '0603WAF1002T5E',
          },
          'C1591,100nF': {'value': '100nF', 'Manufacturer Part': 'CL10B104'},
        },
      );
      final board = parseWeldHtml(html, sourceName: 'x.html');
      expect(board.title, 'PCB-T');
      expect(board.total, 2);
      final resistors = board.rows.firstWhere((row) => row.value == '10kΩ');
      expect(resistors.refs, ['R1', 'R2']);
      expect(resistors.need, 2);
      expect(resistors.model, '0603WAF1002T5E');
      expect(resistors.footprint, 'R0603');
      expect(board.rows.first.key, hasLength(16));
      expect(board.key, hasLength(16));
    });

    test('缺字段：没有 comp_info / 封装 / 参数也能出行的骨架', () {
      final html = jlcHtml(
        designators: [
          {'des': 'U1', 'lc_code': 'C999,', 'ft_name': 'SOP-8', 'cm': ''},
          {'des': 'D1', 'lc_code': '', 'ft_name': '', 'cm': 'SS34'},
        ],
      );
      final board = parseWeldHtml(html);
      expect(board.total, 2);
      final chip = board.rows.firstWhere((row) => row.refs.contains('U1'));
      expect(chip.value, '');
      expect(chip.model, '');
      expect(chip.footprint, 'SOP-8');
      final diode = board.rows.firstWhere((row) => row.refs.contains('D1'));
      expect(diode.value, 'SS34');
      expect(diode.footprint, '');
    });

    test('同一编号不同封装不合并（C0603 与 C0603_NEW）', () {
      final html = jlcHtml(
        designators: [
          {'des': 'C1', 'lc_code': 'C1', 'ft_name': 'C0603', 'cm': '100nF'},
          {'des': 'C2', 'lc_code': 'C1', 'ft_name': 'C0603_NEW', 'cm': '100nF'},
        ],
      );
      final board = parseWeldHtml(html);
      expect(board.total, 2);
      expect(board.rows.map((row) => row.footprint).toSet(), {
        'C0603',
        'C0603_NEW',
      });
    });

    test('行 hash 只跟内容有关：位号顺序变了 hash 不变', () {
      final one = parseWeldHtml(
        jlcHtml(
          designators: [
            {'des': 'R1', 'lc_code': 'C1', 'ft_name': 'R0603', 'cm': '10K'},
            {'des': 'R2', 'lc_code': 'C1', 'ft_name': 'R0603', 'cm': '10K'},
          ],
        ),
      );
      final two = parseWeldHtml(
        jlcHtml(
          designators: [
            {'des': 'R2', 'lc_code': 'C1', 'ft_name': 'R0603', 'cm': '10K'},
            {'des': 'R1', 'lc_code': 'C1', 'ft_name': 'R0603', 'cm': '10K'},
          ],
        ),
      );
      expect(one.key, two.key);
      expect(one.rows.first.token, two.rows.first.token);
      expect(one.rows.first.need, 2);
    });

    test('KiCad pcbdata 退路：both 与 分层两种写法', () {
      final both = parseWeldHtml(kicadHtml(), sourceName: 'board.html');
      expect(both.title, 'board');
      expect(both.total, 1);
      expect(both.rows.first.refs, ['C1', 'C2']);
      expect(both.rows.first.model, 'CL10B104');
      expect(both.rows.first.topRefs, ['C1', 'C2']);

      final split = parseWeldHtml(kicadHtml(twoLayers: true));
      expect(split.total, 2);
      final top = split.rows.firstWhere((row) => row.value == '100nF');
      final bottom = split.rows.firstWhere((row) => row.value == '10K');
      expect(top.topRefs, ['C1', 'C2']);
      expect(bottom.bottomRefs, ['R1']);
    });

    test('不是焊接 HTML：给一句能照做的提示', () {
      expect(
        () => parseWeldHtml('<html><body>hello</body></html>'),
        throwsA(isA<WeldParseException>()),
      );
      expect(() => parseWeldHtml('   '), throwsA(isA<WeldParseException>()));
    });
  });
}
