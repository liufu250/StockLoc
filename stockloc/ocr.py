"""照片切格与标签识别。

识别只做建议：手写、反光和拍摄角度都会让 OCR 出错，结果必须让用户确认。
"""

from __future__ import annotations

import asyncio
import re
import shutil
import sys
import tempfile
from dataclasses import dataclass
from pathlib import Path

from PIL import Image, ImageOps

from .categories import canonical_minor, connector_minor, connector_part_name
from .geometry import crop_cells, quad_from_rect

PACKAGE_RE = re.compile(r"(?<!\d)(0201|0402|0603|0805|1206|1210|2512)(?!\d)")
TOL_RE = re.compile(r"(?<![\d.])(\d+(?:\.\d+)?)\s*%")
VOLT_RE = re.compile(r"(?<![\d.])(\d+(?:\.\d+)?)\s*V\b", re.IGNORECASE)
CAP_RE = re.compile(r"(?<![\d.])(\d+(?:\.\d+)?)\s*(pF|nF|uF|mF)\b", re.IGNORECASE)
IND_RE = re.compile(r"(?<![\d.])(\d+(?:\.\d+)?)\s*(nH|uH|mH)\b", re.IGNORECASE)
FUSE_RE = re.compile(r"(?<![\d.])(\d+(?:\.\d+)?)\s*A\b", re.IGNORECASE)
LED_RE = re.compile(r"\bLED[-\s]*([A-Za-z]+)\b", re.IGNORECASE)
RES_K_RE = re.compile(
    r"(?<![\d.])(\d+(?:\.\d+)?)\s*([KkMm])(?:\s*(?:R|OHM))?", re.IGNORECASE
)
RES_R_RE = re.compile(r"(?<![\d.])(\d+(?:\.\d+)?)\s*(?:R|OHM)\b", re.IGNORECASE)


@dataclass
class CellResult:
    row: int
    col: int
    raw: str
    crop: str
    pn: str = ""
    name: str = ""
    spec: str = ""
    voltage: str = ""
    note: str = ""
    confidence: float = 0.0
    source: str = ""


def _normalize(raw: str) -> str:
    text = raw.replace("Ω", "R").replace("Ω", "R")
    text = re.sub(r"\bOHM\b", "R", text, flags=re.IGNORECASE)
    text = text.replace("µ", "u").replace("μ", "u")
    text = text.replace("，", ",")
    text = re.sub(r"(?<=\d),(?=\d)", ".", text)
    text = re.sub(r"\s+", " ", text).strip()
    # OCR 常见混淆：数字中间的 O/I/l。
    text = re.sub(r"(?<=\d)[Oo](?=\d)", "0", text)
    text = re.sub(r"(?<=\d)[Il](?=\d)", "1", text)
    text = re.sub(r"\b[Oo](?=\.?\d)", "0", text)
    text = re.sub(r"\b[Il](?=\.?\d)", "1", text)
    return text


def _number(text: str) -> str:
    if text.endswith(".0"):
        text = text[:-2]
    return text


