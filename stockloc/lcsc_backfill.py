"""库存批量补 LCSC 编号：匹配、写回与整批撤销。

只做纯逻辑，不弹窗、不打日志：UI 在 ``ui/lcsc_backfill_dialog.py``。
查询走 :class:`stockloc.jlc.JlcLookup` 的公开 ``get()``（自带缓存、
1 次/秒全局限速和失败重试 1 次），本模块不另造请求层。
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from difflib import SequenceMatcher
from typing import Iterable, Mapping

from .jlc import JlcLookup, JlcPart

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
    """一个立创候选；``confidence`` 是相对本行零件的匹配度。"""

    code: str
    model: str = ""
    package: str = ""
    confidence: float = 0.0

    @property
    def label(self) -> str:
        bits = [self.code]
        if self.model:
            bits.append(self.model)
        if self.package:
            bits.append(self.package)
        bits.append(f"{self.confidence:.0%}")
        return " · ".join(bits)


@dataclass
class BackfillItem:
    """一行待补编号的零件，以及它的候选。"""

    pn: str
    name: str = ""
    spec: str = ""
    candidates: list[Candidate] = field(default_factory=list)
    status: str = "pending"  # pending / ok / not_found / error
    error: str = ""

    @property
    def best(self) -> Candidate | None:
        return self.candidates[0] if self.candidates else None

    @property
    def high_confidence(self) -> bool:
        best = self.best
        return best is not None and best.confidence >= HIGH_CONFIDENCE


def pending_items(store) -> list[BackfillItem]:
    """库存里 ``parts.lcsc`` 为空的零件。"""
    return [
        BackfillItem(
            pn=str(part.get("pn") or "").strip(),
            name=str(part.get("name") or "").strip(),
            spec=str(part.get("spec") or "").strip(),
        )
        for part in store.parts()
        if not str(part.get("lcsc") or "").strip()
    ]


def search_queries(item: BackfillItem) -> list[str]:
    """最多 3 个关键词，按可信度从高到低；同一关键词只查一次。"""
    pn = item.pn.strip()
    spec = item.spec.strip()
    queries: list[str] = []
    if pn:
        queries.append(pn)
    if pn and spec:
        queries.append(f"{pn} {spec.split()[0]}")
    if not pn:
        fallback = " ".join(text for text in (item.name, spec) if text).strip()
        if fallback:
            queries.append(fallback)
    seen: set[str] = set()
    unique: list[str] = []
    for query in queries:
        key = query.lower()
        if key in seen:
            continue
        seen.add(key)
        unique.append(query)
    return unique[:MAX_CANDIDATES]


def find_candidates(
    item: BackfillItem,
    lookup: JlcLookup,
    *,
    max_candidates: int = MAX_CANDIDATES,
) -> BackfillItem:
    """用现有 ``JlcLookup.get()`` 逐关键词找候选，最多 ``max_candidates`` 个。

    ``JlcLookup`` 自己会失败重试 1 次；这里只负责记录错误并跳过。
    找到高置信度（≥0.9）候选就提前停，避免多打无谓的请求。
    """
    item.candidates = []
    item.error = ""
    item.status = "pending"

    found: dict[str, Candidate] = {}
    errors: list[str] = []
    for query in search_queries(item):
        part = lookup.get(query)
        if part is None:
            reason = lookup.last_error or "查询失败"
            errors.append(reason)
            continue
        confidence = match_confidence(item, part)
        old = found.get(part.code)
        candidate = Candidate(
            code=part.code,
            model=part.model,
            package=part.package,
            confidence=confidence,
        )
        if old is None or candidate.confidence > old.confidence:
            found[part.code] = candidate
        best = max(found.values(), key=lambda c: c.confidence)
        if len(found) >= max_candidates or best.confidence >= HIGH_CONFIDENCE:
            break

    if not found:
        # 网络/HTTP/JSON 失败与「搜到了但都不是有效元件」分开提示。
        item.status = (
            "error"
            if any("请求失败" in reason for reason in errors)
            else "not_found"
        )
        item.error = errors[-1] if errors else "未找到"
        return item

    item.candidates = sorted(
        found.values(), key=lambda c: (-c.confidence, c.code)
    )[:max_candidates]
    item.status = "ok"
    return item


def high_confidence_choices(
    items: Iterable[BackfillItem],
) -> dict[str, str]:
    """「全选高置信度」用：只收最佳候选 ≥0.9 且没有错误的行。"""
    choices: dict[str, str] = {}
    for item in items:
        if item.status == "error":
            continue
        best = item.best
        if best is not None and best.confidence >= HIGH_CONFIDENCE:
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
