/// 汉印 HM-T260L 蓝牙位图协议（照搬桌面端 `stockloc/ui/printer_hanma.py`）。
///
/// 每 10 行一条变体 `GS v 0`：
/// `1D 76 30 30` + 每行字节数(2,LE) + 行数(2,LE) + LZO 长度(4,LE) + LZO 数据。
/// 整包前缀 260 个 0 + `1D 73 65 74 70 01`（GS setp 01），末尾 `12 0C`。
/// 位图里 1=黑、0=白（和 TSPL 相反）。
///
/// LZO 只用字面量流（不做匹配压缩）：每段 = 字面量游程头 + 原始字节 +
/// `11 00 00`（LZO1X 的流结束标记）。合法 LZO1X 数据，`lzokay.decompress`
/// 能直接解回，体积只比原始位图多 2% 左右。
library;

import 'dart:typed_data';

/// 每个 `GS v 0` 带的行数。
const int hanmaBandRows = 10;

/// 整包前缀：260 个 0 + GS setp 01。
final Uint8List hanmaPrefix = Uint8List.fromList(
  <int>[...List<int>.filled(260, 0), 0x1d, 0x73, 0x65, 0x74, 0x70, 0x01],
);

/// 整包结尾。
const List<int> hanmaFooter = [0x12, 0x0c];

/// LZO1X 流结束标记（解码器看到「距离 0 的匹配」就收尾）。
const List<int> lzoEndMarker = [0x11, 0x00, 0x00];

/// 把数据包成纯字面量的 LZO1X 流，和 `lzokay.decompress` 互通。
///
/// 格式：长度 ≤ 238 时头是一个字节 `17 + n`；更长时头是 `0x00`、
/// 若干 `0x00`（每个代表 255）和最后一个非零字节（解码器按 `18 + 255*k + last` 算）。
/// 末尾必须有 `11 00 00`，否则解码器会一直找匹配而报 input overrun。
Uint8List lzo1xStore(Uint8List data) {
  if (data.isEmpty) return Uint8List(0);
  final out = BytesBuilder(copy: false);
  if (data.length <= 238) {
    out.addByte(17 + data.length);
  } else {
    out.addByte(0);
    var rest = data.length - 18;
    while (rest > 255) {
      rest -= 255;
      out.addByte(0);
    }
    if (rest <= 0) {
      // 正常不会发生（n > 238 时 rest ≥ 221）；留个兜底，别发出非法流。
      throw ArgumentError('LZO 字面量游程长度异常：${data.length}');
    }
    out.addByte(rest);
  }
  out.add(data);
  out.add(lzoEndMarker);
  return out.toBytes();
}

/// 一条 `GS v 0` 带。
class HanmaBand {
  const HanmaBand({required this.raw, required this.rows});

  /// 行拼接后的原始位图字节（[rows] × widthBytes）。
  final Uint8List raw;
  final int rows;
}

/// 按 10 行切带，并去掉底部整行全白的部分（驱动只发到最后一个非空行）。
List<HanmaBand> hanmaBands(Uint8List raster, int widthBytes, int height) {
  final last = _lastInkRow(raster, widthBytes, height);
  final bands = <HanmaBand>[];
  for (var start = 0; start < last; start += hanmaBandRows) {
    final rows = (last - start) < hanmaBandRows ? last - start : hanmaBandRows;
    bands.add(
      HanmaBand(
        raw: Uint8List.sublistView(raster, start * widthBytes, (start + rows) * widthBytes),
        rows: rows,
      ),
    );
  }
  return bands;
}

/// 最后一个有黑点的行号 + 1（全白返回 0）。
int _lastInkRow(Uint8List raster, int widthBytes, int height) {
  for (var y = height - 1; y >= 0; y--) {
    final offset = y * widthBytes;
    for (var x = 0; x < widthBytes; x++) {
      if (raster[offset + x] != 0) return y + 1;
    }
  }
  return 0;
}

/// 生成完整打印包；[copies] > 1 时整个包重复（打印机自己不会复印）。
Uint8List buildHanmaPayload({
  required Uint8List raster,
  required int widthBytes,
  required int height,
  int copies = 1,
}) {
  final body = BytesBuilder(copy: false);
  for (final band in hanmaBands(raster, widthBytes, height)) {
    final compressed = lzo1xStore(band.raw);
    body.add(const [0x1d, 0x76, 0x30, 0x30]);
    body.add(_uint16(widthBytes));
    body.add(_uint16(band.rows));
    body.add(_uint32(compressed.length));
    body.add(compressed);
  }

  final payload = BytesBuilder(copy: false)..add(hanmaPrefix);
  final hasBody = body.isNotEmpty;
  payload.add(body.toBytes());
  if (hasBody) payload.add(hanmaFooter);

  final unit = payload.toBytes();
  final repeat = copies < 1 ? 1 : copies;
  if (repeat == 1) return unit;

  final out = Uint8List(unit.length * repeat);
  for (var i = 0; i < repeat; i++) {
    out.setRange(i * unit.length, (i + 1) * unit.length, unit);
  }
  return out;
}

Uint8List _uint16(int value) =>
    Uint8List(2)..buffer.asByteData().setUint16(0, value & 0xffff, Endian.little);

Uint8List _uint32(int value) =>
    Uint8List(4)..buffer.asByteData().setUint32(0, value & 0xffffffff, Endian.little);
