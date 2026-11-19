"""AI 配置与 OpenAI 兼容视觉接口。"""

from __future__ import annotations

import base64
import ctypes
import io
import json
import re
import secrets
import subprocess
import sys
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

from . import geometry
from .bom import PACKAGE_RE, default_part_name, package_of, split_spec
from .categories import (
    canonical_minor,
    connector_leaf_supported,
    connector_minor,
    connector_part_name,
    major_for,
)
from .ocr import parse_label

ORG = "stockloc"
APP = "ai"
CELL_PROMPT = """你在读取电子元件库位盒照片。照片里是一个规则的行列格子盒，可能旋转、斜拍或透视。
请直接看整张照片，逐格读取格子中白色标签上的文字。
只返回 JSON，不要 Markdown：
{schema}
cells 是数组的数组，不要对象、不要字段名；每格 5 个值，依次是
[row, col, raw, pn, name]。
row/col 从 0 开始。只返回读得出内容的格子；空格和完全读不清的格子直接省略，不要占位，cells 可以少于总格数。
raw 是标签原文；pn 只写值或型号（如 10K、100nF、SY8301ABC），封装、耐压、备注由程序从 raw 解析，不要输出。读不清的 pn 留空。
name 只填你能确定的实际小类；普通贴片电阻、电容、电感留空，程序会自动补。连接器要按标签系列/文字和外形判断，只能从这些实际小类里选：排针、排母、线对板针座、胶壳(线对板 / 线对线)、胶壳端子、FFC / FPC连接器、FFC连接线(柔性扁平线缆)、USB连接器、DC电源连接器、音频连接器(耳机)、以太网连接器(RJ45 RJ11)、IDC刺破式连接器(牛角 / 简牛)。FPC/FFC 填 FFC / FPC连接器；Type-C/USB 母座或公头填 USB连接器；MX1.25/XH2.54/PH2.0/SH1.0 等线对板：胶壳/母座填 胶壳(线对板 / 线对线)，针座/公座填 线对板针座，压接端子填 胶壳端子；2.54 母座/排母填 排母，排针/公座填 排针。连接器只有针数/间距、分不清结构时填「连接器」，不要编造“母座/插座/针座/端子/胶壳”这种非目录名；其他类别不要用“传感器/存储器/芯片”这种大类泛称。
{grid_note}
料号示例：0.1Ω 写 0.1R，51Ω 写 51R，1KΩ 写 1K。不要猜、不要补全。"""

_CELLS_EXAMPLE = '[[0,0,"标签原文","料号或型号","类型（可空）"]]'

# 整图识图的体积/输出预算：默认关思考，空格不占输出，只回 4 个字段。
PHOTO_MAX_SIDE_SMALL = 1280
PHOTO_MAX_SIDE_LARGE = 1440
PHOTO_TOKEN_BASE = 1200
PHOTO_TOKENS_PER_CELL = 80
PHOTO_TOKEN_CAP = 8000


PASSIVE_PN_RE = re.compile(
    r"^\d+(?:\.\d+)?(?:R|K|M|pF|nF|uF|mF|uH|nH|mH)$",
    re.IGNORECASE,
)


def _thinking_extra(level: str) -> dict | None:
    if level == "off":
        return {"thinking": {"type": "disabled"}}
    if level == "low":
        return {"reasoning_effort": "low"}
    return None


THINKING_LEVELS = ("off", "low", "high")
THINKING_LABELS = {
    "off": "关（省 token，默认）",
    "low": "低（复杂/模糊时）",
    "high": "高（最准，token 更多）",
}


def _thinking_level(value: str) -> str:
    level = str(value or "off").strip().lower()
    return level if level in THINKING_LEVELS else "off"


def _thinking_unsupported(error: Exception) -> bool:
    text = str(error).lower()
    return any(
        mark in text
        for mark in ("http 400", "thinking", "reasoning", "思考", "空内容")
    )


def _photo_budget(rows: int, cols: int, thinking: str = "off") -> tuple[int, int]:
    cells = max(1, rows * cols)
    max_side = PHOTO_MAX_SIDE_SMALL if cells <= 30 else PHOTO_MAX_SIDE_LARGE
    base = min(PHOTO_TOKEN_CAP, PHOTO_TOKEN_BASE + cells * PHOTO_TOKENS_PER_CELL)
    if thinking == "off":
        max_tokens = base
    elif thinking == "low":
        max_tokens = min(30000, max(16000, base * 2))
    else:
        max_tokens = 30000
    return max_side, max_tokens


def _cell_prompt(rows: int, cols: int, quad) -> str:
    if quad is None:
        schema = (
            '{"corners":[[x,y],[x,y],[x,y],[x,y]],"confidence":0.0,"cells":'
            + _CELLS_EXAMPLE
            + "}"
        )
        grid_note = (
            "corners 顺序是左上、右上、右下、左下，坐标用整张照片 0~1 归一化比例；"
            "不要框托盘外沿，要框最外圈格子的边界。"
        )
    else:
        schema = '{"confidence":0.0,"cells":' + _CELLS_EXAMPLE + "}"
        grid_note = "网格已经对好，不要返回 corners，也不要改网格。"
    return (
        CELL_PROMPT.replace("{schema}", schema).replace("{grid_note}", grid_note)
        + f"\n这个盒子是 {rows} 行 × {cols} 列，共 {rows * cols} 格。"
        + "\n直接给最终 JSON，不要写分析过程。"
    )


def _retry_cell_prompt(rows: int, cols: int, quad) -> str:
    """第一次输出截断/为空时的短重试提示，强制不思考，减少再次失败。"""
    if quad is None:
        schema = (
            '{"corners":[[x,y],[x,y],[x,y],[x,y]],"confidence":0.0,'
            '"cells":[[row,col,raw,pn,name],...]}'
        )
        corners = (
            "corners 顺序左上、右上、右下、左下，用整张照片 0~1 归一化比例；"
        )
    else:
        schema = '{"confidence":0.0,"cells":[[row,col,raw,pn,name],...]}'
        corners = "网格已经对好，不要返回 corners；"
    return (
        "你在读取电子元件库位盒照片。只返回 JSON 对象，不要 Markdown、不要解释："
        + schema
        + "。每格 5 个值，row/col 从 0 开始；只返回有字/有内容的格子，空格直接省略。"
        "raw 是标签原文；pn 只写料号或型号；name 只填确定的立创实际小类，不确定留空。"
        + corners
        + f"这个盒子是 {rows} 行 × {cols} 列，共 {rows * cols} 格。"
    )

CHIP_TYPE_PROMPT = """根据电子元件型号判断它是什么类型。只返回 JSON 对象：
{"型号":"类型", ...}
类型用立创商城目录的实际小类名，尽量具体，例如：触摸芯片、USB转换芯片、RS232芯片、EEPROM、线性稳压器(LDO)、DC-DC电源芯片、单片机(MCU / MPU / SOC)、场效应管(MOSFET)、运算放大器、其他接口。不要用“传感器/存储器/连接器/芯片”这种大类泛称。
不知道就留空字符串，不要编造。型号：{models}"""