def parse_label(raw: str) -> dict[str, str]:
    """把一格 OCR 文本拆成料号、类型、封装、耐压/公差和备注。"""
    text = _normalize(raw)
    result = {"pn": "", "name": "", "spec": "", "voltage": "", "note": ""}

    pkg = PACKAGE_RE.search(text)
    if pkg:
        result["spec"] = pkg.group(1)
    through_hole = "直插" in text or "插件" in text
    if through_hole and not result["spec"]:
        result["spec"] = "直插"

    volt = VOLT_RE.search(text)
    tol = TOL_RE.search(text)
    annotations: list[str] = []
    if volt:
        annotations.append(f"{_number(volt.group(1))}V")
    if tol:
        annotations.append(f"{_number(tol.group(1))}%")
    result["voltage"] = " ".join(annotations)

    led = LED_RE.search(text)
    fuse = FUSE_RE.search(text)
    cap = CAP_RE.search(text)
    ind = IND_RE.search(text)
    res_k = RES_K_RE.search(text)
    res_r = RES_R_RE.search(text)
    upper = text.upper()

    if led:
        color = led.group(1).upper()
        result["pn"] = f"LED-{color}"
        result["name"] = "LED"
    elif cap:
        value = _number(cap.group(1))
        suffix = cap.group(2)[0].lower() + "F"
        if suffix == "uf":
            suffix = "uF"
        elif suffix == "nf":
            suffix = "nF"
        elif suffix == "pf":
            suffix = "pF"
        result["pn"] = f"{value}{suffix}"
        result["name"] = "MLCC"
    elif ind:
        value = _number(ind.group(1))
        suffix = ind.group(2)[0].lower() + "H"
        result["pn"] = f"{value}{suffix}"
        result["name"] = "贴片电感"
    elif res_k:
        value = _number(res_k.group(1))
        result["pn"] = f"{value}{res_k.group(2).upper()}"
        result["name"] = "贴片电阻"
    elif res_r:
        value = _number(res_r.group(1))
        result["pn"] = f"{value}R"
        result["name"] = "贴片电阻"
    elif fuse:
        value = _number(fuse.group(1))
        result["pn"] = f"FUSE-{value}A"
        result["name"] = "保险丝"
    else:
        if "电阻" in text:
            result["name"] = "贴片电阻"
        elif "电容" in text:
            result["name"] = "MLCC"
        elif "保险" in text:
            result["name"] = "保险丝"
        elif "LED" in upper:
            result["name"] = "LED"
        elif "MCU" in upper:
            result["name"] = "MCU"
        elif "IC" in upper or "芯片" in text:
            result["name"] = "芯片"

    if "自恢复" in text or "PPTC" in upper:
        result["name"] = "自恢复保险丝"
    elif "PTC" in upper and "保险" in text:
        result["name"] = "自恢复保险丝"
    elif "PTC" in upper:
        result["name"] = "PTC热敏电阻"
    elif "NTC" in upper:
        result["name"] = "NTC热敏电阻"
    elif "热敏" in text:
        result["name"] = "热敏电阻"
    elif "压敏" in text:
        result["name"] = "压敏电阻"
    elif "光敏电阻" in text:
        result["name"] = "光敏电阻"
    elif "光敏" in text and "二极管" in text:
        result["name"] = "光电二极管"
    elif "电流采样" in text or "分流器" in text:
        result["name"] = "电流采样电阻 / 分流器"
    elif "排阻" in text:
        result["name"] = "排阻"
    elif "铝壳" in text or "瓷管" in text:
        result["name"] = "铝壳 / 瓷管电阻"
    elif "插件电阻" in text or "直插电阻" in text:
        result["name"] = "插件电阻"
    elif through_hole and "独石" in text:
        result["name"] = "直插独石电容(MLCC)"
    elif through_hole and ("铝电解" in text or "电解电容" in text):
        result["name"] = "直插铝电解电容"
    elif "插件电容" in text or "直插瓷片" in text:
        result["name"] = "直插瓷片电容"
    elif "钽" in text:
        result["name"] = "钽电容"
    elif "安规" in text:
        result["name"] = "安规电容"
    elif "CBB" in upper or "聚丙烯" in text:
        result["name"] = "聚丙烯膜电容(CBB)"
    elif "薄膜" in text:
        result["name"] = "薄膜电容"
    elif "固态电容" in text:
        result["name"] = "固态电容"
    elif "超级电容" in text:
        result["name"] = "超级电容器"
    elif "可调电容" in text:
        result["name"] = "可调电容"
    elif "排容" in text:
        result["name"] = "排容"
    elif "氧化铌" in text:
        result["name"] = "氧化铌电容"
    elif "纸介质" in text:
        result["name"] = "纸介质电容"
    elif "云母" in text:
        result["name"] = "云母和PTFE电容"
    elif "硅电容" in text:
        result["name"] = "硅电容"
    elif "固液混合" in text:
        result["name"] = "固液混合铝电解电容器"
    elif "盘式" in text:
        result["name"] = "盘式电容"
    elif "贴片" in text and ("铝电解" in text or "电解电容" in text):
        result["name"] = "贴片型铝电解电容"
    elif "铝电解" in text or "电解电容" in text:
        result["name"] = "电解电容"
    elif "磁珠" in text:
        result["name"] = "磁珠"
    elif "色环" in text or "插件电感" in text or "直插电感" in text:
        result["name"] = "色环 / 插件电感"
    elif "功率电感" in text:
        result["name"] = "功率电感"
    elif "一体成型" in text:
        result["name"] = "一体成型电感"
    elif "电感" in text:
        result["name"] = "贴片电感"
    elif "电源变压器" in text:
        result["name"] = "电源变压器"
    elif "脉冲变压器" in text:
        result["name"] = "脉冲变压器"
    elif "音频变压器" in text:
        result["name"] = "音频变压器"
    elif "网口变压器" in text:
        result["name"] = "网口变压器"
    elif "变压器" in text:
        result["name"] = "变压器"
    elif "无源晶振" in text:
        result["name"] = "无源晶振"
    elif "有源晶振" in text:
        result["name"] = "有源晶振"
    elif "晶振" in text or "晶体" in text:
        result["name"] = "晶振"
    elif "滤波器" in text:
        result["name"] = "滤波器"
    elif "LDO" in upper or "线性稳压" in text:
        result["name"] = "线性稳压器(LDO)"
    elif "DCDC" in upper or "DC-DC" in upper or "降压" in text:
        result["name"] = "DC-DC电源芯片"
    elif "MOS" in upper:
        result["name"] = "场效应管(MOSFET)"
    elif "运放" in text or "运算放大" in text:
        result["name"] = "运算放大器"
    elif "比较器" in text:
        result["name"] = "比较器"

    if "可调电阻" in text or "电位器" in text:
        result["name"] = "可调电阻 / 电位器"
    elif "触摸" in text and ("芯片" in text or "IC" in upper):
        result["name"] = "触摸芯片"

    connector = connector_minor(text)
    if connector:
        result["name"] = connector
        result["pn"] = connector_part_name(text, "")
    result["name"] = canonical_minor(result["name"])
    chinese = re.findall(r"[\u4e00-\u9fff]+", raw)
    if chinese:
        result["note"] = " ".join(chinese)
    return result


