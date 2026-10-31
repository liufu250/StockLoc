import 'package:flutter_test/flutter_test.dart';
import 'package:stockloc_mobile/label/category.dart';
import 'package:stockloc_mobile/label/content.dart';
import 'package:stockloc_mobile/label/prefs.dart';

/// 排版用的度量：测试里按「每个字符 10 像素」算，结果稳定可预期。
double measure(String text) => text.length * 10.0;

void main() {
  group('料号显示规则', () {
    test('芯片去掉 IC- 前缀（不区分大小写）', () {
      expect(displayPn('IC-STM32F103C8T6'), 'STM32F103C8T6');
      expect(displayPn('ic-ne555'), 'ne555');
      expect(displayPn('  IC-LM358  '), 'LM358');
    });

    test('阻值的 R 单位显示成 Ω', () {
      expect(displayPn('10R'), '10Ω');
      expect(displayPn('10R-0603'), '10Ω-0603');
      expect(displayPn('4.7R/1%'), '4.7Ω/1%');
      expect(displayPn('1R 0805'), '1Ω 0805');
    });

    test('不该动的 R 保持原样', () {
      expect(displayPn('0R1'), '0R1');
      expect(displayPn('RC0603FR-0710KL'), 'RC0603FR-0710KL');
      expect(displayPn('1KR'), '1KR');
    });

    test('空料号就是空字符串（排版时才印破折号）', () {
      expect(displayPn('   '), '');
      expect(const LabelContent(pn: '').printedPn, '—');
    });
  });

  group('规格行', () {
    test('封装和耐压同一行', () {
      expect(specParts('0603', '16V'), ['0603', '16V']);
      expect(specParts('0603', '16V').join(' '), '0603 16V');
    });

    test('耐压写在封装里时拆出来（旧数据）', () {
      expect(specParts('0805 50V', ''), ['0805', '50V']);
      expect(specParts('SOT-23 30V', ''), ['SOT-23', '30V']);
    });

    test('只有一个词元时原样保留', () {
      expect(specParts('SOT-23', ''), ['SOT-23']);
      expect(specParts('', ''), <String>[]);
    });
  });

  group('折行规则', () {
    test('优先在空格处断开', () {
      expect(wrapText('ABC DEF GHI', 70, measure), ['ABC', 'DEF GHI']);
    });

    test('没有空格时在 - _ / 之后断开', () {
      expect(wrapText('ABCD-EFGH', 50, measure), ['ABCD-', 'EFGH']);
      expect(wrapText('ABCD/EFGH', 50, measure), ['ABCD/', 'EFGH']);
      expect(wrapText('ABCD_EFGH', 50, measure), ['ABCD_', 'EFGH']);
    });

    test('分隔符自己放不下时单独占一行（和桌面端一致）', () {
      // 桌面端 `_wrap_text` 只在 current 里找最后一个分隔符再 +1；
      // 分隔符还没进 current 时只能先断行，这里保持同样的行为。
      expect(wrapText('ABCD-EFGH', 40, measure), ['ABCD', '-', 'EFGH']);
    });

    test('完全没有断点就逐字符拆开', () {
      expect(wrapText('AAAAAAAAAAAA', 40, measure), ['AAAA', 'AAAA', 'AAAA']);
    });

    test('单个字符比标签还宽也能兜底', () {
      expect(wrapText('ABCD', 5, measure), ['A', 'B', 'C', 'D']);
    });

    test('空文本给一行空串，宽度非法时不折行', () {
      expect(wrapText('  ', 100, measure), ['']);
      expect(wrapText('ABC DEF', 0, measure), ['ABC DEF']);
    });

    test('按实际字号选：大到放不下就缩（fitSize）', () {
      final size = fitSize(
        text: '123456',
        width: 60,
        maxSize: 40,
        minSize: 5,
        measure: (text, size) => text.length * size,
      );
      expect(size, lessThanOrEqualTo(10));
      expect(size, greaterThan(5));
    });
  });

  group('分类角标', () {
    test('常见分类', () {
      expect(labelTag('贴片电阻', '10K-0603'), '贴片电阻');
      expect(labelTag('', '0.1uF 0603 MLCC'), 'MLCC');
      expect(labelTag('STM32F103C8T6', 'STM32F103C8T6'), 'MCU');
      expect(labelTag('肖特基二极管', 'SS34'), '肖特基');
      expect(labelTag('TVS 二极管', 'P6SMB'), 'TVS');
      expect(labelTag('', 'IC-74HC595'), 'LOGIC');
      expect(labelTag('铝电解电容', '100uF'), 'ECAP');
      expect(labelTag('排针 2.54mm', 'PZ254'), 'CONN');
    });

    test('红外优先归二极管，传感器优先归传感器', () {
      expect(labelTag('红外发射管', 'IR333'), '红外');
      expect(labelTag('红外传感器', 'IR333'), 'SENSOR');
    });

    test('认不出就不印角标', () {
      expect(labelTag('奇怪的东西', 'X1'), '');
      expect(const LabelContent(pn: 'X1', name: '奇怪的东西').showTag, isFalse);
    });

    test('角标已经在大字料号里出现时不重复印', () {
      expect(const LabelContent(pn: 'MCU-STM32', name: '单片机').showTag, isFalse);
      expect(const LabelContent(pn: '10K-0603', name: '贴片电阻').showTag, isTrue);
    });
  });

  group('打印设置', () {
    test('默认值：203 dpi / 1 份 / 20×15mm / 无偏移', () {
      final prefs = LabelPrefs();
      expect(prefs.dpi, 203);
      expect(prefs.copies, 1);
      expect(prefs.widthMm, 20);
      expect(prefs.heightMm, 15);
      expect(prefs.offsetX, 0);
      expect(prefs.address, '');
    });

    test('存下来再读回来不变（JSON 往返）', () {
      final prefs = LabelPrefs(
        address: 'AA:BB:CC:DD:EE:FF',
        printerName: 'HM-T260L',
        dpi: 300,
        copies: 3,
        offsetX: -0.5,
        offsetY: 1.5,
        widthMm: 25,
        heightMm: 18,
      );
      final again = LabelPrefs.fromJson(prefs.toJson());
      expect(again.address, prefs.address);
      expect(again.printerName, prefs.printerName);
      expect(again.dpi, 300);
      expect(again.copies, 3);
      expect(again.offsetX, -0.5);
      expect(again.offsetY, 1.5);
      expect(again.widthMm, 25);
      expect(again.heightMm, 18);
    });

    test('文件被改坏时回落到默认值', () {
      final prefs = LabelPrefs.fromJson({'dpi': '不是数字', 'copies': null});
      expect(prefs.dpi, 203);
      expect(prefs.copies, 1);
    });
  });
}