BOM_PROMPT = """你在把一份杂乱的电子元件 BOM 表格整理成程序可导入的 BOM 数据。
输入是从 Excel / CSV 复制的文本，列顺序不固定，可能有表头、合并单元格、合计行、备注、位号列表和空行。
只返回 JSON，不要 Markdown：
{"rows":[{"parent":"P","child":"10K-0603","qty":6,"name":"贴片电阻","package":"0603","voltage":"","dielectric":"","tolerance":"±1%","lcsc":"C25804","link":"","note":""}],"skipped":["第 3 行：合计行"]}

规则：
1. 只保留真实物料行。表头、合计/统计（如“其他 26 项 / 43 只”）、备注、说明、空行都跳过，并在 skipped 里简短说明。
2. parent 是父件/单板料号。表里没有父件列时用下面的默认父件；默认父件为空时 parent 留空，不要编造。
3. child 是子件料号/元件值。电阻、电容必须把封装写进 child，格式“值-封装”，例如 10K-0603、100nF-0805。封装只能来自表里的封装/Footprint/规格列，不能从数值猜；没有封装就只写值（不要因此丢掉整行），并在 skipped 里说明。同一值如果出现多个封装，按封装拆成多行，不要把不同封装合并。
4. 电阻值归一化：0.1Ω→0.1R，51Ω→51R，1KΩ→1K，4K7→4.7K；纯数字的电阻值补 R（330→330R）。电容统一成数值 1~999 的 pF/nF/uF（µ/μ→u；0.1uF→100nF，1000pF→1nF，0.001uF→1nF）。不要改其他料号。
5. qty 是数量：优先取数量/用量/Qty 列；没有数量列时，位号列表（如 R8,R9,R12）按位号个数计；数字+单位（如“10 只”）取数字。无法确定数量的行不要编造，放进 skipped。
6. 同一 parent + child 的多行合并，qty 相加；名称/封装/耐压/介质/精度/立创编号/链接取第一个非空值，特殊备注合并。不要输出重复行。
7. name 是元件分类，用立创商城目录的实际小类名，能细分就选最具体的，例如：贴片电阻 / 可调电阻 / 电位器 / 贴片电容(MLCC) / 直插铝电解电容 / 贴片型铝电解电容 / 贴片电感 / 磁珠 / 无源晶振 / 有源晶振 / 通用二极管 / 肖特基二极管 / 稳压二极管 / 静电和浪涌保护(TVS / ESD) / 三极管(BJT) / 场效应管(MOSFET) / 单片机(MCU / MPU / SOC) / DC-DC电源芯片 / 线性稳压器(LDO) / 运算放大器 / 比较器 / 模数转换芯片ADC / 数模转换芯片DAC / 电压基准芯片 / EEPROM / 触摸芯片 / USB转换芯片 / 一次性保险丝 / 自恢复保险丝 / 温度传感器 / 蜂鸣器；不知道就留空，不要用“传感器/存储器/连接器/开关/芯片”这种大类泛称。注意 24MHz、32.768kHz 这类纯频率值是晶振，绝不是电阻。
8. package 是封装/Footprint，例如 0603、0805、LQFP48、USB-C；只从表里的封装/Footprint/规格列取，不要从数值猜；没有就留空。
9. voltage 是耐压/额定电压，例如 50V、16V；只从表里明确写出的值取，没有就留空；电阻通常留空。
10. dielectric 是电容的介质/温度特性：C0G、NP0、X7R、X5R、X6S、Y5V 等；只从表里明确写出的值取并统一成大写；没有就留空。BOM 里只要有，就必须保留，不能省略。
11. tolerance 是电阻/电容的精度/容差：±1%、1%、0.1%、5%、±10% 等；只从表里明确写出的值取；没有就留空。BOM 里只要有，就必须保留，不能省略。
12. lcsc 是立创商城编号（LCSC Part # / 立创编号 / JLC 编号），例如 C25804；只从表里取，保留 C 前缀；没有就留空，不要编造。
13. link 是购买链接：如果 BOM/备注里有淘宝、天猫、1688、立创等购买链接，原样保留完整 URL；淘宝买的尤其要把淘宝链接写上；没有就留空，不要编造。
14. note 只记录其他特殊备注：不贴/DNP、极性、0Ω跳线、替代型号、配对/筛选要求等；不要把名称、封装、耐压、介质、精度、立创编号、购买链接重复写进 note；没有就留空。
15. 合并单元格留下的空白：如果值/封装/父件为空，但这一行明显属于上一行的同一组物料，可以沿用上一行的值；数量只按本行的数量/位号算，不要重复累加。
16. 不要输出表头、解释或 Markdown。
默认父件：{parent}
BOM 原文：
{text}"""

BOM_MATCH_PROMPT = """你在把一份 BOM 的物料需求匹配到本地库存里已有的元件。
只返回 JSON，不要 Markdown：
{"matches":[{"child":"10K-0603","stock_pn":"10K","reason":"同值同封装"}]}

规则：
1. 只能从下面的「库存清单」里选，stock_pn 必须原样照抄清单里的料号，不能编造；没有合适就整条不要返回。
2. child 必须原样照抄「BOM 需求」里的 child，不要改写。
3. 电阻/电容：值和封装都要对得上。4K7=4.7K，100N=0.1uF=100nF；0603 和 0805 不能互相顶用。需求写了耐压/精度时，库存低于需求的不要选。
4. 芯片/连接器/其他：型号相同，或能确认只是包装/后缀差异（TR、T6、NOPB、ROHS 等）才算；只是名字像、类别像都不算，不确定就留空。
5. 优先选有库存、参数完全一致的；库存数量为 0 的也可以选，但 reason 要写明「无库存」。
6. reason 用一句短话说明依据，例如：同值同封装、型号主体一致、耐压满足。
7. 不要输出解释、Markdown 或清单以外的内容。

BOM 需求：
{needs}
库存清单：
{inventory}"""

ORDER_PROMPT = """你在把立创商城 / 淘宝的购买订单整理成元件入库清单。
输入可能是订单详情、CSV、Excel 复制文本或商品标题，列顺序不固定，可能有表头、订单号、价格、运费、优惠、收货地址和空行。
只返回 JSON，不要 Markdown：
{"rows":[{"pn":"10K-0603","name":"贴片电阻","package":"0603","qty":10,"voltage":"","dielectric":"","tolerance":"±1%","lcsc":"C25804","link":"https://item.taobao.com/item.htm?id=1","note":""}],"skipped":["运费行"]}

规则：
1. 只保留真实购买的元件行。表头、订单号、合计、运费、优惠、发票、收货地址、空行都跳过，并在 skipped 里简短说明。
2. pn 是元件料号/型号/值。电阻、电容用「值-封装」，例如 10K-0603、100nF-0805；从商品标题/描述提取值和封装并归一化（0.1Ω→0.1R，51Ω→51R，1KΩ→1K，4K7→4.7K；0.1uF→100nF）。如果只有型号/立创编号，就写型号/编号，不要编造不存在的值。
3. name 是元件分类，用立创商城目录的实际小类名，能细分就选最具体的，例如：贴片电阻 / 可调电阻 / 电位器 / 贴片电容(MLCC) / 直插铝电解电容 / 贴片型铝电解电容 / 贴片电感 / 磁珠 / 通用二极管 / 肖特基二极管 / 稳压二极管 / 静电和浪涌保护(TVS / ESD) / 三极管(BJT) / 场效应管(MOSFET) / 单片机(MCU / MPU / SOC) / DC-DC电源芯片 / 线性稳压器(LDO) / 运算放大器 / 比较器 / 模数转换芯片ADC / 数模转换芯片DAC / 电压基准芯片 / EEPROM / 触摸芯片 / USB转换芯片 / 一次性保险丝 / 自恢复保险丝 / 温度传感器 / 蜂鸣器；不知道就留空，不要用“传感器/存储器/连接器/开关/芯片”这种大类泛称。
4. package 是封装/Footprint，例如 0603、0805、LQFP48、USB-C；只从标题/规格里取，不要猜；没有就留空。
5. voltage 是耐压/额定电压，例如 50V、16V；只从标题/规格里取；没有就留空。
6. dielectric 是电容介质/温度特性（C0G、NP0、X7R、X5R、X6S、Y5V 等），tolerance 是电阻/电容精度（±1%、1%、0.1%、5%、±10% 等）。订单/标题里只要有，就必须保留，不能省略；没有就留空。
7. lcsc 是立创商城编号（C25804 等）；订单里有就保留，没有留空，不要编造。
8. link 是购买链接；淘宝/天猫订单的淘宝链接必须原样保留完整 URL，立创链接有也保留；没有留空。
9. qty 是实际购买数量，优先取数量列；标题里的「100只/10个」取数字；不要用价格或订单号当数量。
10. note 只记录其他特殊备注（极性、替代、包装等）；不要重复名称/封装/耐压/介质/精度/立创编号/链接；没有就留空。
11. 只有 pn、封装、耐压、介质、精度、立创编号、链接都相同的多行才合并，qty 相加；不同介质/精度的电容或不同精度的电阻要保留为不同行，不要合并。
12. 不要输出价格、订单号、表头、解释或 Markdown。
订单原文：
{text}"""

RES_VALUE_RE = re.compile(r"^\d+(?:\.\d+)?[RKM]$", re.IGNORECASE)
CAP_VALUE_RE = re.compile(r"^\d+(?:\.\d+)?(?:pF|nF|uF|mF)$", re.IGNORECASE)
QTY_RE = re.compile(r"^(\d+(?:\.\d+)?)\s*(?:只|个|pcs)?$", re.IGNORECASE)


@dataclass(frozen=True)
class AISettings:
    enabled: bool = False
    base_url: str = ""
    model: str = ""
    api_key: str = field(default="", repr=False)
    thinking: str = "off"

    @property
    def configured(self) -> bool:
        return bool(self.enabled and self.base_url.strip() and self.model.strip())


class DATA_BLOB(ctypes.Structure):
    _fields_ = [("cbData", ctypes.c_uint32), ("pbData", ctypes.POINTER(ctypes.c_char))]


def _dpapi(data: bytes, protect: bool) -> bytes:
    if not data:
        return b""
    buf = ctypes.create_string_buffer(data)
    in_blob = DATA_BLOB(len(data), ctypes.cast(buf, ctypes.POINTER(ctypes.c_char)))
    out_blob = DATA_BLOB()
    crypt = ctypes.windll.crypt32.CryptProtectData if protect else ctypes.windll.crypt32.CryptUnprotectData
    args = (ctypes.byref(in_blob), None, None, None, None, 1, ctypes.byref(out_blob))
    if not crypt(*args):
        raise OSError("Windows 凭据加密失败")
    try:
        return ctypes.string_at(out_blob.pbData, out_blob.cbData)
    finally:
        ctypes.windll.kernel32.LocalFree(out_blob.pbData)


KEYCHAIN_SERVICE = "stockloc.ai"
KEYCHAIN_ACCOUNT = "api_key"


def _keychain_store(secret: str) -> None:
    """macOS：API Key 存钥匙串（用系统自带的 security 命令，免装依赖）。"""
    subprocess.run(
        [
            "security",
            "add-generic-password",
            "-U",
            "-a",
            KEYCHAIN_ACCOUNT,
            "-s",
            KEYCHAIN_SERVICE,
            "-w",
            secret,
        ],
        check=True,
        capture_output=True,
    )


