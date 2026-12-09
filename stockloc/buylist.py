"""待购买清单：BOM 缺料 → 待购买 → 比价 → 下单 → 到货进待入库。

纯逻辑，不依赖 Qt；页面在 ``ui/buy_page.py``。

设计约束：

* 清单存旁挂文件 ``data/buy_list.json``（正式库）或 ``data/demo_buy_list.json``
  （示例库；按库名区分，和 ``data/device*.json`` 同一套规则）。不进 ``stock.db``、
  不进 ops 同步，所以不会因为新表/新字段让旧客户端停止同步。
* 来源是 :func:`stockloc.purchase.build_purchase_lines`：缺口 > 0 的行直接转过来，
  库存未知的行也列出来，但不给采购数。
* 价格两个来源：立创价由 ``stockloc.jlc`` 公开接口取（人民币 ``shopCostPrice``），
  淘宝价由用户在内嵌淘宝搜索页里点选后写入或手工填；两个价都带查询/录入时间，
  页面上直接显示「什么时候查的」，不把旧价当现价。
* 合并规则（``merge_items``）：同一料号再次从 BOM 拉进来时刷新需求/缺口，
  立创编号、价格、状态、备注、链接都保留；采购数只往上抬，不会因为这次缺口
  变小就把已经准备下单的数量改小。
"""

from __future__ import annotations

import json
import math
import os
import re
from dataclasses import asdict, dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Iterable, Mapping
from urllib.parse import quote

from .bom import display_pn
from .lcsc_cny import required_qty, taobao_total, tier_price
from .purchase import PurchaseLine, normalize_lcsc

BUY_SUFFIX = "_buy_list.json"

STATUS_TODO = "待购买"
STATUS_ORDERED = "已下单"
STATUS_ARRIVED = "已到货"
STATUS_VALUES = (STATUS_TODO, STATUS_ORDERED, STATUS_ARRIVED)

TAOBAO_SEARCH_URL = "https://s.taobao.com/search?q="
LCSC_SEARCH_URL = "https://so.szlcsc.com/global.html?k="
LCSC_WORLD_URL = "https://www.lcsc.com/search?q="

_NUM_RE = re.compile(r"\d+(?:\.\d+)?")
# 「12.5-15.9」「12.5~15.9」取下限：先按最低价估算，下单时还能看到区间
_RANGE_RE = re.compile(r"\d+(?:\.\d+)?\s*(?:-|~|～|至|—)\s*\d+(?:\.\d+)?")
_TS_FORMAT = "%Y-%m-%d %H:%M"


def now_text() -> str:
    """本地时间戳（和界面、接单记录里显示的是同一种写法）。"""
    return datetime.now().strftime(_TS_FORMAT)


def buy_path(store_path: str | Path) -> Path:
    """``data/stock.db`` → ``data/buy_list.json``；示例库按库名分开。"""
    path = Path(store_path)
    if path.stem == "stock":
        return path.with_name("buy_list.json")
    return path.with_name(f"{path.stem}{BUY_SUFFIX}")


def parse_price(text: str | float | None) -> float | None:
    """把「¥0.0123」「0.0123/个」「12.5-15.9」读成单价。

    区间取最低档（先按便宜的那个估算）；负数和 0 当没有价格。
    """
    if text is None:
        return None
    if isinstance(text, (int, float)):
        value = float(text)
        return value if value > 0 else None
    raw = str(text).replace("￥", "¥").replace("，", ",").replace(",", "")
    candidates = _NUM_RE.findall(raw)
    if not candidates:
        return None
    value = float(candidates[0])
    return value if value > 0 else None


