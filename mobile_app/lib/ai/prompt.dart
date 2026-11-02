import 'dart:math' as math;

import 'settings.dart';

/// 整图识图的提示词与预算，逐字照搬桌面端 `stockloc/ai_client.py`：
/// `CELL_PROMPT` / `_cell_prompt` / `_retry_cell_prompt` / `_photo_budget`。
///
/// 两端用同一套提示词和同一份结果 JSON 形状，识别结果可以互相核对。

const String kAiSystemPrompt = '只输出要求的 JSON，不要 Markdown 代码块，不要输出分析、思考或解释过程。';

const String kCellPrompt = '''你在读取电子元件库位盒照片。照片里是一个规则的行列格子盒，可能旋转、斜拍或透视。
请直接看整张照片，逐格读取格子中白色标签上的文字。
只返回 JSON，不要 Markdown：
{schema}
cells 是数组的数组，不要对象、不要字段名；每格 5 个值，依次是
[row, col, raw, pn, name]。
row/col 从 0 开始。只返回读得出内容的格子；空格和完全读不清的格子直接省略，不要占位，cells 可以少于总格数。
raw 是标签原文；pn 只写值或型号（如 10K、100nF、SY8301ABC），封装、耐压、备注由程序从 raw 解析，不要输出。读不清的 pn 留空。
name 只填你能确定的实际小类；普通贴片电阻、电容、电感留空，程序会自动补。连接器要按标签系列/文字和外形判断，只能从这些实际小类里选：排针、排母、线对板针座、胶壳(线对板 / 线对线)、胶壳端子、FFC / FPC连接器、FFC连接线(柔性扁平线缆)、USB连接器、DC电源连接器、音频连接器(耳机)、以太网连接器(RJ45 RJ11)、IDC刺破式连接器(牛角 / 简牛)。FPC/FFC 填 FFC / FPC连接器；Type-C/USB 母座或公头填 USB连接器；MX1.25/XH2.54/PH2.0/SH1.0 等线对板：胶壳/母座填 胶壳(线对板 / 线对线)，针座/公座填 线对板针座，压接端子填 胶壳端子；2.54 母座/排母填 排母，排针/公座填 排针。连接器只有针数/间距、分不清结构时填「连接器」，不要编造“母座/插座/针座/端子/胶壳”这种非目录名；其他类别不要用“传感器/存储器/芯片”这种大类泛称。
{grid_note}
料号示例：0.1Ω 写 0.1R，51Ω 写 51R，1KΩ 写 1K。不要猜、不要补全。''';

const String _cellsExample = '[[0,0,"标签原文","料号或型号","类型（可空）"]]';

// 整图识图的体积/输出预算：默认关思考，空格不占输出，只回 4 个字段。
const int photoMaxSideSmall = 1280;
const int photoMaxSideLarge = 1440;
const int photoTokenBase = 1200;
const int photoTokensPerCell = 80;
const int photoTokenCap = 8000;

/// 图片长边上限与输出预算（`_photo_budget`）。
({int maxSide, int maxTokens}) photoBudget(
  int rows,
  int cols,
  AiThinking thinking,
) {
  final cells = rows * cols < 1 ? 1 : rows * cols;
  final maxSide = cells <= 30 ? photoMaxSideSmall : photoMaxSideLarge;
  final base = math.min(
    photoTokenCap,
    photoTokenBase + cells * photoTokensPerCell,
  );
  final maxTokens = switch (thinking) {
    AiThinking.off => base,
    AiThinking.low => math.min(30000, math.max(16000, base * 2)),
    AiThinking.high => 30000,
  };
  return (maxSide: maxSide, maxTokens: maxTokens);
}

/// 整图提示词。`hasQuad` = 手机已经按行列对齐（我们按均匀网格裁剪），
/// 让模型不要再返回 corners，省输出。
String cellPrompt(int rows, int cols, {bool hasQuad = false}) {
  final String schema;
  final String gridNote;
  if (!hasQuad) {
    schema = '{"corners":[[x,y],[x,y],[x,y],[x,y]],"confidence":0.0,"cells":'
        '$_cellsExample}';
    gridNote = 'corners 顺序是左上、右上、右下、左下，坐标用整张照片 0~1 归一化比例；'
        '不要框托盘外沿，要框最外圈格子的边界。';
  } else {
    schema = '{"confidence":0.0,"cells":$_cellsExample}';
    gridNote = '网格已经对好，不要返回 corners，也不要改网格。';
  }
  final prompt = kCellPrompt
      .replaceAll('{schema}', schema)
      .replaceAll('{grid_note}', gridNote);
  return '$prompt\n这个盒子是 $rows 行 × $cols 列，共 ${rows * cols} 格。'
      '\n直接给最终 JSON，不要写分析过程。';
}

/// 第一次输出截断/为空时的短重试提示，强制不思考，减少再次失败。
String retryCellPrompt(int rows, int cols, {bool hasQuad = false}) {
  final String schema;
  final String corners;
  if (!hasQuad) {
    schema = '{"corners":[[x,y],[x,y],[x,y],[x,y]],"confidence":0.0,'
        '"cells":[[row,col,raw,pn,name],...]}';
    corners = 'corners 顺序左上、右上、右下、左下，用整张照片 0~1 归一化比例；';
  } else {
    schema = '{"confidence":0.0,"cells":[[row,col,raw,pn,name],...]}';
    corners = '网格已经对好，不要返回 corners；';
  }
  return '你在读取电子元件库位盒照片。只返回 JSON 对象，不要 Markdown、不要解释：'
      '$schema。每格 5 个值，row/col 从 0 开始；只返回有字/有内容的格子，空格直接省略。'
      'raw 是标签原文；pn 只写料号或型号；name 只填确定的立创实际小类，不确定留空。'
      '$corners这个盒子是 $rows 行 × $cols 列，共 ${rows * cols} 格。';
}