async def _recognize_one(engine, path: Path) -> str:
    # 延迟导入，缺 Windows OCR 组件时只影响识图，不影响程序启动。
    from winrt.windows.graphics.imaging import BitmapDecoder
    from winrt.windows.storage import FileAccessMode, StorageFile

    file = await StorageFile.get_file_from_path_async(str(path))
    stream = await file.open_async(FileAccessMode.READ)
    try:
        decoder = await BitmapDecoder.create_async(stream)
        bitmap = await decoder.get_software_bitmap_async()
        result = await engine.recognize_async(bitmap)
        return (result.text or "").strip()
    finally:
        stream.close()


def _vision_text(path: Path) -> str:
    """macOS Vision 文字识别：VNRecognizeTextRequest，结果按行从上到下拼起来。"""
    try:
        import Quartz
        import Vision
        from Foundation import NSURL
    except ImportError as exc:  # 缺 pyobjc
        raise RuntimeError(
            "缺少 macOS 识别组件：pip install pyobjc-framework-Vision pyobjc-framework-Quartz"
        ) from exc

    url = NSURL.fileURLWithPath_(str(path))
    source = Quartz.CGImageSourceCreateWithURL(url, None)
    image = Quartz.CGImageSourceCreateImageAtIndex(source, 0, None) if source else None
    if image is None:
        raise RuntimeError(f"无法读取图片：{path}")

    request = Vision.VNRecognizeTextRequest.alloc().init()
    request.setRecognitionLevel_(Vision.VNRequestTextRecognitionLevelAccurate)
    request.setRecognitionLanguages_(["zh-Hans", "en-US"])
    request.setUsesLanguageCorrection_(True)
    handler = Vision.VNImageRequestHandler.alloc().initWithCGImage_options_(image, None)
    ok, error = handler.performRequests_error_([request], None)
    if not ok:
        raise RuntimeError(f"macOS 文字识别失败：{error}")

    lines: list[tuple[float, float, str]] = []
    for observation in request.results() or []:
        candidates = observation.topCandidates_(1)
        if not candidates:
            continue
        text = str(candidates[0].string() or "").strip()
        if not text:
            continue
        box = observation.boundingBox()
        # Vision 的 y 轴朝上：转成从上到下的行序。
        lines.append((1.0 - float(box.origin.y), float(box.origin.x), text))
    lines.sort()
    return "\n".join(text for _top, _left, text in lines)


def recognize_cells(
    image_path: str | Path,
    rect: tuple[float, float, float, float],
    rows: int,
    cols: int,
    progress=None,
    quad=None,
) -> tuple[list[CellResult], str]:
    """按网格切出每一格，调用系统 OCR（Windows OCR / macOS Vision），返回识别建议和临时目录。

    照片先复制到 ASCII 临时路径，避免 WinRT 打不开中文文件名。
    """
    workdir = Path(tempfile.mkdtemp(prefix="stockloc_ocr_"))
    suffix = Path(image_path).suffix.lower() or ".jpg"
    copied = workdir / f"photo{suffix}"
    shutil.copy2(image_path, copied)

    grid = quad if quad is not None else quad_from_rect(rect)
    crop_paths = crop_cells(copied, grid, rows, cols, workdir, size=420)
    total = rows * cols
    results: list[CellResult] = []

    async def run() -> None:
        engine = None
        if sys.platform == "win32":
            from winrt.windows.media.ocr import OcrEngine

            engine = OcrEngine.try_create_from_user_profile_languages()
            if engine is None:
                raise RuntimeError("没有可用的 Windows OCR 语言包（需要中文或英文 OCR）")
        elif sys.platform != "darwin":
            raise RuntimeError("离线识图只支持 Windows 和 macOS")
        done = 0
        for row in range(rows):
            for col in range(cols):
                color_path = crop_paths[row][col]
                crop = Image.open(color_path).convert("RGB")

                ocr_image = crop.convert("L")
                ocr_image = ImageOps.autocontrast(ocr_image)
                if ocr_image.width < 320:
                    scale = min(4.0, 320 / max(1, ocr_image.width))
                    ocr_image = ocr_image.resize(
                        (int(ocr_image.width * scale), int(ocr_image.height * scale)),
                        Image.LANCZOS,
                    )
                ocr_path = workdir / f"ocr_{row + 1}_{col + 1}.png"
                ocr_image.save(ocr_path)

                raw = (
                    await _recognize_one(engine, ocr_path)
                    if engine is not None
                    else _vision_text(ocr_path)
                )
                parsed = parse_label(raw)
                results.append(
                    CellResult(
                        row=row,
                        col=col,
                        raw=raw,
                        crop=str(color_path),
                        source="本地 OCR",
                        **parsed,
                    )
                )
                done += 1
                if progress:
                    progress(done, total)

    asyncio.run(run())
    return results, str(workdir)