_PACK_PATTERNS = (
    # 「100只/包」「100 个每包」「50pcs/袋」：明确的整包写法
    re.compile(
        r"(\d{1,5})\s*(?:个|只|片|颗|支|pcs|pieces?)\s*(?:/|每)\s*(?:包|袋|盒|盘|卷|份|套)",
        re.I,
    ),
    # 「1包=100只」「每袋 50 个」
    re.compile(
        r"(?:一|每|1)\s*(?:包|袋|盒|盘|卷|份|套)\s*[=＝]?\s*(\d{1,5})\s*(?:个|只|片|颗|支|pcs)",
        re.I,
    ),
    # 「100只装」「50 只一包」
    re.compile(r"(\d{1,5})\s*(?:个|只|片|颗|支)\s*(?:装|一包|每包)", re.I),
    # 「×100」「* 50 只」
    re.compile(r"[×xX*]\s*(\d{1,5})\s*(?:个|只|片|颗|支|pcs)", re.I),
    # 「100PCS/pack」
    re.compile(r"(\d{1,5})\s*(?:pcs|pieces?)\s*(?:/|per|每)\s*(?:pack|bag|box)", re.I),
)


def infer_pack(text: str) -> int:
    """从商品标题里认「一份是多少个」；认不出就当 1（单买）。

    只认明确的整包写法（``/包``、``1包=100只``、``100只装``、``×100``）。
    光写「100只」的不算——那可能是「100 只起卖」也可能是一包 100 只，
    猜错了小计会差一百倍，宁可让用户在表格里把整包数填上去。
    """
    body = str(text or "")
    for pattern in _PACK_PATTERNS:
        match = pattern.search(body)
        if not match:
            continue
        try:
            value = int(match.group(1))
        except (TypeError, ValueError):
            continue
        if 1 < value <= 100000:
            return value
    return 1


def parse_ship(text: str | float | None) -> float | None:
    """运费：0 是有效值（包邮），空/「不包邮」是没读到。

    ``parse_price`` 把 0 当没价，不能拿来读运费。
    """
    if text is None:
        return None
    if isinstance(text, (int, float)):
        value = float(text)
        return value if value >= 0 else None
    raw = str(text).strip()
    if not raw:
        return None
    if "不包邮" in raw or "运费到付" in raw:
        return None
    if "包邮" in raw or "免运费" in raw or "免邮" in raw:
        return 0.0
    raw = raw.replace("￥", "¥").replace("，", ",").replace(",", "")
    match = _NUM_RE.search(raw)
    if not match:
        return None
    value = float(match.group(0))
    return value if value >= 0 else None


def fmt_money(value: float | None) -> str:
    """单价显示：便宜的多留几位小数，避免 0.00xx 全变成 0.00。"""
    if value is None:
        return "—"
    number = float(value)
    if number >= 100:
        return f"{number:.1f}"
    if number >= 1:
        return f"{number:.2f}"
    if number >= 0.1:
        return f"{number:.3f}"
    return f"{number:.4f}"


def fmt_total(value: float | None) -> str:
    """合计金额：整数元以上两位小数；几毛几分的也保留 4 位，别显示成 0.00。"""
    if value is None:
        return "—"
    number = float(value)
    if number >= 1 or number == 0:
        return f"{number:.2f}"
    return f"{number:.4f}"


def taobao_query(item: "BuyItem") -> str:
    """淘宝搜索关键词：型号/阻容值 + 封装 + 类型，去掉「Ω」写法的歧义。"""
    bits: list[str] = []
    base = display_pn(item.base or item.pn).replace("Ω", "Ω")
    if base:
        bits.append(base)
    if item.package:
        bits.append(item.package)
    name = (item.name or "").strip()
    if name and name not in ("（未建档）", "其他"):
        bits.append(name)
    return " ".join(bits).strip()


def taobao_url(keyword: str) -> str:
    return TAOBAO_SEARCH_URL + quote((keyword or "").strip())


def lcsc_url(code: str) -> str:
    code = normalize_lcsc(code)
    if code:
        return LCSC_SEARCH_URL + code
    return ""


