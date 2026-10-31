"""跨语言验收：Dart 生成的 LZO 字面量流 / 汉印整包，用 Python 的 lzokay 校验。

用法（先跑 Dart 侧导出样本）：

    cd mobile_app
    flutter test test/lzo_interop_test.dart        # 写 build/lzo_interop/
    py -3.12 tool/lzo_check.py                     # 本脚本
    py -3.12 tool/lzo_check.py --render-compare    # 另外对比桌面端 render_mono

校验三件事：
1. 每条 LZO 流都能被 `lzokay.decompress` 解回、且和原始位图逐字节相等；
2. Dart 整包的头部字段（宽字节数 / 行数 / LZO 长度 / 份数 / 前缀 / 结尾）
   和 Python `printer_hanma.build_payload` 在同样位图下完全一致；
3. 字面量流相对原始数据、相对 lzokay.compress 的体积膨胀。
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

import lzokay

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from stockloc.ui.printer_hanma import FOOTER, PREFIX, build_payload  # noqa: E402

SAMPLES = Path(__file__).resolve().parents[1] / "build" / "lzo_interop"


def parse_payload(payload: bytes) -> tuple[list[dict], int]:
    """按 GS v 0 解析整包，返回 (带列表, 结尾起始位置)。"""
    index = len(PREFIX)
    if not payload.startswith(PREFIX):
        raise AssertionError("payload 开头不是 PREFIX")
    bands: list[dict] = []
    while payload[index : index + 4] == b"\x1d\x76\x30\x30":
        width = int.from_bytes(payload[index + 4 : index + 6], "little")
        rows = int.from_bytes(payload[index + 6 : index + 8], "little")
        size = int.from_bytes(payload[index + 8 : index + 12], "little")
        data = payload[index + 12 : index + 12 + size]
        bands.append({"width": width, "rows": rows, "size": size, "lzo": data})
        index += 12 + size
    return bands, index


def check_case(name: str) -> dict:
    raster = (SAMPLES / f"{name}.raster").read_bytes()
    payload = (SAMPLES / f"{name}.payload").read_bytes()
    meta = json.loads((SAMPLES / f"{name}.meta.json").read_text(encoding="utf-8"))
    width_bytes = meta["width_bytes"]
    height = meta["height"]
    copies = meta["copies"]

    bands, tail = parse_payload(payload)
    unit_len = tail + (len(FOOTER) if bands else 0)
    unit = payload[:unit_len]
    assert payload == unit * copies, f"{name}: 份数不是整包重复"
    if bands:
        assert unit[tail : tail + len(FOOTER)] == FOOTER, f"{name}: 缺结尾 12 0C"
    else:
        assert unit == PREFIX, f"{name}: 空白包应当只有前缀"

    # 1) 逐带解压，和位图对应行比对
    decoded = bytearray()
    raw_bytes = 0
    packed_bytes = 0
    py_compressed = 0
    for band in bands:
        out = lzokay.decompress(band["lzo"], band["width"] * band["rows"])
        start = len(decoded)
        decoded += out
        raw_bytes += band["width"] * band["rows"]
        packed_bytes += band["size"]
        py_compressed += len(lzokay.compress(raster[start : start + len(out)]))
        assert out == raster[start : start + len(out)], f"{name}: 第 {len(decoded)} 字节处不一致"

    # 底部整行全白会被裁掉，所以解码结果应当是 raster 的前缀
    assert raster[: len(decoded)] == decoded, f"{name}: 解压结果不是位图前缀"
    trimmed = raster[len(decoded) :]
    assert all(byte == 0 for byte in trimmed), f"{name}: 被裁掉的行不是全白"

    # 2) 用 Python 的 build_payload 生成同一位图的整包，比对结构
    ref = build_payload(raster, width_bytes, height, copies)
    ref_bands, ref_tail = parse_payload(ref)
    assert len(ref_bands) == len(bands), f"{name}: 带数量不一致"
    for left, right in zip(bands, ref_bands):
        assert left["width"] == right["width"], f"{name}: 宽字节数不一致"
        assert left["rows"] == right["rows"], f"{name}: 行数不一致"
    ref_unit_len = ref_tail + (len(FOOTER) if ref_bands else 0)
    assert ref[: len(PREFIX)] == unit[: len(PREFIX)], f"{name}: 前缀不一致"
    assert ref[ref_tail:ref_unit_len] == unit[tail:unit_len], f"{name}: 结尾不一致"
    assert ref == build_payload(raster, width_bytes, height, copies)

    return {
        "name": name,
        "width_bytes": width_bytes,
        "height": height,
        "copies": copies,
        "bands": len(bands),
        "rows_printed": sum(b["rows"] for b in bands),
        "raw": raw_bytes,
        "packed": packed_bytes,
        "py_compressed": py_compressed,
        "payload": len(payload),
        "ref_payload": len(ref),
        "trimmed_rows": (len(raster) - len(decoded)) // width_bytes if width_bytes else 0,
    }


def render_compare() -> None:
    """同一字体下，桌面端 render_mono 和 Dart 位图的差异（可选）。"""
    import os

    # 注意：offscreen 平台在这台机器上枚举不到字体（QFontDatabase.families() 为空），
    # 会退回成方块字形，所以这里用真实平台插件（只画到 QImage，不弹窗）。
    os.environ["QT_QPA_PLATFORM"] = "windows"
    from PySide6.QtGui import QFontDatabase, QGuiApplication, QImage

    from stockloc.store import Slot
    from stockloc.ui import label as label_mod
    from stockloc.ui.printer_hprt import render_mono

    samples = Path(__file__).resolve().parents[1] / "build" / "render_compare"
    dart_path = samples / "dart.raster"
    if not dart_path.exists():
        print(f"没有 Dart 渲染样本（{dart_path}）：先跑 flutter test test/render_compare_test.dart")
        return

    label_mod.UI_FONT_FAMILIES = ["SimHei"]
    app = QGuiApplication.instance() or QGuiApplication([])  # noqa: F841
    if not QFontDatabase.families():
        print("Qt 枚举不到字体（平台插件问题），跳过同字体对比")
        return

    slot = Slot(
        box_id=1,
        box="A",
        cols=10,
        blocks=1,
        row=1,
        col=2,
        pn="10K-0603",
        qty=100,
        name="贴片电阻",
        spec="0603",
        voltage="50V",
        lcsc="C25804",
    )
    raster, width_bytes, height = render_mono(slot, 20, 15, 203, invert=True)

    dart = dart_path.read_bytes()
    if len(dart) != len(raster):
        print(f"尺寸不同：Python {len(raster)} 字节 / Dart {len(dart)} 字节")
        return

    diff_bytes = sum(1 for a, b in zip(raster, dart) if a != b)
    differing = sum(bin(a ^ b).count("1") for a, b in zip(raster, dart))
    total_bits = width_bytes * 8 * height
    same_bytes = 100.0 * (1 - diff_bytes / len(raster))
    same_pixels = 100.0 * (1 - differing / total_bits)
    print(
        f"同字体（SimHei）{width_bytes * 8}×{height} 点："
        f"相同字节 {same_bytes:.1f}%，相同像素点 {same_pixels:.2f}%"
        f"（不同 {differing}/{total_bits} 点）"
    )

    def bbox(data: bytes) -> tuple[int, int, int, int]:
        xs: list[int] = []
        ys: list[int] = []
        for y in range(height):
            for x in range(width_bytes * 8):
                if data[y * width_bytes + x // 8] & (0x80 >> (x % 8)):
                    xs.append(x)
                    ys.append(y)
        if not xs:
            return (0, 0, 0, 0)
        return (min(xs), min(ys), max(xs), max(ys))

    print(f"墨迹范围：桌面端 {bbox(raster)} / Dart {bbox(dart)}（(左, 上, 右, 下) 点）")

    def save(name: str, data: bytes) -> None:
        image = QImage(width_bytes * 8, height, QImage.Format_Grayscale8)
        image.fill(255)
        for y in range(height):
            for x in range(width_bytes * 8):
                byte = data[y * width_bytes + x // 8]
                if byte & (0x80 >> (x % 8)):
                    image.setPixel(x, y, 0)
        image.scaled(width_bytes * 8 * 4, height * 4).save(str(samples / name))

    save("compare_python.png", raster)
    save("compare_dart.png", dart)
    print(f"对照图：{samples / 'compare_python.png'} / {samples / 'compare_dart.png'}")


def main() -> int:
    if not SAMPLES.exists():
        print(f"没有样本目录：{SAMPLES}\n先跑 flutter test test/lzo_interop_test.dart")
        return 2

    rows = [check_case(path.stem) for path in sorted(SAMPLES.glob("*.payload"))]
    header = (
        f"{'样本':<10}{'点阵':>10}{'带':>4}{'印出行':>7}{'原始':>7}"
        f"{'字面量':>8}{'lzo压缩':>9}{'膨胀':>8}"
    )
    print(header)
    print("-" * len(header))
    total_raw = total_packed = total_lzo = 0
    for row in rows:
        total_raw += row["raw"]
        total_packed += row["packed"]
        total_lzo += row["py_compressed"]
        inflation = 100.0 * (row["packed"] - row["raw"]) / row["raw"] if row["raw"] else 0.0
        print(
            f"{row['name']:<10}"
            f"{row['width_bytes'] * 8:>4}×{row['height']:<5}"
            f"{row['bands']:>4}"
            f"{row['rows_printed']:>7}"
            f"{row['raw']:>7}"
            f"{row['packed']:>8}"
            f"{row['py_compressed']:>9}"
            f"{inflation:>7.2f}%"
        )
    inflation = 100.0 * (total_packed - total_raw) / total_raw
    vs_lzo = 100.0 * (total_packed - total_lzo) / total_lzo
    print("-" * len(header))
    print(
        f"合计：原始 {total_raw} B，字面量流 {total_packed} B"
        f"（比原始 +{inflation:.2f}%），lzokay.compress {total_lzo} B"
        f"（字面量比真压缩大 {vs_lzo:.1f}%）"
    )
    print(f"全部 {len(rows)} 组：解压逐字节相等、整包结构一致 (OK)")

    if "--render-compare" in sys.argv:
        render_compare()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
