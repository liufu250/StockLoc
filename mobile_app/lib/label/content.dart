/// 标签内容规则（纯 Dart，可单测）。
///
/// 对齐桌面端 `stockloc/ui/label.py` + `stockloc/bom.py` 的显示规则：
/// 料号去 `IC-` 前缀、阻值末位 `R` 显示成 `Ω`、封装与耐压同一行、
/// 超宽文本优先在空格 / `-` / `_` / `/` 处折行。
library;

import 'category.dart';

final RegExp _icPrefix = RegExp(r'^IC-', caseSensitive: false);

/// 电阻单位：数值后的单个 `R`（后面是结尾或分隔符）→ `Ω`。
/// 桌面端 `RES_R_UNIT` 是 `^(\d+(?:\.\d+)?)R(?=$|[-_/\s])`，只认料号开头的阻值。
final RegExp _resRUnit = RegExp(r'^(\d+(?:\.\d+)?)R(?=$|[-_/\s])', caseSensitive: false);

final RegExp _voltageToken = RegExp(r'^\d+(?:\.\d+)?\s*V$', caseSensitive: false);

/// 标签上的料号：芯片去掉 `IC-` 前缀，电阻的 `R` 单位显示成 `Ω`。
String displayPn(String pn) {
  final stripped = pn.trim().replaceFirst(_icPrefix, '');
  return stripped.replaceFirstMapped(_resRUnit, (m) => '${m[1]}Ω');
}

/// 标签上的规格：封装与耐压拆开后再拼成一行（`0805 50V`）。
///
/// 旧数据会把耐压写在封装里，只有一个 `xxV` 词元时把它拆出来。
List<String> specParts(String spec, String voltage) {
  var package = spec.trim();
  var volts = voltage.trim();
  if (volts.isEmpty) {
    final tokens = package.split(RegExp(r'\s+')).where((t) => t.isNotEmpty).toList();
    final found = tokens.where(_voltageToken.hasMatch).toList();
    if (found.length == 1) {
      package = tokens.where((t) => t != found.first).join(' ');
      volts = found.first;
    }
  }
  return [package, volts].where((t) => t.isNotEmpty).toList();
}

/// 断行时优先在这些字符之后断开（和桌面端 `BREAK_CHARS` 一致）。
const String breakChars = ' -_/';

/// 把文本拆成不超过 [width] 的若干行；优先在空格 / `-` / `_` / `/` 处断。
///
/// [measure] 是「这段文字有多宽」的度量函数，排版时由 TextPainter 提供，
/// 单测里换成按字符数估算的实现即可。
List<String> wrapText(String text, double width, double Function(String) measure) {
  final source = text.trim();
  if (source.isEmpty) return [''];
  if (width <= 0) return [source];

  final lines = <String>[];
  var current = '';
  for (final ch in source.split('')) {
    final candidate = current + ch;
    if (current.isEmpty || measure(candidate) <= width) {
      current = candidate;
      continue;
    }
    var cut = -1;
    for (final sep in breakChars.split('')) {
      final index = current.lastIndexOf(sep);
      if (index > cut) cut = index;
    }
    cut += 1;
    if (cut > 0 && cut < current.length) {
      lines.add(current.substring(0, cut).trimRight());
      current = current.substring(cut) + ch;
    } else {
      lines.add(current.trimRight());
      current = ch;
    }
  }
  if (current.isNotEmpty) lines.add(current.trimRight());

  // 极窄标签或单个字符超宽时，兜底逐字符拆开，保证每行尽量不超宽。
  final result = <String>[];
  for (var line in lines) {
    line = line.trim();
    while (line.length > 1 && measure(line) > width) {
      var cut = 1;
      while (cut < line.length && measure(line.substring(0, cut + 1)) <= width) {
        cut++;
      }
      result.add(line.substring(0, cut));
      line = line.substring(cut);
    }
    if (line.isNotEmpty) result.add(line);
  }
  return result.isEmpty ? [''] : result;
}

/// 从大往小找能放下 [text] 的字号（每轮 ×0.93，和桌面端一样）。
double fitSize({
  required String text,
  required double width,
  required double maxSize,
  required double minSize,
  required double Function(String text, double size) measure,
}) {
  var size = maxSize;
  final floor = minSize < 1 ? 1.0 : minSize;
  while (size > floor) {
    if (measure(text, size) <= width) return size;
    size *= 0.93;
  }
  return floor;
}

/// 标签上要印的一条料：料号 + 名称 + 规格 + 立创编号 + 格位。
class LabelContent {
  const LabelContent({
    required this.pn,
    this.name = '',
    this.spec = '',
    this.voltage = '',
    this.lcsc = '',
    this.cellLabel = '',
  });

  /// 料号（未处理，排版时按 [displayPn] 显示）。
  final String pn;
  final String name;
  final String spec;
  final String voltage;
  final String lcsc;

  /// 左下角格位号，例如 `2-13`。
  final String cellLabel;

  /// 大字料号；料号为空时印一个破折号，和桌面端一致。
  String get printedPn {
    final text = displayPn(pn);
    return text.isEmpty ? '—' : text;
  }

  /// 规格行：封装 + 耐压同一行。
  String get specLine => specParts(spec, voltage).join(' ');

  /// 右下角分类短名。
  String get tag => labelTag(name, pn);

  /// 角标已经能在大字料号里看到就不重复印。
  bool get showTag {
    final text = tag;
    if (text.isEmpty) return false;
    return !printedPn.toUpperCase().contains(text.toUpperCase());
  }
}