def is_stale(stamp: str, days: float = 7) -> bool:
    """查询时间超过 ``days`` 天就算旧价（页面会标灰，查价时重新拉）。"""
    if not stamp:
        return True
    try:
        when = datetime.strptime(stamp, _TS_FORMAT)
    except (TypeError, ValueError):
        return True
    return (datetime.now() - when).total_seconds() > days * 86400


@dataclass
class BuyItem:
    """待购买清单里的一行；价格字段各自带查询时间。

    立创这边存的是**阶梯价**（``lcsc_tiers``：``[(起订量, 单价)]``）和起订量
    ``lcsc_moq``，因为「买这些一共多少钱」取决于实买数量和落在哪一档。
    ``lcsc_price`` 只是从阶梯价算出来的落地单价缓存（显示/排序方便），
    **不参与算钱**，也没有任何回退逻辑用到它。
    """

    pn: str
    base: str = ""
    name: str = ""
    package: str = ""
    voltage: str = ""
    dielectric: str = ""
    tolerance: str = ""
    need: float = 0.0
    stock: float = 0.0
    gap: float | None = 0.0
    qty: int | None = None
    counted: bool = True
    multi_package: bool = False
    lcsc: str = ""
    lcsc_model: str = ""
    lcsc_package: str = ""
    lcsc_price: float | None = None
    lcsc_tiers: list[tuple[int, float]] = field(default_factory=list)
    lcsc_moq: int = 0
    lcsc_stock: int | None = None
    lcsc_at: str = ""
    taobao_price: float | None = None
    taobao_pack: int = 1
    # 运费：0 = 包邮；None = 还没读到（不假装包邮）
    taobao_ship: float | None = None
    taobao_url: str = ""
    taobao_title: str = ""
    taobao_at: str = ""
    status: str = STATUS_TODO
    note: str = ""
    source: str = ""
    # 这条缺口是从哪块板（板子库 id）来的；0 = 不知道（老清单 / 手加的）
    board: int = 0
    locations: str = ""
    added_at: str = ""
    updated_at: str = ""

    # ---- 派生值 ----
    @property
    def display(self) -> str:
        return display_pn(self.pn)

    @property
    def lcsc_buy(self) -> tuple[int | None, float | None, float | None]:
        """立创这边「实际要买几个 / 落档单价 / 小计」。

        起订量比缺口大的时候按起订量买（15 个的缺口遇上 100 个起订，就是买
        100 个、花 1.33 元），这才是下单页上会显示的钱。

        **只认阶梯价**：没有 ``lcsc_tiers`` 就是没价（``None``）。绝不能退回
        ``lcsc_price``——那个字段以前存的是 jlcpcb 选料接口的 ``shopCostPrice``，
        和立创商城中文站的实际价差 3 倍多（C25900：接口 0.00401，商城 100+ ￥0.0102），
        拿它乘数量就会算出「100 个 0.40 元」这种错账。
        """
        buy = required_qty(self.qty, self.lcsc_moq)
        if buy is None:
            return None, None, None
        unit = tier_price(self.lcsc_tiers, buy)
        if unit is None:
            return buy, None, None
        return buy, unit, round(buy * unit, 6)

    @property
    def taobao_buy(self) -> tuple[int | None, float | None]:
        """淘宝这一侧「要买几个（按整包向上取整）/ 小计」。"""
        return taobao_total(self.qty, self.taobao_price, self.taobao_pack)

    @property
    def taobao_pay(self) -> float | None:
        """淘宝实付款 = 小计 + 运费；运费没填就是 None（不按包邮假装）。"""
        total = self.taobao_buy[1]
        if total is None or self.taobao_ship is None:
            return None
        return round(total + float(self.taobao_ship), 6)

    @property
    def _taobao_total_with_ship(self) -> float | None:
        """比价用的小计：知道运费就把运费算进去（不知道就只比货价）。"""
        total = self.taobao_buy[1]
        if total is None or self.taobao_ship is None:
            return total
        return round(total + float(self.taobao_ship), 6)

    @property
    def best_price(self) -> float | None:
        """比价用：两侧都有小计时比每**个**的均价；否则用已知单价。"""
        lcsc_per = self._per_unit("立创")
        taobao_per = self._per_unit("淘宝")
        known = [p for p in (lcsc_per, taobao_per) if p is not None]
        return min(known) if known else None

    @property
    def best_price_source(self) -> str:
        lcsc_per = self._per_unit("立创")
        taobao_per = self._per_unit("淘宝")
        if lcsc_per is None and taobao_per is None:
            return ""
        if taobao_per is None:
            return "立创"
        if lcsc_per is None:
            return "淘宝"
        return "淘宝" if taobao_per <= lcsc_per else "立创"

    def _per_unit(self, source: str) -> float | None:
        if source == "立创":
            buy, _unit, total = self.lcsc_buy
            # 立创只认阶梯价算出来的小计；没有阶梯价就是没价（见 lcsc_buy 的说明）
            if total is not None and buy:
                return total / buy
            return None
        buy, _ = self.taobao_buy
        total = self._taobao_total_with_ship
        if total is not None and buy:
            return total / buy
        return self.taobao_price

    @property
    def amount(self) -> float | None:
        """这一行真正要花的钱：两侧都按「实买数量 × 落档价 / 整包价」算，取低的那侧。

        淘宝这边知道运费就把运费加上（不知道就只比货价，不假装包邮）。
        """
        lcsc_total = self.lcsc_buy[2]
        taobao_total_price = self._taobao_total_with_ship
        known = [v for v in (lcsc_total, taobao_total_price) if v is not None]
        return min(known) if known else None

    @property
    def todo(self) -> bool:
        return self.status != STATUS_ARRIVED

    @property
    def meta_text(self) -> str:
        return " · ".join(
            x for x in (self.dielectric, self.tolerance) if x
        )

    # ---- 序列化 ----
    def to_dict(self) -> dict:
        data = asdict(self)
        for key in ("need", "stock", "gap"):
            value = data.get(key)
            data[key] = None if value is None else round(float(value), 6)
        for key in ("lcsc_price", "taobao_price", "taobao_ship"):
            value = data.get(key)
            data[key] = None if value is None else round(float(value), 8)
        data["lcsc_tiers"] = [
            [int(start), float(price)] for start, price in self.lcsc_tiers
        ]
        if data.get("qty") is not None:
            data["qty"] = int(data["qty"])
        return data

    @classmethod
    def from_dict(cls, data: Mapping) -> "BuyItem | None":
        pn = str(data.get("pn") or "").strip()
        if not pn:
            return None
        tiers = _tiers(data.get("lcsc_tiers"))
        # 老清单里的 lcsc_price 是 jlcpcb 选料接口的参考价（和商城价差 3 倍），
        # 没有阶梯价就一并丢掉，免得旧账继续被当成商城价显示/计算。
        price = parse_price(data.get("lcsc_price")) if tiers else None
        return cls(
            pn=pn,
            base=str(data.get("base") or "").strip(),
            name=str(data.get("name") or ""),
            package=str(data.get("package") or ""),
            voltage=str(data.get("voltage") or ""),
            dielectric=str(data.get("dielectric") or ""),
            tolerance=str(data.get("tolerance") or ""),
            need=_float(data.get("need"), 0.0) or 0.0,
            stock=_float(data.get("stock"), 0.0) or 0.0,
            gap=_float(data.get("gap")),
            qty=_int(data.get("qty")),
            counted=bool(data.get("counted", True)),
            multi_package=bool(data.get("multi_package", False)),
            lcsc=normalize_lcsc(str(data.get("lcsc") or "")),
            lcsc_model=str(data.get("lcsc_model") or ""),
            lcsc_package=str(data.get("lcsc_package") or ""),
            lcsc_price=price,
            lcsc_tiers=tiers,
            lcsc_moq=_int(data.get("lcsc_moq")) or 0,
            lcsc_stock=_int(data.get("lcsc_stock")),
            lcsc_at=str(data.get("lcsc_at") or ""),
            taobao_price=parse_price(data.get("taobao_price")),
            taobao_pack=_int(data.get("taobao_pack")) or 1,
            taobao_ship=parse_ship(data.get("taobao_ship")),
            taobao_url=str(data.get("taobao_url") or ""),
            taobao_title=str(data.get("taobao_title") or ""),
            taobao_at=str(data.get("taobao_at") or ""),
            status=str(data.get("status") or STATUS_TODO),
            note=str(data.get("note") or ""),
            source=str(data.get("source") or ""),
            board=_int(data.get("board")) or 0,
            locations=str(data.get("locations") or ""),
            added_at=str(data.get("added_at") or ""),
            updated_at=str(data.get("updated_at") or ""),
        )


