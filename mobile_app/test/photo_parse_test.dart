// 拍照识图的纯逻辑测试：提示词之外的解析、清洗、重排过滤都在这里兜住。
import 'dart:convert';

import 'package:flutter_test/flutter_test.dart';
import 'package:stockloc_mobile/ai/photo_parse.dart';

void main() {
  group('标签文字归一化', () {
    test('Ω / µ / 全角逗号', () {
      expect(normalizeLabel('1KΩ'), '1KR');
      expect(normalizeLabel('0.1µF'), '0.1uF');
      expect(normalizeLabel('10，000'), '10.000');
      expect(normalizeLabel('  51 OHM '), '51 R');
    });
  });

  group('parseLabel', () {
    test('电阻：值 + 封装', () {
      final parsed = parseLabel('4K7 0805');
      expect(parsed.pn, '4K7');
      expect(parsed.spec, '0805');
      expect(parsed.name, '贴片电阻');
    });

    test('电阻：带 Ω 的值', () {
      final parsed = parseLabel('0.1Ω 1206');
      expect(parsed.pn, '0.1R');
      expect(parsed.spec, '1206');
    });

    test('电容：值 + 单位 + 耐压', () {
      final parsed = parseLabel('100nF 50V 0603');
      expect(parsed.pn, '100nF');
      expect(parsed.spec, '0603');
      expect(parsed.voltage, '50V');
      expect(parsed.name, 'MLCC');
    });

    test('电容：µ 归一', () {
      final parsed = parseLabel('2.2µF 25V 0805');
      expect(parsed.pn, '2.2uF');
      expect(parsed.voltage, '25V');
    });

    test('电感', () {
      final parsed = parseLabel('10uH 1206');
      expect(parsed.pn, '10uH');
      expect(parsed.name, '贴片电感');
    });

    test('LED 取颜色', () {
      final parsed = parseLabel('LED-RED');
      expect(parsed.pn, 'LED-RED');
      expect(parsed.name, 'LED');
    });

    test('保险丝', () {
      final parsed = parseLabel('FUSE-0.1A');
      expect(parsed.pn, 'FUSE-0.1A');
      expect(parsed.name, '保险丝');
    });

    test('芯片型号码不猜值', () {
      final parsed = parseLabel('STM32F103C8T6 LQFP48');
      expect(parsed.pn, '');
      expect(parsed.spec, '');
      expect(parsed.name, '');
    });

    test('中文备注保留，直插算封装', () {
      final parsed = parseLabel('10K 直插电阻');
      expect(parsed.spec, '直插');
      expect(parsed.note.contains('直插'), isTrue);
    });
  });

  group('extractJson', () {
    test('带 Markdown 围栏', () {
      final text = '好，结果如下：\n```json\n{"cells":[[0,0,"10K","10K",""]]}\n```\n完。';
      expect(extractJson(text), '{"cells":[[0,0,"10K","10K",""]]}');
    });

    test('前后有解释、字符串里有花括号', () {
      final text = '{"note":"a}b","cells":[]} 后面还有字';
      expect(extractJson(text), '{"note":"a}b","cells":[]}');
    });

    test('没有 JSON 返回 null', () {
      expect(extractJson('我只想思考一下'), isNull);
      expect(decodeJsonLoose('不是 JSON'), isNull);
    });
  });

  group('parseCells', () {
    test('列表形式：越界、重复、空格都处理', () {
      final cells = parseCells({
        'cells': [
          [1, 2, '10K 0805', '10K', ''],
          [9, 9, '越界', 'X', ''],
          [1, 2, '22K 0603', '22K', ''], // 同格后到覆盖
          [0, 0, '', '', ''], // 空标签丢弃
          [0, 1, '100nF 50V 0805', '', ''],
        ],
      }, rows: 2, cols: 3);
      expect(cells, hasLength(2));
      expect(cells.first.row, 0);
      expect(cells.first.col, 1);
      expect(cells.first.pn, '100nF');
      expect(cells.first.spec, '0805');
      expect(cells.first.voltage, '50V');
      expect(cells.last.pn, '22K');
      expect(cells.last.confidence, greaterThan(0));
    });

    test('对象形式：料号里带封装时拆开', () {
      final cells = parseCells({
        'cells': [
          {
            'row': 0,
            'col': 2,
            'raw': '10K',
            'pn': '10K-0603',
            'name': '贴片电阻',
            'confidence': 0.4,
          },
        ],
      }, rows: 1, cols: 3);
      expect(cells, hasLength(1));
      expect(cells.first.pn, '10K');
      expect(cells.first.spec, '0603');
      expect(cells.first.confidence, closeTo(0.4, 1e-9));
    });

    test('没有 cells 字段返回空', () {
      expect(parseCells(null, rows: 3, cols: 3), isEmpty);
      expect(parseCells('乱码', rows: 3, cols: 3), isEmpty);
    });
  });

  group('parseItems', () {
    test('读未填字段时用标签原文补', () {
      final items = parseItems({
        'items': [
          {'pn': '10K', 'spec': '', 'qty': 100, 'raw': '10K 0603'},
          {'pn': '', 'raw': '100nF 20% 50V 0805'},
          {'pn': '', 'raw': '看不清的东西'},
        ],
      });
      expect(items, hasLength(2));
      expect(items.first.pn, '10K');
      expect(items.first.spec, '0603');
      expect(items.first.qty, 100);
      expect(items.last.pn, '100nF');
      expect(items.last.spec, '0805');
      expect(items.last.voltage, startsWith('50V'));
    });
  });

  group('parseMoves', () {
    test('id 必须已知，位置合法且不重复', () {
      final moves = parseMoves({
        'moves': [
          {'id': '0,0', 'row': 1, 'col': 1, 'photo': '10K'},
          {'id': '0,0', 'row': 1, 'col': 2}, // 重复 id
          {'id': '9,9', 'row': 0, 'col': 0}, // 未知 id
          {'id': '1,1', 'row': 1, 'col': 1}, // 目标重复
          {'id': '1,1', 'row': 5, 'col': 0}, // 越界
        ],
      }, knownIds: {'0,0', '1,1'}, rows: 3, cols: 3);
      expect(moves, hasLength(1));
      expect(moves.first.id, '0,0');
      expect(moves.first.row, 1);
      expect(moves.first.photo, '10K');
    });
  });

  group('freeMoves', () {
    test('目标有料且不挪走：拒绝', () {
      final accepted = freeMoves(
        {'0,0': '1,1'},
        {'0,0', '1,1'},
      );
      expect(accepted, isEmpty);
    });

    test('链式/交换：目标自己也会挪走就允许', () {
      final accepted = freeMoves(
        {'0,0': '0,1', '0,1': '0,0'},
        {'0,0', '0,1'},
      );
      expect(accepted, {'0,0': '0,1', '0,1': '0,0'});
    });

    test('两条指向同一目标：只保留先到的一条', () {
      final accepted = freeMoves(
        {'0,0': '1,0', '0,1': '1,0'},
        {'0,0', '0,1'},
      );
      expect(accepted, {'0,0': '1,0'});
    });

    test('目标空格：允许', () {
      final accepted = freeMoves(
        {'0,0': '2,2'},
        {'0,0'},
      );
      expect(accepted, {'0,0': '2,2'});
    });
  });

  group('提示词', () {
    test('盒子的行列写进提示词', () {
      final prompt = cellPrompt(rows: 4, cols: 7);
      expect(prompt.contains('4 行 × 7 列'), isTrue);
      expect(prompt.contains('共 28 格'), isTrue);
      expect(prompt.contains('"cells"'), isTrue);
    });

    test('重排提示词带上现有格位', () {
      final prompt = reorderPrompt(
        rows: 2,
        cols: 2,
        entriesJson: jsonEncode([
          {'id': '0,0', 'label': '1', 'pn': '10K'},
        ]),
      );
      expect(prompt.contains('"id":"0,0"'), isTrue);
      expect(prompt.contains('2 行 × 2 列'), isTrue);
    });
  });
}