def _keychain_load() -> str:
    try:
        proc = subprocess.run(
            [
                "security",
                "find-generic-password",
                "-a",
                KEYCHAIN_ACCOUNT,
                "-s",
                KEYCHAIN_SERVICE,
                "-w",
            ],
            check=True,
            capture_output=True,
            text=True,
        )
    except (OSError, subprocess.CalledProcessError):
        return ""
    return proc.stdout.strip()


def _protect_key(secret: str) -> str:
    """把 API Key 加密后存进 QSettings 的值；macOS 只存钥匙串里的名字。"""
    if sys.platform == "darwin":
        _keychain_store(secret)
        return "keychain"
    return base64.b64encode(_dpapi(secret.encode("utf-8"), True)).decode("ascii")


def _unprotect_key(stored: str) -> str:
    if not stored:
        return ""
    if sys.platform == "darwin":
        return _keychain_load()
    return _dpapi(base64.b64decode(stored), False).decode("utf-8")


def load_ai_settings() -> AISettings:
    from PySide6.QtCore import QSettings

    s = QSettings(ORG, APP)
    key = ""
    enc = str(s.value("api_key_enc", "") or "")
    if enc:
        try:
            key = _unprotect_key(enc)
        except Exception:
            key = ""
    return AISettings(
        enabled=str(s.value("enabled", "false")).lower() in ("1", "true", "yes"),
        base_url=str(s.value("base_url", "") or ""),
        model=str(s.value("model", "") or ""),
        api_key=key,
        thinking=_thinking_level(str(s.value("thinking", "off") or "off")),
    )


def save_ai_settings(settings: AISettings) -> None:
    from PySide6.QtCore import QSettings

    s = QSettings(ORG, APP)
    s.setValue("enabled", "true" if settings.enabled else "false")
    s.setValue("base_url", settings.base_url.strip().rstrip("/"))
    s.setValue("model", settings.model.strip())
    s.setValue("thinking", _thinking_level(settings.thinking))
    if settings.api_key:
        s.setValue("api_key_enc", _protect_key(settings.api_key))
    else:
        s.remove("api_key_enc")
    s.sync()


def _endpoint(base_url: str, path: str) -> str:
    return base_url.strip().rstrip("/") + "/" + path.lstrip("/")


class AIError(RuntimeError):
    def __init__(self, message: str, raw: str = ""):
        super().__init__(message)
        self.raw = raw