def _float(value, default: float | None = None) -> float | None:
    if value in (None, ""):
        return default
    try:
        return float(value)
    except (TypeError, ValueError):
        return default


def _int(value) -> int | None:
    if value in (None, ""):
        return None
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def _tiers(value) -> list[tuple[int, float]]:
    """阶梯价 ``[(起订量, 单价)]``；坏数据跳过，按起订量升序。"""
    tiers: list[tuple[int, float]] = []
    for pair in value or []:
        try:
            start, price = int(pair[0]), float(pair[1])
        except (TypeError, ValueError, IndexError):
            continue
        if start > 0 and price > 0:
            tiers.append((start, price))
    return sorted(tiers)


def item_from_line(
    line: PurchaseLine,
    source: str = "",
    *,
    added_at: str = "",
    board: int = 0,
) -> BuyItem:
    """采购单的一行 → 待购买的一行（数量、需求、编号、链接都带过来）。"""
    stamp = added_at or now_text()
    return BuyItem(
        pn=line.pn,
        base=line.part_pn or line.pn,
        name=line.name,
        package=line.package,
        voltage=line.voltage,
        dielectric=line.dielectric,
        tolerance=line.tolerance,
        need=float(line.need),
        stock=float(line.stock),
        gap=None if line.shortage is None else float(line.shortage),
        qty=line.buy_qty,
        counted=bool(line.counted),
        multi_package=bool(line.multi_package),
        lcsc=normalize_lcsc(line.lcsc),
        status=STATUS_TODO,
        note=line.note,
        source=source,
        board=int(board or 0),
        locations=line.locations,
        added_at=stamp,
        updated_at=stamp,
    )


