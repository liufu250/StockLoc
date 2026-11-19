"""库存批量补 LCSC 编号：匹配、写回与整批撤销。

只做纯逻辑，不弹窗、不打日志：UI 在 ``ui/lcsc_backfill_dialog.py``。
查询走 :class:`stockloc.jlc.JlcLookup` 的 ``search()``（多候选、带价格，
自带缓存、1 次/秒全局限速和失败重试 1 次），本模块不另造请求层。

匹配规则在 :mod:`stockloc.lcsc_match`：先按阻值/容值、封装、耐压、介质、
精度筛掉不兼容的候选，再按采购数量取最低价；不兼容候选只供手工对比。
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from difflib import SequenceMatcher
from typing import Iterable, Mapping

from .jlc import JlcLookup, JlcPart
from .lcsc_match import (
    KIND_MODEL,
    collect_candidates,
    search_queries as match_queries,
    spec_from_fields,
)

CODE_RE = re.compile(r"^C\d+$", re.IGNORECASE)
HIGH_CONFIDENCE = 0.9
MAX_CANDIDATES = 3


def is_valid_code(text: str) -> bool:
    """LCSC 编号格式：``C`` + 数字，例如 ``C25804``。"""
    return bool(CODE_RE.match((text or "").strip()))


def normalize_code(text: str) -> str:
    """校验并统一成大写；格式不对抛 ``ValueError``。"""
    code = (text or "").strip().upper()
    if not CODE_RE.match(code):
        raise ValueError("LCSC 编号格式应为 C12345")
    return code


def _norm(text: str) -> str:
    """型号/封装比较用的归一化：忽略大小写、空格、连字符和括号。"""
    return re.sub(r"[^0-9a-z\u4e00-\u9fff]+", "", str(text or "").lower())


def match_confidence(item: "BackfillItem", part: JlcPart) -> float:
    """0–1 的匹配度：型号为主，封装做加减分。"""
    pn = _norm(item.pn)
    model = _norm(part.model)
    if pn and model:
        if pn == model:
            score = 1.0
        elif pn in model or model in pn:
            shorter = min(len(pn), len(model))
            longer = max(len(pn), len(model))
            score = 0.88 + 0.12 * shorter / longer
        else:
            score = SequenceMatcher(None, pn, model).ratio()
            if score < 0.60:
                score *= 0.70
    elif model:
        score = 0.55  # 本行没型号，只能按关键词碰运气
    else:
        score = 0.40

    pkg = _norm(item.spec)
    part_pkg = _norm(part.package)
    if pkg and part_pkg:
        if pkg == part_pkg or pkg in part_pkg or part_pkg in pkg:
            score += 0.05
        else:
            score -= 0.15
    return round(max(0.0, min(1.0, score)), 2)


@dataclass
class Candidate:
    """一个立创候选；``confidence`` 是型号相似度，``spec_match`` 是性能匹配度。"""

    code: str
    model: str = ""
    package: str = ""
    confidence: float = 0.0
    price: float | None = None
    stock: int = 0
    compatible: bool = True
    spec_match: float = 0.0
    reason: str = ""
    order_qty: int = 1

    @property
    def label(self) -> str:
        bits = [self.code]
        if self.model:
            bits.append(self.model)
        if self.package:
            bits.append(self.package)
        if self.price is not None:
            bits.append(f"{self.price:.4f}/个")
        else:
            bits.append("无价格")
        if self.order_qty > 1:
            bits.append(f"起订 {self.order_qty}")
        if not self.compatible:
            bits.append("不兼容")
        elif self.spec_match >= HIGH_CONFIDENCE:
            bits.append("性能匹配")
        else:
            bits.append(f"{self.confidence:.0%}")
        return " · ".join(bits)


@dataclass
class BackfillItem:
    """一行待补编号的零件，以及它的候选。"""

    pn: str
    name: str = ""
    spec: str = ""
    voltage: str = ""
    dielectric: str = ""
    tolerance: str = ""
    candidates: list[Candidate] = field(default_factory=list)
    status: str = "pending"  # pending / ok / not_found / error
    error: str = ""

    @property
    def best(self) -> Candidate | None:
        return self.candidates[0] if self.candidates else None

    @property
    def has_compatible(self) -> bool:
        return any(candidate.compatible for candidate in self.candidates)

    @property
    def high_confidence(self) -> bool:
        best = self.best
        if best is None or not best.compatible or best.price is None:
            return False
        return (
            best.spec_match >= HIGH_CONFIDENCE
            or best.confidence >= HIGH_CONFIDENCE
        )


def pending_items(store) -> list[BackfillItem]:
    """库存里 ``parts.lcsc`` 为空的零件。"""
    return [
        BackfillItem(
            pn=str(part.get("pn") or "").strip(),
            name=str(part.get("name") or "").strip(),
            spec=str(part.get("spec") or "").strip(),
            voltage=str(part.get("voltage") or "").strip(),
            dielectric=str(part.get("dielectric") or "").strip(),
            tolerance=str(part.get("tolerance") or "").strip(),
        )
        for part in store.parts()
        if not str(part.get("lcsc") or "").strip()
    ]


def search_queries(item: BackfillItem) -> list[str]:
    """兼容旧接口：按性能匹配规则生成关键词（值 + 封装，再按耐压/精度收窄）。"""
    spec = spec_from_fields(
        item.pn,
        name=item.name,
        spec=item.spec,
        voltage=item.voltage,
        dielectric=item.dielectric,
        tolerance=item.tolerance,
        qty=1,
    )
    return match_queries(spec)


def find_candidates(
    item: BackfillItem,
    lookup: JlcLookup,
    *,
    max_candidates: int = MAX_CANDIDATES,
) -> BackfillItem:
    """查多颗候选，按性能筛完后按价格从低到高排，最多留 ``max_candidates`` 个。

    兼容候选优先；没有兼容候选时也保留不兼容的，方便手工对比，但不会自动选中。
    """
    item.candidates = []
    item.error = ""
    item.status = "pending"

    spec = spec_from_fields(
        item.pn,
        name=item.name,
        spec=item.spec,
        voltage=item.voltage,
        dielectric=item.dielectric,
        tolerance=item.tolerance,
        qty=1,
    )
    result = collect_candidates(lookup, spec, limit=50, max_queries=2)

    if not result.candidates:
        item.status = (
            "error"
            if "请求失败" in (result.error or "")
            else "not_found"
        )
        item.error = result.error or "未找到"
        return item

    compatible = [c for c in result.candidates if c.compatible]
    incompatible = [c for c in result.candidates if not c.compatible]
    if spec.kind == KIND_MODEL and incompatible:
        # 型号对不上时按型号相似度排，方便手工挑最接近的；价格只对兼容候选有意义。
        incompatible.sort(
            key=lambda scored: (
                -match_confidence(item, scored.part),
                scored.part.code,
            )
        )
    ordered = compatible + incompatible

    candidates: list[Candidate] = []
    for scored in ordered[:max_candidates]:
        candidates.append(
            Candidate(
                code=scored.part.code,
                model=scored.part.model,
                package=scored.part.package,
                confidence=match_confidence(item, scored.part),
                price=scored.unit_price,
                stock=scored.part.stock,
                compatible=scored.compatible,
                spec_match=(
                    scored.score
                    if scored.compatible and scored.total_price is not None
                    else 0.0
                ),
                reason="；".join(scored.reasons),
                order_qty=scored.order_qty,
            )
        )
    item.candidates = candidates
    item.status = "ok"
    item.error = result.error
    return item


def high_confidence_choices(
    items: Iterable[BackfillItem],
) -> dict[str, str]:
    """「全选可自动匹配」用：只收性能匹配、价格可用的最佳候选。"""
    choices: dict[str, str] = {}
    for item in items:
        if item.status == "error":
            continue
        best = item.best
        if item.high_confidence and best is not None:
            choices[item.pn] = best.code
    return choices


@dataclass
class BackfillChange:
    pn: str
    old: str
    new: str


class BackfillSession:
    """本次会话内的写回记录；``undo()`` 按旧值回滚。

    只调 ``Store.set_part_lcsc``，不会碰名称、单位等其它字段。
    """

    def __init__(self, store) -> None:
        self.store = store
        self.changes: list[BackfillChange] = []

    def apply(
        self,
        selections: Mapping[str, str] | Iterable[tuple[str, str]],
    ) -> list[BackfillChange]:
        """先整体校验编号格式，再逐条写入；返回本次实际写入的记录。"""
        pairs = (
            list(selections.items())
            if isinstance(selections, Mapping)
            else list(selections)
        )
        prepared = [(pn, normalize_code(raw)) for pn, raw in pairs]

        applied: list[BackfillChange] = []
        for pn, code in prepared:
            part = self.store.part(pn)
            if part is None:
                continue
            old = str(part.get("lcsc") or "").strip()
            if old == code:
                continue
            self.store.set_part_lcsc(pn, code)
            change = BackfillChange(pn=pn, old=old, new=code)
            self.changes.append(change)
            applied.append(change)
        return applied

    def undo(self) -> int:
        """回滚本次会话的全部写入；返回恢复的行数。"""
        changes = self.changes
        self.changes = []
        for change in reversed(changes):
            self.store.set_part_lcsc(change.pn, change.old)
        return len(changes)


__all__ = [
    "BackfillChange",
    "BackfillItem",
    "BackfillSession",
    "CODE_RE",
    "Candidate",
    "HIGH_CONFIDENCE",
    "MAX_CANDIDATES",
    "find_candidates",
    "high_confidence_choices",
    "is_valid_code",
    "match_confidence",
    "normalize_code",
    "pending_items",
    "search_queries",
]