class AIClient:
    def __init__(self, settings: AISettings):
        if not settings.base_url.strip():
            raise AIError("AI 未配置：先在「设置」页的 AI 识图卡片填接口地址")
        self.settings = settings
        self.thinking = _thinking_level(settings.thinking)

    # ---------------- HTTP ----------------
    def _request(self, method: str, path: str, payload: dict | None = None, timeout: int = 120):
        url = _endpoint(self.settings.base_url, path)
        data = None
        headers = {"Accept": "application/json"}
        if payload is not None:
            data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
            headers["Content-Type"] = "application/json"
        if self.settings.api_key:
            headers["Authorization"] = f"Bearer {self.settings.api_key}"
        req = urllib.request.Request(url, data=data, headers=headers, method=method)
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                return json.loads(resp.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:
            detail = exc.read().decode("utf-8", "replace")[:500]
            detail = detail.replace(self.settings.api_key, "***") if self.settings.api_key else detail
            raise AIError(f"HTTP {exc.code}: {detail}") from exc
        except urllib.error.URLError as exc:
            raise AIError(f"连不上接口：{exc.reason}") from exc
        except (TimeoutError, OSError) as exc:
            raise AIError(f"请求失败：{exc}") from exc
        except json.JSONDecodeError as exc:
            raise AIError("接口返回的不是 JSON") from exc

    @staticmethod
    def _data_url(image: Image.Image, max_side: int = 2048, quality: int = 88) -> str:
        image = image.convert("RGB")
        if max(image.size) > max_side:
            scale = max_side / max(image.size)
            image = image.resize(
                (max(1, int(image.width * scale)), max(1, int(image.height * scale))),
                Image.Resampling.LANCZOS,
            )
        buf = io.BytesIO()
        image.save(buf, format="JPEG", quality=quality)
        return "data:image/jpeg;base64," + base64.b64encode(buf.getvalue()).decode("ascii")

    def _chat(
        self,
        text: str,
        image: Image.Image | None = None,
        max_tokens: int = 1200,
        max_side: int = 2048,
        on_chunk=None,
        on_reason=None,
        extra: dict | None = None,
    ) -> str:
        if not self.settings.model.strip():
            raise AIError("没有填模型")
        self._last_reasoning = ""
        content: list[dict] | str
        if image is None:
            content = text
        else:
            content = [
                {"type": "text", "text": text},
                {"type": "image_url", "image_url": {"url": self._data_url(image, max_side)}},
            ]
        payload = {
            "model": self.settings.model,
            "temperature": 0,
            "max_tokens": max_tokens,
            "messages": [
                {"role": "system", "content": "只输出要求的 JSON，不要 Markdown 代码块，不要输出分析、思考或解释过程。"},
                {"role": "user", "content": content},
            ],
        }
        if extra:
            payload.update(extra)
        if on_chunk is not None:
            try:
                return self._stream_chat(payload, on_chunk, on_reason)
            except AIError:
                # 有些兼容接口不支持 stream；没拿到内容时退回普通请求。
                if getattr(self, "_stream_chunks", 0) or getattr(self, "_stream_reasoning", ""):
                    raise
        data = self._request("POST", "chat/completions", payload)
        result = _message_content(data)
        try:
            message = data["choices"][0]["message"]
            self._last_reasoning = str(
                message.get("reasoning_content") or message.get("reasoning") or ""
            )
        except (KeyError, IndexError, TypeError):
            self._last_reasoning = ""
        if on_reason is not None and self._last_reasoning:
            on_reason(self._last_reasoning)
        if on_chunk is not None and result:
            on_chunk(result)
        return result

    def _text_chat(
        self,
        text: str,
        *,
        max_tokens: int = 1200,
        on_chunk=None,
        on_reason=None,
        thinking: str | None = None,
    ) -> str:
        """纯文本请求按「AI 设置」里的思考等级走；接口不认参数时自动退回普通请求。"""
        level = _thinking_level(self.thinking if thinking is None else thinking)
        extra = _thinking_extra(level)
        try:
            return self._chat(
                text,
                max_tokens=max_tokens,
                on_chunk=on_chunk,
                on_reason=on_reason,
                extra=extra,
            )
        except AIError as exc:
            if extra is None or not _thinking_unsupported(exc):
                raise
            if on_chunk is not None:
                on_chunk("\n\n--- 思考等级不支持，改为普通请求 ---\n\n")
            return self._chat(
                text,
                max_tokens=max_tokens,
                on_chunk=on_chunk,
                on_reason=on_reason,
            )

    def _stream_chat(self, payload: dict, on_chunk, on_reason=None) -> str:
        payload = dict(payload, stream=True)
        url = _endpoint(self.settings.base_url, "chat/completions")
        headers = {
            "Accept": "text/event-stream",
            "Content-Type": "application/json",
        }
        if self.settings.api_key:
            headers["Authorization"] = f"Bearer {self.settings.api_key}"
        req = urllib.request.Request(
            url,
            data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
            headers=headers,
            method="POST",
        )
        self._stream_chunks = 0
        self._stream_reasoning = ""
        try:
            resp = urllib.request.urlopen(req, timeout=120)
        except urllib.error.HTTPError as exc:
            detail = exc.read().decode("utf-8", "replace")[:500]
            detail = detail.replace(self.settings.api_key, "***") if self.settings.api_key else detail
            raise AIError(f"HTTP {exc.code}: {detail}") from exc
        except urllib.error.URLError as exc:
            raise AIError(f"连不上接口：{exc.reason}") from exc
        except (TimeoutError, OSError) as exc:
            raise AIError(f"请求失败：{exc}") from exc
        with resp:
            ctype = str(resp.headers.get("Content-Type", ""))
            if "text/event-stream" not in ctype:
                try:
                    data = json.loads(resp.read().decode("utf-8"))
                except json.JSONDecodeError as exc:
                    raise AIError("接口返回的不是 JSON") from exc
                text = _message_content(data)
                if text:
                    on_chunk(text)
                return text
            chunks: list[str] = []
            reasoning: list[str] = []
            for raw in resp:
                line = raw.decode("utf-8", "replace").strip()
                if not line.startswith("data:"):
                    continue
                data = line[5:].strip()
                if data == "[DONE]":
                    break
                try:
                    item = json.loads(data)
                except json.JSONDecodeError:
                    continue
                try:
                    delta = item["choices"][0].get("delta") or item["choices"][0].get("message") or {}
                except (KeyError, IndexError, TypeError):
                    continue
                if not isinstance(delta, dict):
                    continue
                reason_piece = delta.get("reasoning_content") or delta.get("reasoning")
                if isinstance(reason_piece, list):
                    reason_piece = "".join(
                        str(p.get("text") or "") if isinstance(p, dict) else str(p)
                        for p in reason_piece
                    )
                if reason_piece:
                    reasoning.append(str(reason_piece))
                    if on_reason is not None:
                        on_reason(str(reason_piece))
                piece = delta.get("content")
                if isinstance(piece, list):
                    piece = "".join(
                        str(p.get("text") or "") if isinstance(p, dict) else str(p)
                        for p in piece
                    )
                if piece:
                    chunks.append(str(piece))
                    self._stream_chunks += 1
                    if on_chunk is not None:
                        on_chunk(str(piece))
            if not chunks:
                reason_text = "".join(reasoning)
                self._stream_reasoning = reason_text
                raise AIError(
                    "AI 只返回了思考内容，没有正式输出；可能输出被 max_tokens 截断。",
                    reason_text,
                )
            self._last_reasoning = "".join(reasoning)
            return "".join(chunks)

    # ---------------- 设置里用 ----------------
    def list_models(self) -> list[str]:
        data = self._request("GET", "models", timeout=30)
        rows = data.get("data") if isinstance(data, dict) else None
        if not isinstance(rows, list):
            raise AIError("接口没有返回 data[] 模型列表")
        return sorted({str(r.get("id")) for r in rows if isinstance(r, dict) and r.get("id")})

    def test_connection(self) -> str:
        code = "".join(secrets.choice("ABCDEFGHJKLMNPQRSTUVWXYZ23456789") for _ in range(4))
        image = Image.new("RGB", (400, 160), "white")
        try:
            font = ImageFont.truetype("arial.ttf", 70)
        except OSError:
            font = ImageFont.load_default()
        ImageDraw.Draw(image).text((70, 35), code, fill="black", font=font)
        text = self._chat(
            f"读出图中4个字符，只输出字符，不要解释。",
            image,
            max_tokens=2048,
        )
        cleaned = re.sub(r"[^A-Z0-9]", "", text.upper())
        if code not in cleaned:
            raise AIError(
                f"模型没有正确读出测试图（应为 {code}，实际返回：{text[:300] or '空'}）。"
                "这个模型可能不支持图片，或接口没有把图片传给模型。",
                text,
            )
        return f"视觉识别正常（读到 {code}）"

    # ---------------- 整图读数 ----------------
    def analyze_photo(
        self,
        image_path: str | Path,
        rows: int,
        cols: int,
        quad=None,
        on_chunk=None,
        on_reason=None,
        thinking: str = "off",
    ) -> tuple[geometry.Quad, float, dict[tuple[int, int], dict], str]:
        """整张照片一次发给模型：返回四角（已给 quad 时跳过）+ 每格读数 + 原始回复。"""
        image = Image.open(image_path).convert("RGB")
        prompt = _cell_prompt(rows, cols, quad)
        max_side, max_tokens = _photo_budget(rows, cols, thinking)
        extra = _thinking_extra(thinking)
        try:
            raw = self._chat(
                prompt,
                image,
                max_tokens=max_tokens,
                max_side=max_side,
                on_chunk=on_chunk,
                on_reason=on_reason,
                extra=extra,
            )
        except AIError as exc:
            text = str(exc)
            if extra is None or (
                "HTTP 400" not in text
                and "思考" not in text
                and "空内容" not in text
            ):
                raise
            # 接口不认思考参数，或模型仍只思考：退回普通请求。
            if on_chunk is not None:
                on_chunk("\n\n--- 思考等级不支持，改为普通请求（输出会变多）---\n\n")
            raw = self._chat(
                prompt,
                image,
                max_tokens=30000,
                max_side=max_side,
                on_chunk=on_chunk,
                on_reason=on_reason,
            )
        first_raw = raw
        try:
            data = _extract_json(raw)
        except AIError:
            data = None
        raw_cells = data.get("cells") if isinstance(data, dict) else None
        retry_needed = not isinstance(data, dict) or not raw_cells
        if retry_needed:
            # 有些模型会先解释再给 JSON、输出被截断，或被“思考”占满预算后
            # 返回空 cells。换一个短提示并强制关思考重试一次；不再原样重发。
            if on_chunk is not None:
                on_chunk("\n\n--- 第二次 AI 返回 ---\n\n")
            try:
                second_raw = self._chat(
                    _retry_cell_prompt(rows, cols, quad),
                    image,
                    max_tokens=30000,
                    max_side=max_side,
                    on_chunk=on_chunk,
                    on_reason=on_reason,
                    extra={"thinking": {"type": "disabled"}},
                )
            except AIError as exc:
                raise AIError(
                    str(exc),
                    first_raw + "\n\n--- 第二次 AI 返回 ---\n\n" + getattr(exc, "raw", ""),
                ) from exc
            raw = first_raw + "\n\n--- 第二次 AI 返回 ---\n\n" + second_raw
            try:
                data = _extract_json(second_raw)
            except AIError as exc:
                raise AIError(str(exc), raw) from exc
        if not isinstance(data, dict):
            raise AIError("整图识图结果不是 JSON 对象", raw)
        reasoning = getattr(self, "_last_reasoning", "")
        display_raw = (
            f"【AI 思考】\n{reasoning}\n\n【AI 正式输出】\n{raw}"
            if reasoning
            else raw
        )

        corners = data.get("corners") or data.get("quad")
        points = []
        if corners:
            try:
                points = [(float(p[0]), float(p[1])) for p in corners]
            except (TypeError, ValueError, IndexError):
                points = []
        if len(points) == 4 and any(abs(x) > 1.2 or abs(y) > 1.2 for x, y in points):
            w, h = image.size
            points = [(x / w, y / h) for x, y in points]
        found_quad = geometry.normalize_quad(points) if len(points) == 4 else None
        if found_quad is None:
            found_quad = quad
        if found_quad is None:
            raise AIError("AI 没有返回有效的格子四角", display_raw)
        if quad is not None:
            # 用户已经四角对过格，就尊重手动网格，不再让模型改。
            found_quad = quad

        try:
            confidence = float(data.get("confidence", 0.7))
        except (TypeError, ValueError):
            confidence = 0.7
        confidence = max(0.0, min(1.0, confidence))

        cells: dict[tuple[int, int], dict] = {}
        raw_cells = data.get("cells") or []
        if isinstance(raw_cells, dict):
            raw_cells = list(raw_cells.values())
        for item in raw_cells:
            cell = item if isinstance(item, dict) else _compact_cell(item)
            if cell is None:
                continue
            row = _int_or_none(cell.get("row"))
            col = _int_or_none(cell.get("col"))
            if row is None or col is None:
                pos = _cell_pos(str(cell.get("id") or ""), rows, cols)
                if pos:
                    row, col = pos
            if row is None or col is None or not (0 <= row < rows and 0 <= col < cols):
                continue
            cells[(row, col)] = _clean_cell(cell)
        if not cells:
            raise AIError(
                "AI 没有读到任何格子的元件值（第一次输出无效/为空，已自动重试一次仍失败）。"
                "请确认照片还在、网格已框住整个盒子；也可以把思考等级切到低/高后重试。",
                display_raw,
            )
        types = self._fill_chip_types(cells, on_chunk)
        if types:
            display_raw += "\n\n【查型号类型】\n" + json.dumps(
                types, ensure_ascii=False
            )
        return found_quad, confidence, cells, display_raw

    def _fill_chip_types(self, cells, on_chunk=None) -> dict[str, str]:
        """只有型号、没有类型时，批量查一次型号类型。"""
        wanted: list[str] = []
        for item in cells.values():
            pn = str(item.get("pn") or "").strip()
            name = str(item.get("name") or "").strip()
            if not pn or name not in (
                "", "芯片", "集成电路", "传感器", "驱动芯片", "存储芯片", "其他"
            ):
                continue
            if PASSIVE_PN_RE.match(pn):
                continue
            wanted.append(pn)
        models = list(dict.fromkeys(wanted))[:20]
        if not models:
            return {}
        if on_chunk is not None:
            on_chunk("\n\n--- 查芯片型号类型 ---\n\n")
        found = self.lookup_chip_types(models)
        for item in cells.values():
            pn = str(item.get("pn") or "").strip()
            name = str(item.get("name") or "").strip()
            if pn in found and name in (
                "", "芯片", "集成电路", "传感器", "驱动芯片", "存储芯片", "其他"
            ):
                item["name"] = found[pn]
        return found

    def reorder_photo(
        self,
        image_path: str | Path,
        rows: int,
        cols: int,
        entries: list[dict],
        on_chunk=None,
        on_reason=None,
        thinking: str = "off",
    ) -> tuple[list[dict], str]:
        """按照片给被打乱的格位数据对位，返回 moves + 原始回复。

        推理模型会把输出预算花在思考上，正式输出被 max_tokens 截断只剩思考；
        所以第一次失败/没对上时，用短提示 + 关思考 + 大预算再试一次。
        """
        image = Image.open(image_path).convert("RGB")
        max_side, _ = _photo_budget(rows, cols, thinking)
        base_tokens = max(6000, 300 + 80 * len(entries))
        if thinking == "low":
            max_tokens = min(30000, base_tokens * 2)
        elif thinking == "high":
            max_tokens = 30000
        else:
            max_tokens = base_tokens
        known = {str(item["id"]) for item in entries}
        fatal = ("未配置", "没有填模型", "连不上接口", "HTTP 401", "HTTP 403")

        def ask(prompt: str, tokens: int, extra: dict | None) -> str:
            """带思考参数请求；接口不认参数或思考吃满输出时退回大预算普通请求。"""
            try:
                return self._chat(
                    prompt,
                    image,
                    max_tokens=tokens,
                    max_side=max_side,
                    on_chunk=on_chunk,
                    on_reason=on_reason,
                    extra=extra,
                )
            except AIError as exc:
                text = str(exc)
                if extra is None or (
                    "HTTP 400" not in text
                    and "思考" not in text
                    and "空内容" not in text
                ):
                    raise
                if on_chunk is not None:
                    on_chunk(
                        "\n\n--- 思考等级不支持或输出被截断，改为大预算普通请求 ---\n\n"
                    )
                return self._chat(
                    prompt,
                    image,
                    max_tokens=max(tokens, 30000),
                    max_side=max_side,
                    on_chunk=on_chunk,
                    on_reason=on_reason,
                )

        raw = ""
        moves: list[dict] = []
        try:
            raw = ask(_reorder_prompt(rows, cols, entries), max_tokens, _thinking_extra(thinking))
            moves = _clean_reorder_moves(_extract_json(raw), known, rows, cols)
        except AIError as exc:
            if any(word in str(exc) for word in fatal):
                raise
            raw = (raw or "") + (getattr(exc, "raw", "") or "")
        if not moves:
            # 第一次无效/没对上的格子：换短提示、关思考重试一次。
            if on_chunk is not None:
                on_chunk("\n\n--- 第二次 AI 返回（短提示、关思考）---\n\n")
            try:
                second = ask(
                    _reorder_retry_prompt(rows, cols, entries),
                    30000,
                    {"thinking": {"type": "disabled"}},
                )
            except AIError as exc:
                raise AIError(
                    str(exc),
                    f"{raw}\n\n--- 第二次 AI 返回 ---\n\n{getattr(exc, 'raw', '') or ''}".strip(),
                ) from exc
            raw = f"{raw}\n\n--- 第二次 AI 返回 ---\n\n{second}".strip()
            try:
                moves = _clean_reorder_moves(_extract_json(second), known, rows, cols)
            except AIError as exc:
                raise AIError(str(exc), raw) from exc
        if not moves:
            raise AIError(
                "AI 没有对上任何格位；确认照片里能看到标签，或把思考等级切到低/高再试。", raw
            )
        return moves, raw

    def lookup_chip_types(self, models: list[str]) -> dict[str, str]:
        """用一次文本请求查型号类型；查不到就返回空，不影响识图。"""
        models = [model.strip() for model in models if model.strip()]
        if not models:
            return {}
        prompt = CHIP_TYPE_PROMPT.replace("{models}", ", ".join(models))
        max_tokens = min(2000, 200 + 60 * len(models))
        try:
            raw = self._chat(
                prompt,
                max_tokens=max_tokens,
                extra={"thinking": {"type": "disabled"}},
            )
        except AIError:
            try:
                raw = self._chat(prompt, max_tokens=max_tokens)
            except AIError:
                return {}
        try:
            data = _extract_json(raw)
        except AIError:
            return {}
        if not isinstance(data, dict):
            return {}
        result: dict[str, str] = {}
        for model in models:
            value = data.get(model)
            if value is None:
                for key, val in data.items():
                    if str(key).upper() == model.upper():
                        value = val
                        break
            text = canonical_minor(str(value or "").strip())
            if text and text not in ("其他", "芯片", "集成电路"):
                result[model] = text
        return result

    # ---------------- BOM 整理 ----------------
    def parse_bom(
        self,
        text: str,
        default_parent: str = "",
        on_chunk=None,
        on_reason=None,
    ) -> tuple[
        list[tuple[str, str, float, str, str, str, str, str, str, str, str]],
        str,
        list[str],
    ]:
        """把杂乱的 BOM 文本交给 AI，返回带完整元件属性的 BOM 行。"""
        text = (text or "").strip()
        if not text:
            raise AIError("BOM 文本为空")
        parent = default_parent.strip()
        prompt = BOM_PROMPT.replace("{parent}", parent or "（空）").replace(
            "{text}",
            text[:30000] + ("\n…（文本过长，已截断）" if len(text) > 30000 else ""),
        )
        raw = self._text_chat(
            prompt, max_tokens=30000, on_chunk=on_chunk, on_reason=on_reason
        )
        try:
            data = _extract_json(raw)
        except AIError:
            first_raw = raw
            if on_chunk is not None:
                on_chunk("\n\n--- 第二次 AI 返回 ---\n\n")
            try:
                second_raw = self._text_chat(
                    prompt
                    + "\n上次输出无法解析。只输出一个 JSON 对象，rows 数组要完整闭合。",
                    max_tokens=30000,
                    on_chunk=on_chunk,
                    on_reason=on_reason,
                    thinking="off",
                )
            except AIError as exc:
                raise AIError(
                    str(exc),
                    first_raw + "\n\n--- 第二次 AI 返回 ---\n\n" + getattr(exc, "raw", ""),
                ) from exc
            raw = first_raw + "\n\n--- 第二次 AI 返回 ---\n\n" + second_raw
            try:
                data = _extract_json(second_raw)
            except AIError as exc:
                raise AIError(str(exc), raw) from exc
        rows, skipped = _clean_bom_rows(data, parent)
        reasoning = getattr(self, "_last_reasoning", "")
        display_raw = (
            f"【AI 思考】\n{reasoning}\n\n【AI 正式输出】\n{raw}"
            if reasoning
            else raw
        )
        if not rows:
            detail = "；".join(skipped[:3])
            raise AIError(
                "AI 没有解析出有效的 BOM 行"
                + (f"（{detail}）" if detail else "")
                + "。请检查父件是否已填、原文是否为空。",
                display_raw,
            )
        return rows, display_raw, skipped

    def match_bom(
        self,
        needs: list[dict],
        inventory: str,
        on_chunk=None,
        on_reason=None,
    ) -> tuple[list[dict], str]:
        """让 AI 从库存清单里给 BOM 需求挑料；只返回建议，落库前还要本地复核。"""
        needs = [item for item in (needs or []) if isinstance(item, dict)]
        inventory = (inventory or "").strip()
        if not needs or not inventory:
            return [], ""

        def line(item: dict) -> str:
            values = (
                str(item.get("child") or "").strip(),
                str(item.get("name") or "").strip() or "-",
                str(item.get("package") or "").strip() or "-",
                str(item.get("voltage") or "").strip() or "-",
                str(item.get("dielectric") or "").strip() or "-",
                str(item.get("tolerance") or "").strip() or "-",
                str(item.get("qty") or "").strip() or "-",
            )
            return "- " + " | ".join(values)

        prompt = BOM_MATCH_PROMPT.replace(
            "{needs}", "\n".join(line(item) for item in needs[:200])
        ).replace("{inventory}", inventory)
        max_tokens = min(12000, max(4000, 400 + 150 * len(needs)))
        if _thinking_level(self.thinking) != "off":
            # 思考内容也占输出预算；留给正式 JSON 足够空间。
            max_tokens = 30000
        raw = self._text_chat(
            prompt,
            max_tokens=max_tokens,
            on_chunk=on_chunk,
            on_reason=on_reason,
        )
        try:
            data = _extract_json(raw)
        except AIError as exc:
            raise AIError(str(exc), raw) from exc
        matches = _clean_bom_matches(data)
        reasoning = getattr(self, "_last_reasoning", "")
        display_raw = (
            f"【AI 思考】\n{reasoning}\n\n【AI 正式输出】\n{raw}"
            if reasoning
            else raw
        )
        return matches, display_raw

    def parse_order(
        self,
        text: str,
        on_chunk=None,
        on_reason=None,
    ) -> tuple[
        list[tuple[str, str, str, float, str, str, str, str, str, str]],
        str,
        list[str],
    ]:
        """把立创/淘宝订单文本交给 AI，返回入库清单行。"""
        text = (text or "").strip()
        if not text:
            raise AIError("订单文本为空")
        prompt = ORDER_PROMPT.replace(
            "{text}",
            text[:30000] + ("\n（订单文本过长，已截断）" if len(text) > 30000 else ""),
        )
        raw = self._text_chat(
            prompt, max_tokens=30000, on_chunk=on_chunk, on_reason=on_reason
        )
        try:
            data = _extract_json(raw)
        except AIError as exc:
            raise AIError(str(exc), raw) from exc
        rows, skipped = _clean_order_rows(data)
        reasoning = getattr(self, "_last_reasoning", "")
        display_raw = (
            f"【AI 思考】\n{reasoning}\n\n【AI 正式输出】\n{raw}"
            if reasoning
            else raw
        )
        if not rows:
            detail = "；".join(skipped[:3])
            raise AIError(
                "AI 没有解析出有效的订单行"
                + (f"（{detail}）" if detail else "")
                + "。请检查订单文本是否完整。",
                display_raw,
            )
        return rows, display_raw, skipped


def _int_or_none(value) -> int | None:
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def _compact_cell(item) -> dict | None:
    """把 [row,col,raw,pn]（新）或旧的 7 字段数组还原成字段字典。"""
    if not isinstance(item, (list, tuple)) or len(item) < 3:
        return None
    cell = {
        "row": item[0],
        "col": item[1],
        "raw": item[2],
        "pn": item[3] if len(item) > 3 else "",
    }
    if len(item) >= 5:
        cell["name"] = item[4]
    if len(item) >= 7:
        cell["note"] = item[5]
        cell["confidence"] = item[6]
    return cell


def _cell_pos(cell_id: str, rows: int, cols: int) -> tuple[int, int] | None:
    parts = [p for p in re.split(r"[^0-9]+", cell_id) if p]
    if not parts:
        return None
    try:
        numbers = [int(p) for p in parts]
    except ValueError:
        return None
    if len(numbers) == 2:
        row, col = numbers[0] - 1, numbers[1] - 1
        if 0 <= row < rows and 0 <= col < cols:
            return row, col
    return None



REORDER_PROMPT = """你在核对电子元件库位盒：照片是这个盒子的实际摆放，数据库里的格位数据顺序被打乱了。
这个盒子是 {rows} 行 × {cols} 列，共 {cells} 格；row/col 从 0 开始，从左上角数起。照片按这个行列对好了。
下面是数据库里的现有格位（id 就是 row,col；label 是盒子印刷的格位编号）：
{entries}
请逐条对照照片：每条格位数据应该属于照片里标签内容与它相同的那一格，把那个位置记下来。
只返回 JSON 对象，不要 Markdown：
{schema}
规则：
1. 只返回能明确对上的格位；照片里看不清、或没有对应标签的，直接省略，不要猜。
2. row/col 必须在 0<=row<{rows}、0<=col<{cols} 内，两条记录不能指向同一格；id 原样带回，不要改。
3. photo 写照片上那一格的标签原文（便于人工核对），读不清就留空。
4. 格位本来就在正确位置时也照样返回。
"""

_REORDER_EXAMPLE = '{"moves":[{"id":"0,0","row":1,"col":2,"photo":"10K 0805"},...]}'


def _reorder_prompt(rows: int, cols: int, entries: list[dict]) -> str:
    return (
        REORDER_PROMPT.replace("{schema}", _REORDER_EXAMPLE)
        .replace("{entries}", json.dumps(entries, ensure_ascii=False))
        + "\n直接给最终 JSON，不要写分析过程。"
    )


def _reorder_retry_prompt(rows: int, cols: int, entries: list[dict]) -> str:
    """第一次结果无效时的短重试提示，强制不思考。"""
    return (
        "照片是电子元件库位盒，数据库里的格位数据顺序乱了。"
        f"盒子 {rows} 行 × {cols} 列，row/col 从 0 开始。"
        "下面是现有格位（id=row,col，label=盒子印刷编号）："
        + json.dumps(entries, ensure_ascii=False)
        + "\n只返回 JSON 对象，不要 Markdown："
        '{"moves":[{"id":"0,0","row":1,"col":2,"photo":"标签原文"},...]}'
        "。只返回照片里能明确对上的；对不上就省略；两条不能指向同一格。"
    )


def _clean_reorder_moves(
    data, known_ids: set[str], rows: int, cols: int
) -> list[dict]:
    """校验 AI 给的对位结果：id 必须是已知格位，row/col 合法且互不重复。"""
    if isinstance(data, list):
        data = {"moves": data}
    if not isinstance(data, dict):
        raise AIError("AI 重排结果不是 JSON 对象")
    items = data.get("moves")
    if isinstance(items, dict):
        items = [{"id": key, **(value or {})} for key, value in items.items()]
    moves: list[dict] = []
    seen: set[str] = set()
    used: set[tuple[int, int]] = set()
    for item in items or []:
        if not isinstance(item, dict):
            continue
        entry_id = str(item.get("id") or "").strip()
        if entry_id not in known_ids or entry_id in seen:
            continue
        row = _int_or_none(item.get("row"))
        col = _int_or_none(item.get("col"))
        if row is None or col is None:
            continue
        if not (0 <= row < rows and 0 <= col < cols) or (row, col) in used:
            continue
        seen.add(entry_id)
        used.add((row, col))
        moves.append(
            {
                "id": entry_id,
                "row": row,
                "col": col,
                "photo": str(item.get("photo") or item.get("raw") or "").strip(),
            }
        )
    return moves


def _message_content(data) -> str:
    try:
        message = data["choices"][0]["message"]
        content = message["content"]
    except (KeyError, IndexError, TypeError) as exc:
        raise AIError("接口返回缺少 choices/message") from exc
    if isinstance(content, list):
        content = "".join(
            str(part.get("text") or "") if isinstance(part, dict) else str(part)
            for part in content
        )
    text = str(content or "")
    if text:
        return text
    reasoning = str(message.get("reasoning_content") or message.get("reasoning") or "")
    finish = str(data["choices"][0].get("finish_reason") or "")
    if reasoning:
        raise AIError(
            f"AI 只返回了思考内容，没有正式输出（finish={finish or '未知'}）；"
            "模型可能把输出预算用完了，换非推理模型或调大输出上限。",
            reasoning,
        )
    raise AIError(f"AI 返回了空内容（finish={finish or '未知'}），模型可能不支持图片或接口异常。")


def _stream_array_items(text: str, key: str) -> list:
    """流式返回里尽力取出顶层对象 "key" 数组里已完成的元素，没写完的最后一个忽略。"""
    pos = text.rfind('"' + key + '"')
    if pos < 0:
        return []
    start = text.find("[", pos)
    if start < 0:
        return []
    items: list = []
    depth = 0
    in_string = False
    escape = False
    elem_start = -1
    for index in range(start, len(text)):
        ch = text[index]
        if in_string:
            if escape:
                escape = False
            elif ch == "\\":
                escape = True
            elif ch == '"':
                in_string = False
            continue
        if ch == '"':
            in_string = True
        elif ch in "[{":
            depth += 1
            if depth == 1:
                elem_start = index + 1
        elif ch in "]}":
            if depth == 1 and elem_start >= 0:
                piece = text[elem_start:index].strip()
                if piece:
                    try:
                        items.append(json.loads(piece))
                    except json.JSONDecodeError:
                        pass
                elem_start = -1
            depth -= 1
            if depth <= 0:
                break
        elif ch == "," and depth == 1 and elem_start >= 0:
            piece = text[elem_start:index].strip()
            if piece:
                try:
                    items.append(json.loads(piece))
                except json.JSONDecodeError:
                    pass
            elem_start = index + 1
    return items


def format_ai_stream(text: str) -> str | None:
    """把流式返回整理成易读的中文排版视图；没有可显示的结果时返回 None。

    只渲染 JSON 结果（格位表 / BOM·订单行 / 其他 JSON），模型的分析过程不显示。
    """
    cells = _stream_array_items(text, "cells")
    if cells:
        seen: list[tuple[int, int, str, str]] = []
        for item in cells:
            cell = item if isinstance(item, dict) else _compact_cell(item)
            if not isinstance(cell, dict):
                continue
            row = _int_or_none(cell.get("row"))
            col = _int_or_none(cell.get("col"))
            if row is None or col is None:
                continue
            pn = str(cell.get("pn") or "").strip() or str(cell.get("raw") or "").strip()
            name = str(cell.get("name") or "").strip()
            seen.append((row, col, pn, name))
        if seen:
            seen.sort()
            lines = [f"已识别 {len(seen)} 格："]
            for row, col, pn, name in seen:
                line = f"格位 {row + 1}-{col + 1} ｜ {pn or '（读不清）'}"
                if name:
                    line += f" ｜ {name}"
                lines.append(line)
            return "\n".join(lines)
    rows = _stream_array_items(text, "rows")
    if rows:
        lines = []
        for item in rows:
            if not isinstance(item, dict):
                continue
            parts = []
            parent = str(item.get("parent") or "").strip()
            if parent:
                parts.append(parent)
            label = str(item.get("child") or item.get("pn") or "").strip()
            parts.append(label or "（无料号）")
            qty = item.get("qty")
            if isinstance(qty, (int, float)) and not isinstance(qty, bool) and qty:
                parts.append(f"×{_trim_float(float(qty))}")
            elif qty not in (None, ""):
                parts.append(f"×{qty}")
            name = str(item.get("name") or "").strip()
            if name:
                parts.append(name)
            package = str(item.get("package") or "").strip()
            if package:
                parts.append(package)
            lines.append(" ｜ ".join(parts))
        if lines:
            return f"已解析 {len(lines)} 行：\n" + "\n".join(lines)
    moves = _stream_array_items(text, "moves")
    if moves:
        lines = []
        for item in moves:
            if not isinstance(item, dict):
                continue
            row = _int_or_none(item.get("row"))
            col = _int_or_none(item.get("col"))
            if row is None or col is None:
                continue
            nums = [int(p) for p in re.split(r"[^0-9]+", str(item.get("id") or "")) if p]
            src = f"格位 {nums[0] + 1}-{nums[1] + 1}" if len(nums) >= 2 else "格位 ?"
            photo = str(item.get("photo") or item.get("raw") or "").strip()
            line = f"{src} → {row + 1}-{col + 1}"
            if photo:
                line += f" ｜ {photo}"
            lines.append(line)
        if lines:
            return f"已对上 {len(lines)} 格：\n" + "\n".join(lines)
    try:
        data = _extract_json(text)
    except AIError:
        return None
    if isinstance(data, dict):
        mapping = {k: v for k, v in data.items() if isinstance(v, (str, int, float))}
        if mapping and len(mapping) == len(data):
            return "\n".join(f"{k} ｜ {v}" for k, v in mapping.items())
    return json.dumps(data, ensure_ascii=False, indent=2)


def build_ai_html(reasoning: str, content: str) -> str:
    """把思考过程和正式结果排成一页 HTML：思考是灰色引用块，结果分条排版。"""
    parts: list[str] = []
    if reasoning.strip():
        parts.append(
            '<div style="color:#9aa0a6;font-size:10px;">思考过程</div>'
            '<div style="color:#9aa0a6;border-left:3px solid #d7dbe0;'
            'padding:2px 10px;margin:2px 0 0 0;">'
            + _html_text(reasoning)
            + "</div>"
        )
    parts.append(build_tail_html(content, bool(reasoning.strip())))
    return "".join(parts)


def build_tail_html(content: str, has_reasoning: bool) -> str:
    """思考块下面的结果区：排版好的结果，或等待提示。

    有思考块时首行加 10px 顶距，和思考块下方的留白一致。
    """
    gap = "margin-top:10px;" if has_reasoning else ""
    result = format_ai_stream(content)
    if result:
        head, *rows = result.split("\n")
        title = "返回结果"
        if head.startswith("已识别"):
            title = "识别结果"
        elif head.startswith("已解析"):
            title = "解析结果"
        elif head.startswith("已对上"):
            title = "对位结果"
        parts = [
            f'<div style="color:#9aa0a6;font-size:10px;{gap}">{title}</div>',
            f'<div style="font-weight:600;margin:2px 0 6px 0;">{_html_text(head)}</div>',
        ]
        body = []
        for index, line in enumerate(rows):
            bg = "background:#f6f8fa;" if index % 2 == 0 else ""
            body.append(f'<div style="padding:1px 10px;{bg}">{_html_row(line)}</div>')
        parts.append("".join(body))
        return "".join(parts)
    if has_reasoning:
        return f'<div style="color:#9aa0a6;{gap}">思考完成，正在输出结果…</div>'
    return f'<div style="color:#9aa0a6;{gap}">正在接收 AI 结果…</div>'


def _html_text(text: str) -> str:
    return (
        (text or "")
        .replace("&", "&amp;")
        .replace("<", "&lt;")
        .replace(">", "&gt;")
        .replace("\n", "<br>")
    )


def _html_row(line: str) -> str:
    return _html_text(line).replace(" ｜ ", ' <span style="color:#c3c9d1;">│</span> ')


def _extract_json(text: str):
    """尽量从模型回复里抠出 JSON；兼容代码块、前后说明、尾逗号。"""
    text = (text or "").strip().lstrip("\ufeff")
    candidates: list[str] = []
    for block in re.findall(r"```(?:json)?\s*(.*?)```", text, re.DOTALL | re.IGNORECASE):
        if block.strip():
            candidates.append(block.strip())
    candidates.append(text)
    for candidate in candidates:
        candidate = candidate.strip()
        for value in (candidate, _balanced_json(candidate), _balanced_json(candidate, arrays=True)):
            if not value:
                continue
            for fixed in (value, re.sub(r",\s*([}\]])", r"\1", value)):
                try:
                    data = json.loads(fixed)
                except json.JSONDecodeError:
                    continue
                if isinstance(data, str) and data.lstrip().startswith(("{", "[")):
                    try:
                        return json.loads(data)
                    except json.JSONDecodeError:
                        continue
                return data
    preview = re.sub(r"\s+", " ", text)[:300]
    raise AIError(f"AI 返回的内容不是有效 JSON（开头：{preview or '空'}）", text)


def _balanced_json(text: str, arrays: bool = False) -> str:
    """返回第一个完整的顶层 JSON 对象/数组，跳过字符串里的括号。"""
    opener, closer = ("[", "]") if arrays else ("{", "}")
    start = -1
    depth = 0
    in_string = False
    escape = False
    for index, ch in enumerate(text):
        if in_string:
            if escape:
                escape = False
            elif ch == "\\":
                escape = True
            elif ch == '"':
                in_string = False
            continue
        if ch == '"':
            in_string = True
        elif ch == opener:
            if depth == 0:
                start = index
            depth += 1
        elif ch == closer and depth:
            depth -= 1
            if depth == 0 and start >= 0:
                return text[start : index + 1]
    return ""


def _clean_cell(item: dict) -> dict:
    raw = str(item.get("raw") or "").strip()
    parsed = parse_label(raw) if raw else {}
    pn = str(item.get("pn") or "").strip()
    if pn and any(ch in pn for ch in "ΩΩ"):
        parsed_pn = parse_label(pn)
        pn = parsed_pn.get("pn") or pn
    if not pn and parsed.get("pn"):
        pn = parsed["pn"]
    if not pn:
        parsed_text = parse_label(" ".join(str(item.get(k) or "") for k in ("pn", "raw", "note")))
        pn = parsed_text.get("pn", "")
    spec = str(item.get("spec") or parsed.get("spec") or "").strip()
    voltage = str(item.get("voltage") or parsed.get("voltage") or "").strip()
    note = str(item.get("note") or parsed.get("note") or "").strip()
    raw_confidence = item.get("confidence")
    try:
        confidence = (
            float(raw_confidence)
            if raw_confidence is not None
            else (0.8 if raw else 0.0)
        )
    except (TypeError, ValueError):
        confidence = 0.8 if raw else 0.0
    ai_name = canonical_minor(str(item.get("name") or "").strip())
    local_name = canonical_minor(str(parsed.get("name") or "").strip())
    label_text = f"{raw} {pn}".strip()
    upper_label = label_text.upper()

    # 连接器外形相似，模型容易把 6pin 线对板/排线连接器看成 USB/FPC。
    # 标签没有对应依据时先退回大类，再由本地规则给具体小类。
    if ai_name == "USB连接器" and any(
        word in label_text for word in ("转串口", "转换芯片", "桥接")
    ):
        ai_name = "USB转换芯片"
    if ai_name == "USB连接器" and not any(
        word in upper_label for word in ("USB", "TYPE-C", "TYPEC")
    ):
        ai_name = "连接器"
    if ai_name in ("FFC / FPC连接器", "FFC连接线(柔性扁平线缆)") and not any(
        word in upper_label for word in ("FPC", "FFC")
    ):
        ai_name = "连接器"

    connector = connector_minor(raw, pn, ai_name, local_name, gate=label_text)
    if not connector and ai_name and major_for(ai_name) == "连接器":
        if not connector_leaf_supported(ai_name, label_text, ai_name):
            ai_name = "连接器"
        connector = connector_minor(raw, pn, ai_name, local_name, gate=label_text)
    if connector:
        pn = connector_part_name(raw, pn) or pn
    name = connector or ai_name or local_name
    generic_ai = (
        "",
        "贴片电阻",
        "电容",
        "贴片电容(MLCC)",
        "贴片电感",
        "通用二极管",
        "芯片",
        "集成电路",
        "传感器",
        "驱动芯片",
        "存储芯片",
        "其他接口",
        "其他模块",
        "其他",
    )
    if (
        not connector
        and local_name
        and local_name not in ("芯片", "集成电路", "其他")
        and ai_name in generic_ai
    ):
        name = local_name
    name = canonical_minor(name)
    return {
        "raw": raw,
        "pn": pn,
        "name": name,
        "spec": spec,
        "voltage": voltage,
        "note": note,
        "handwritten": bool(item.get("handwritten", False)),
        "confidence": max(0.0, min(1.0, confidence)),
    }


def _clean_bom_matches(data) -> list[dict]:
    """清洗 AI 的库存匹配结果；只保留 child + stock_pn 都有的条目。"""
    if isinstance(data, list):
        data = {"matches": data}
    if not isinstance(data, dict):
        raise AIError("BOM 库存匹配结果不是 JSON 对象")
    items = data.get("matches") or data.get("rows") or []
    if isinstance(items, dict):
        items = list(items.values())
    if not isinstance(items, list):
        raise AIError("BOM 库存匹配结果缺少 matches 数组")
    result: list[dict] = []
    for item in items:
        if not isinstance(item, dict):
            continue
        child = str(
            item.get("child") or item.get("pn") or item.get("value") or ""
        ).strip()
        stock_pn = str(
            item.get("stock_pn")
            or item.get("stock")
            or item.get("match")
            or item.get("inventory_pn")
            or ""
        ).strip()
        if not child or not stock_pn:
            continue
        reason = re.sub(
            r"\s+",
            " ",
            str(item.get("reason") or item.get("why") or item.get("note") or "").strip(),
        )
        result.append(
            {"child": child, "stock_pn": stock_pn, "reason": reason[:200]}
        )
    return result


def _clean_bom_rows(
    data, default_parent: str = ""
) -> tuple[
    list[tuple[str, str, float, str, str, str, str, str, str, str, str]],
    list[str],
]:
    if isinstance(data, list):
        data = {"rows": data}
    if not isinstance(data, dict):
        raise AIError("BOM 解析结果不是 JSON 对象")
    items = data.get("rows")
    if isinstance(items, dict):
        items = list(items.values())
    if not isinstance(items, list):
        raise AIError("BOM 解析结果缺少 rows 数组")

    skipped = data.get("skipped") or []
    if isinstance(skipped, str):
        skipped = [skipped]
    skipped = [str(x).strip() for x in skipped if str(x).strip()]
    parent_default = (default_parent or "").strip()
    merged: dict[tuple[str, str], float] = {}
    meta: dict[tuple[str, str], dict[str, str]] = {}
    order: list[tuple[str, str]] = []
    for item in items:
        if not isinstance(item, dict):
            continue
        parent = str(item.get("parent") or item.get("board") or "").strip() or parent_default
        if parent in {
            "（空）", "（未填）", "（未提供）", "空", "未填", "未提供",
            "N/A", "n/a", "无",
        }:
            parent = ""
        child = _normalize_bom_child(
            str(item.get("child") or item.get("pn") or item.get("value") or ""),
            str(item.get("spec") or item.get("package") or ""),
        )
        if not parent or not child:
            skipped.append(f"{child or '（空）'}：缺少父件或料号")
            continue
        qty = _qty_or_none(
            item.get("qty", item.get("quantity", item.get("count")))
        )
        if qty is None or qty <= 0:
            skipped.append(f"{child}：数量无效")
            continue

        package = str(
            item.get("package") or item.get("footprint") or item.get("spec") or ""
        ).strip()
        package = package_of(package) if package else ""
        if not package:
            base, child_spec = split_spec(child)
            if child_spec and _is_rc_value(base):
                package = child_spec
        name = str(
            item.get("name") or item.get("comment") or item.get("description") or ""
        ).strip()
        if not name:
            name = default_part_name(child)
        voltage = re.sub(
            r"\s+", "", str(item.get("voltage") or item.get("rating") or "").strip()
        )
        dielectric = re.sub(
            r"\s+",
            "",
            str(
                item.get("dielectric")
                or item.get("temperature")
                or item.get("temp_coeff")
                or ""
            ).strip(),
        ).upper()
        if dielectric in ("COG", "C0G"):
            dielectric = "C0G"
        tolerance = str(
            item.get("tolerance") or item.get("precision") or ""
        ).strip()
        lcsc = str(
            item.get("lcsc") or item.get("lcsc_part") or item.get("jlc") or ""
        ).strip().upper()
        link = str(
            item.get("link") or item.get("url") or item.get("purchase_url") or ""
        ).strip()
        note = re.sub(
            r"\s+",
            " ",
            str(item.get("note") or item.get("remark") or item.get("remarks") or "").strip(),
        )

        key = (parent, child)
        if key not in merged:
            merged[key] = 0.0
            meta[key] = {
                "name": "",
                "package": "",
                "voltage": "",
                "dielectric": "",
                "tolerance": "",
                "lcsc": "",
                "link": "",
                "note": "",
            }
            order.append(key)
        merged[key] += qty
        current = meta[key]
        for field, value in (
            ("name", name),
            ("package", package),
            ("voltage", voltage),
            ("dielectric", dielectric),
            ("tolerance", tolerance),
            ("lcsc", lcsc),
            ("link", link),
        ):
            if value and not current[field]:
                current[field] = value
        if note and note not in current["note"]:
            current["note"] = (
                f"{current['note']}；{note}" if current["note"] else note
            )

    rows = []
    for parent, child in order:
        info = meta[(parent, child)]
        rows.append(
            (
                parent,
                child,
                round(merged[(parent, child)], 6),
                info["name"],
                info["package"],
                info["voltage"],
                info["dielectric"],
                info["tolerance"],
                info["lcsc"],
                info["link"],
                info["note"],
            )
        )
    return rows, skipped[:12]


def _clean_order_rows(
    data,
) -> tuple[
    list[tuple[str, str, str, float, str, str, str, str, str, str]],
    list[str],
]:
    if isinstance(data, list):
        data = {"rows": data}
    if not isinstance(data, dict):
        raise AIError("订单解析结果不是 JSON 对象")
    items = data.get("rows")
    if isinstance(items, dict):
        items = list(items.values())
    if not isinstance(items, list):
        raise AIError("订单解析结果缺少 rows 数组")

    skipped = data.get("skipped") or []
    if isinstance(skipped, str):
        skipped = [skipped]
    skipped = [str(x).strip() for x in skipped if str(x).strip()]
    merged: dict[tuple[str, str, str, str, str], float] = {}
    meta: dict[tuple[str, str, str, str, str], dict[str, str]] = {}
    order: list[tuple[str, str, str, str, str]] = []
    for item in items:
        if not isinstance(item, dict):
            continue
        pn_raw = str(
            item.get("pn")
            or item.get("child")
            or item.get("value")
            or item.get("part")
            or ""
        ).strip()
        package_raw = str(
            item.get("package") or item.get("footprint") or item.get("spec") or ""
        ).strip()
        pn = _normalize_bom_child(pn_raw, package_raw)
        if not pn:
            skipped.append("（空）：缺少料号")
            continue
        qty = _qty_or_none(
            item.get("qty", item.get("quantity", item.get("count")))
        )
        if qty is None or qty <= 0:
            skipped.append(f"{pn}：数量无效")
            continue
        name = str(
            item.get("name") or item.get("comment") or item.get("description") or ""
        ).strip()
        if not name:
            name = default_part_name(pn)
        package = package_of(package_raw) if package_raw else ""
        if not package:
            _base, package = split_spec(pn)
        voltage = re.sub(
            r"\s+", "", str(item.get("voltage") or item.get("rating") or "").strip()
        )
        dielectric = re.sub(
            r"\s+",
            "",
            str(
                item.get("dielectric")
                or item.get("temperature")
                or item.get("temp_coeff")
                or ""
            ).strip(),
        ).upper()
        if dielectric in ("COG", "C0G"):
            dielectric = "C0G"
        tolerance = str(item.get("tolerance") or item.get("precision") or "").strip()
        lcsc = str(
            item.get("lcsc") or item.get("lcsc_part") or item.get("jlc") or ""
        ).strip().upper()
        link = str(
            item.get("link") or item.get("url") or item.get("purchase_url") or ""
        ).strip()
        note = re.sub(
            r"\s+",
            " ",
            str(item.get("note") or item.get("remark") or "").strip(),
        )

        key = (pn, package, voltage, dielectric, tolerance, lcsc, link)
        if key not in merged:
            merged[key] = 0.0
            meta[key] = {
                "name": "",
                "package": "",
                "voltage": "",
                "dielectric": "",
                "tolerance": "",
                "lcsc": "",
                "link": "",
                "note": "",
            }
            order.append(key)
        merged[key] += qty
        current = meta[key]
        for field, value in (
            ("name", name),
            ("package", package),
            ("voltage", voltage),
            ("dielectric", dielectric),
            ("tolerance", tolerance),
            ("lcsc", lcsc),
            ("link", link),
        ):
            if value and not current[field]:
                current[field] = value
        if note and note not in current["note"]:
            current["note"] = f"{current['note']}；{note}" if current["note"] else note

    rows = []
    for key in order:
        pn = key[0]
        info = meta[key]
        rows.append(
            (
                pn,
                info["name"],
                info["package"],
                round(merged[key], 6),
                info["voltage"],
                info["dielectric"],
                info["tolerance"],
                info["lcsc"],
                info["link"],
                info["note"],
            )
        )
    return rows, skipped[:12]


def _normalize_bom_child(child: str, spec: str = "") -> str:
    text = (child or "").strip()
    if not text:
        return ""
    # 模型有时会把「0603 (1608 Metric)」或耐压一起写进 child；只取第一个
    # 跟在电阻/电容值后面的封装号。
    for match in PACKAGE_RE.finditer(text):
        base = text[: match.start()].rstrip("-_ /(")
        value = _normalize_bom_value(base)
        if _is_rc_value(value):
            return f"{value}-{match.group(1).upper()}"
    value = _normalize_bom_value(text)
    package = package_of(spec) if spec else ""
    if package and _is_rc_value(value):
        return f"{value}-{package.upper()}"
    return value


def _normalize_bom_value(value: str) -> str:
    text = (value or "").strip().replace("µ", "u").replace("μ", "u")
    had_ohm = bool(re.search(r"(?i)\s*(?:Ω|Ω|OHMS?)\s*$", text))
    text = re.sub(r"(?i)\s*(?:Ω|Ω|OHMS?)\s*$", "", text)
    text = re.sub(r"\s+", "", text)
    match = re.fullmatch(r"(\d+)([rRkKmM])(\d+)", text)
    if match:
        return f"{_trim_num(match.group(1) + '.' + match.group(3))}{match.group(2).upper()}"
    match = re.fullmatch(r"(\d+(?:\.\d+)?)([rRkKmM])", text)
    if match:
        return f"{_trim_num(match.group(1))}{match.group(2).upper()}"
    match = re.fullmatch(r"(\d+(?:\.\d+)?)([pPnNuUmM])[fF]", text)
    if match:
        number = match.group(1)
        unit = match.group(2).lower()
        nf = float(number) * {"p": 1e-3, "n": 1.0, "u": 1e3, "m": 1e6}[unit]
        if nf >= 1000:
            return f"{_trim_float(nf / 1000)}uF"
        if nf < 1:
            return f"{_trim_float(nf * 1000)}pF"
        return f"{_trim_float(nf)}nF"
    if had_ohm and re.fullmatch(r"\d+(?:\.\d+)?", text):
        return f"{text}R"
    return text


def _trim_float(value: float) -> str:
    text = f"{value:.6f}".rstrip("0").rstrip(".")
    return text or "0"


def _trim_num(text: str) -> str:
    if "." not in text:
        return text
    return text.rstrip("0").rstrip(".")


def _is_rc_value(value: str) -> bool:
    return bool(RES_VALUE_RE.match(value) or CAP_VALUE_RE.match(value))


def _qty_or_none(value) -> float | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        return float(value)
    text = str(value or "").strip().replace(",", "")
    match = QTY_RE.match(text)
    if not match:
        return None
    try:
        return float(match.group(1))
    except ValueError:
        return None