def items_from_lines(
    lines: Iterable[PurchaseLine], source: str = "", *, board: int = 0
) -> list[BuyItem]:
    return [item_from_line(line, source, board=board) for line in lines]


def merge_items(existing: Iterable[BuyItem], incoming: Iterable[BuyItem]) -> list[BuyItem]:
    """把新一轮 BOM 缺料并进现有清单。

    * 同一料号：刷新需求/库存/缺口/名称/封装，保留编号、价格、状态、链接、备注；
    * 采购数只往上抬（这次缺口更大时按新缺口），不会把已准备下单的数量改小；
    * 现有清单里这次没出现的行原样保留（可能来自别的板子，不能悄悄删掉）。
    """
    by_pn = {item.pn: item for item in existing}
    fresh: list[BuyItem] = []
    for new in incoming:
        old = by_pn.pop(new.pn, None)
        if old is None:
            fresh.append(new)
            continue
        old.need = new.need
        old.stock = new.stock
        old.gap = new.gap
        old.counted = new.counted
        old.multi_package = new.multi_package
        for field_name in ("name", "package", "voltage", "dielectric",
                           "tolerance", "base", "locations"):
            value = getattr(new, field_name)
            if value:
                setattr(old, field_name, value)
        if not old.lcsc and new.lcsc:
            old.lcsc = new.lcsc
        if not old.note and new.note:
            old.note = new.note
        if not old.source and new.source:
            old.source = new.source
        if not old.board and new.board:
            old.board = new.board
        if old.qty is None:
            old.qty = new.qty
        elif new.qty is not None and new.qty > old.qty:
            old.qty = new.qty
        old.updated_at = now_text()
        fresh.append(old)
    tail = list(by_pn.values())
    return [*fresh, *tail]


