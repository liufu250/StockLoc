import 'package:flutter_test/flutter_test.dart';
import 'package:stockloc_mobile/weld/value_parse.dart';

void main() {
  group('编码与简写命中（验收表）', () {
    test('104 同时命中 100nF 电容组与 100kΩ 电阻组', () {
      expect(searchMatchesValue('104', '100nF'), isTrue);
      expect(searchMatchesValue('104', '100k'), isTrue);
      expect(searchMatchesValue('104', '10k'), isFalse);
    });

    test('104电容 只命中电容', () {
      expect(searchMatchesValue('104电容', '100nF'), isTrue);
      expect(searchMatchesValue('104电容', '100k'), isFalse);
      expect(kindHintOf('104电容'), ValueKind.capacitance);
    });

    test('100n / 100nF / 0.1uF / 100000pF 是同一组', () {
      for (final q in ['100n', '100nF', '0.1uF', '100000pF', '0.1µF']) {
        expect(searchMatchesValue(q, '100nF'), isTrue, reason: q);
        expect(searchMatchesValue(q, '100n'), isTrue, reason: q);
      }
    });

    test('3400 → 340Ω（4 位编码）+ 3.4kΩ（裸数值）', () {
      expect(searchMatchesValue('3400', '340R'), isTrue);
      expect(searchMatchesValue('3400', '3.4k'), isTrue);
      expect(searchMatchesValue('3400', '34R'), isFalse);
    });

    test('3k4 / 3k3 / 4R7 / 1002', () {
      expect(searchMatchesValue('3k4', '3.4k'), isTrue);
      expect(searchMatchesValue('3k3', '3.3k'), isTrue);
      expect(searchMatchesValue('4R7', '4.7'), isTrue);
      expect(searchMatchesValue('4R7', '4.7R'), isTrue);
      expect(searchMatchesValue('1002', '10k'), isTrue);
      expect(searchMatchesValue('1002', '2k'), isFalse);
    });

    test('0603 不因值匹配命中任何组，只当封装', () {
      expect(looksLikeFootprint('0603'), isTrue);
      expect(searchMatchesValue('0603', '100nF'), isFalse);
      expect(searchMatchesValue('0603', '60k'), isFalse);
    });

    test('位号不参与值匹配', () {
      expect(searchMatchesValue('C11', '100nF'), isFalse);
    });
  });

  group('边界', () {
    test('0R / 0.1R', () {
      expect(searchMatchesValue('0R', '0R'), isTrue);
      expect(searchMatchesValue('0.1R', '0.1R'), isTrue);
      expect(searchMatchesValue('0.1R', '10R'), isFalse);
    });

    test('10u / 1n / 2.2uF / 470uF', () {
      expect(searchMatchesValue('10u', '10uF'), isTrue);
      expect(searchMatchesValue('1n', '1nF'), isTrue);
      expect(searchMatchesValue('2.2uF', '2.2uF'), isTrue);
      expect(searchMatchesValue('470uF', '470uF'), isTrue);
      expect(searchMatchesValue('470uF', '47uF'), isFalse);
    });

    test('相对误差 0.05% 以内算相等', () {
      expect(searchMatchesValue('100nF', '100.02nF'), isTrue);
      expect(searchMatchesValue('100nF', '100.4nF'), isFalse);
    });

    test('空串 / 非值字符串不命中', () {
      expect(searchMatchesValue('', '100nF'), isFalse);
      expect(searchMatchesValue('abc', '100nF'), isFalse);
    });
  });

  group('归一化显示', () {
    String label(String raw) {
      final list = parseValue(raw);
      expect(list, isNotEmpty, reason: raw);
      return formatValue(list.first);
    }

    test('104 → 100nF（第一个候选是电容）', () {
      expect(label('104'), '100nF');
    });

    test('常见值', () {
      expect(label('100k'), '100kΩ');
      expect(label('3.4k'), '3.4kΩ');
      expect(label('4R7'), '4.7Ω');
      expect(label('0.1uF'), '100nF');
      expect(label('100000pF'), '100nF');
      expect(label('470uF'), '470uF');
    });
  });
}