def source_board_name(item: BuyItem) -> str:
    """这一行来自哪块板（给人看的名字）。

    卡片上记的是 ``board``（板子库 id）；老清单只有 ``source``（``BOM · 板名``）。
    两样都没有时算「未归属」——手加的、或很久以前加进来又说不清出处的行。
    """
    text = str(item.source or "").strip()
    if text.startswith("BOM ·"):
        return text[len("BOM ·"):].strip() or "未命名板"
    return text or ""


def board_keys(items: Iterable[BuyItem]) -> dict[tuple[int, str], int]:
    """清单按板子分组：``{(板子 id, 显示名): 条数}``（顺序按清单里出现的先后）。

    **有 id 就只用 id**：``source`` 里写的是板子的 BOM 根件（``BOM · PCB-A``），
    和板子库里的名字（``控制板``）不是一回事，混用会把同一块板拆成两条。
    只有老清单没有 id 时才退回用 ``source`` 里的名字归类；id 为 0 且没有名字的
    行归到「未归属」。
    """
    out: dict[tuple[int, str], int] = {}
    for item in items:
        board = int(item.board or 0)
        name = "" if board else (source_board_name(item) or "未归属")
        key = (board, name)
        out[key] = out.get(key, 0) + 1
    return out


def items_of_board(
    items: Iterable[BuyItem], board: int, name: str = ""
) -> list[BuyItem]:
    """挑出属于某块板的行；``board`` 为 0 时按 ``name``（老清单的 source）匹配。"""
    board = int(board or 0)
    if board:
        return [item for item in items if int(item.board or 0) == board]
    return [
        item
        for item in items
        if not int(item.board or 0)
        and (source_board_name(item) or "未归属") == (name or "未归属")
    ]


def load_document(path: str | Path) -> tuple[list[BuyItem], str]:
    """读清单；损坏/缺字段一律按空处理，不让页面打不开。"""
    try:
        with open(path, "r", encoding="utf-8") as fh:
            data = json.load(fh)
    except (OSError, ValueError):
        return [], ""
    if isinstance(data, Mapping):
        rows = data.get("items") or []
        updated = str(data.get("updated_at") or "")
    elif isinstance(data, list):  # 旧格式/手写文件
        rows = data
        updated = ""
    else:
        return [], ""
    items: list[BuyItem] = []
    for row in rows if isinstance(rows, list) else []:
        if isinstance(row, Mapping):
            item = BuyItem.from_dict(row)
            if item is not None:
                items.append(item)
    return items, updated


def load_buy_list(path: str | Path) -> list[BuyItem]:
    return load_document(path)[0]


def save_buy_list(path: str | Path, items: Iterable[BuyItem]) -> None:
    """原子写：先写 ``.tmp`` 再 ``os.replace``，中途断电不会留下半个文件。"""
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    payload = {
        "version": 1,
        "updated_at": now_text(),
        "items": [item.to_dict() for item in items],
    }
    text = json.dumps(payload, ensure_ascii=False, indent=2) + "\n"
    tmp = target.with_name(target.name + ".tmp")
    with open(tmp, "w", encoding="utf-8", newline="\n") as fh:
        fh.write(text)
        fh.flush()
        os.fsync(fh.fileno())
    os.replace(tmp, target)


def total_amount(items: Iterable[BuyItem]) -> float:
    return round(sum(item.amount or 0.0 for item in items), 4)


def items_without_price(items: Iterable[BuyItem]) -> list[BuyItem]:
    return [item for item in items if item.best_price is None]


CSV_HEADER = (
    "状态", "料号", "名称", "封装", "耐压", "需求", "库存", "缺口", "采购数",
    "立创编号", "立创实买", "立创单价", "立创小计", "立创阶梯", "立创起订",
    "立创查询", "淘宝单价", "淘宝包数", "淘宝小计", "淘宝运费", "淘宝实付",
    "淘宝录入", "选用", "这一行小计", "淘宝链接", "来源", "备注",
)


def export_csv(items: Iterable[BuyItem], path: str | Path) -> None:
    """导出 UTF-8 BOM 的 CSV，Excel 直接打开不乱码。

    价格列写的是「这一行真要花多少钱」：立创按实买数量落档，淘宝按整包，
    知道运费时「淘宝实付」和这一行小计都含运费。
    """
    import csv

    from .store import fmt_qty

    with open(path, "w", encoding="utf-8-sig", newline="") as fh:
        writer = csv.writer(fh)
        writer.writerow(CSV_HEADER)
        for item in items:
            lcsc_buy, lcsc_unit, lcsc_total = item.lcsc_buy
            taobao_buy, taobao_total_price = item.taobao_buy
            writer.writerow(
                [
                    item.status,
                    item.display,
                    item.name,
                    item.package,
                    item.voltage,
                    fmt_qty(item.need),
                    fmt_qty(item.stock) if item.counted else "",
                    fmt_qty(item.gap) if item.gap is not None else "",
                    str(item.qty or ""),
                    item.lcsc,
                    "" if lcsc_buy is None else str(lcsc_buy),
                    "" if lcsc_unit is None else fmt_money(lcsc_unit),
                    "" if lcsc_total is None else fmt_total(lcsc_total),
                    " / ".join(
                        f"{start}+{fmt_money(price)}" for start, price in item.lcsc_tiers
                    ),
                    str(item.lcsc_moq or ""),
                    item.lcsc_at,
                    "" if item.taobao_price is None else fmt_money(item.taobao_price),
                    "" if taobao_buy is None else str(taobao_buy),
                    "" if taobao_total_price is None else fmt_total(taobao_total_price),
                    "" if item.taobao_ship is None else fmt_total(item.taobao_ship),
                    "" if item.taobao_pay is None else fmt_total(item.taobao_pay),
                    item.taobao_at,
                    item.best_price_source,
                    "" if item.amount is None else fmt_total(item.amount),
                    item.taobao_url,
                    item.source,
                    item.note,
                ]
            )


@dataclass
class TaobaoOffer:
    """淘宝搜索结果里的一条；``price`` 是区间下限。"""

    title: str = ""
    url: str = ""
    price: float | None = None
    price_high: float | None = None
    sales: str = ""
    # 店铺名（搜索卡片上读到的）；「少快递」策略靠它把几行凑到同一家店
    shop: str = ""
    # 淘宝常见的整包卖（100 只/包）：一份是多少个，小计按包数向上取整
    pack: int = 1

    @property
    def price_text(self) -> str:
        if self.price is None:
            return "—"
        text = f"¥{fmt_money(self.price)}"
        if self.price_high is not None and self.price_high != self.price:
            text += f"–{fmt_money(self.price_high)}"
        return text

    @property
    def label(self) -> str:
        title = self.title or "（无标题）"
        shop = f"　{self.shop}" if self.shop else ""
        return f"{self.price_text}　{title}{shop}"


def taobao_offers(rows: Iterable[Mapping]) -> list[TaobaoOffer]:
    """内嵌页抓回来的原始行 → 候选列表；没有价格的丢掉。"""
    offers: list[TaobaoOffer] = []
    for row in rows or []:
        if not isinstance(row, Mapping):
            continue
        url = str(row.get("href") or row.get("url") or "").strip()
        title = re.sub(r"\s+", " ", str(row.get("title") or "")).strip()
        price = parse_price(row.get("price"))
        # 不再从标题里猜价格：标题里的数字是阻值/容值/数量，猜出来只会是错价
        if price is None:
            continue
        pack = _int(row.get("pack")) or infer_pack(title)
        offers.append(
            TaobaoOffer(
                title=title or "（无标题）",
                url=url,
                price=price,
                price_high=parse_price(row.get("priceHigh")),
                sales=str(row.get("sales") or ""),
                shop=str(row.get("shop") or "").strip()[:40],
                pack=max(1, int(pack)),
            )
        )
    return offers[:24]


def cheapest_offer(offers: Iterable[TaobaoOffer]) -> TaobaoOffer | None:
    priced = [offer for offer in offers if offer.price is not None]
    return min(priced, key=lambda offer: offer.price) if priced else None


class BuyListStore:
    """待购买清单的读写入口（内存副本 + 立即落盘）。

    两个页面共用同一个实例：BOM 页把缺口并进来，待购买页改状态/价格，都走
    这里，写入顺序一致，不会出现「页面 A 保存把页面 B 刚改的覆盖掉」。
    """

    def __init__(self, db_path: str | Path):
        self.path = buy_path(db_path)
        self.items: list[BuyItem] = []
        self.updated_at = ""
        self.last_error = ""
        self.reload()

    def reload(self) -> None:
        self.items, self.updated_at = load_document(self.path)
        self.last_error = ""

    def save(self) -> bool:
        """落盘；失败只记 ``last_error``（只读目录、磁盘满），不抛给界面。"""
        try:
            save_buy_list(self.path, self.items)
        except OSError as exc:
            self.last_error = str(exc)
            return False
        self.last_error = ""
        return True

    def get(self, pn: str) -> BuyItem | None:
        for item in self.items:
            if item.pn == pn:
                return item
        return None

    def add_lines(
        self, lines: Iterable[PurchaseLine], source: str = "", *, board: int = 0
    ) -> tuple[int, int]:
        """把采购单的行并进清单；返回（新增条数，更新条数）。"""
        incoming = items_from_lines(lines, source, board=board)
        before = {item.pn for item in self.items}
        before_rows = {item.pn: item for item in self.items}
        merged = merge_items(self.items, incoming)
        self.items = merged
        added = sum(1 for item in incoming if item.pn not in before)
        updated = len(incoming) - added
        # merge 会就地改老对象；数量/状态没变时也算「更新」，界面按条数提示即可。
        del before_rows
        self.save()
        return added, updated

    def add_item(self, item: BuyItem) -> None:
        if self.get(item.pn) is None:
            self.items.append(item)
        self.save()

    def remove(self, pns: Iterable[str]) -> int:
        remove = {pn for pn in pns if pn}
        before = len(self.items)
        self.items = [item for item in self.items if item.pn not in remove]
        if len(self.items) != before:
            self.save()
        return before - len(self.items)

    def clear_arrived(self) -> int:
        """删掉已到货的行（到货已经进了待入库/库位图，清单里不用再留）。"""
        before = len(self.items)
        self.items = [
            item for item in self.items if item.status != STATUS_ARRIVED
        ]
        if len(self.items) != before:
            self.save()
        return before - len(self.items)


__all__ = [
    "BUY_SUFFIX",
    "CSV_HEADER",
    "BuyItem",
    "BuyListStore",
    "LCSC_SEARCH_URL",
    "LCSC_WORLD_URL",
    "STATUS_ARRIVED",
    "STATUS_ORDERED",
    "STATUS_TODO",
    "STATUS_VALUES",
    "TAOBAO_SEARCH_URL",
    "TaobaoOffer",
    "board_keys",
    "buy_path",
    "cheapest_offer",
    "export_csv",
    "fmt_money",
    "fmt_total",
    "infer_pack",
    "is_stale",
    "item_from_line",
    "items_from_lines",
    "items_of_board",
    "items_without_price",
    "lcsc_url",
    "load_buy_list",
    "load_document",
    "merge_items",
    "now_text",
    "parse_price",
    "parse_ship",
    "save_buy_list",
    "source_board_name",
    "taobao_offers",
    "taobao_query",
    "taobao_url",
    "total_amount",
]
