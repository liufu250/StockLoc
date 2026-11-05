"""变动记录聚合：把逐格库存变动合成「一次」操作（纯逻辑，不依赖数据库/界面）。

输入是 ``Store.stock_log()`` 形状的 dict 行（字段见 ``store.SCHEMA`` 里的
``stock_log`` 表），也接受带新字段的行：

- ``batch_id`` / ``batch``：显式批次。现有表只有 ``batch``（uuid 字符串），
  新数据可以写 ``batch_id``；两者都没有时才按时间窗自动聚合。
- ``board`` / ``box``：所在板子。现有表用 ``box``。
- ``source`` / ``action`` / ``device``：变动来源。现有表没有 ``source``，
  退回 ``action``（例如「焊接」）。
- ``refs`` / ``ref`` / ``designator`` / ``label``：位号。现有表用 ``label``
  （格位号），新版数据可以直接给 ``refs``。

同一批里所有行仍保持原样放在 ``Batch.items`` 中，调用方可以继续取
``pn``、``old_qty``、``new_qty`` 等字段。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

GROUP_GAP = 5.0  # 秒：没有显式批次时，同板同来源相邻记录的最大间隔


@dataclass
class Batch:
    key: str
    board: str
    started_at: str
    count: int
    net_delta: float
    items: list[dict] = field(default_factory=list)


@dataclass
class _Entry:
    row: dict
    order: int
    ts: datetime | None
    ts_text: str
    batch_id: str
    board: str
    source: str
    delta: float


def _text(value: Any) -> str:
    return "" if value is None else str(value).strip()


def _parse_ts(value: Any) -> datetime | None:
    if isinstance(value, datetime):
        return value
    text = _text(value)
    if not text:
        return None
    try:
        return datetime.fromisoformat(text)
    except ValueError:
        return None


def _batch_id(row: dict) -> str:
    raw = row.get("batch_id")
    if raw is not None and _text(raw) not in ("", "0"):
        return _text(raw)
    raw = row.get("batch")
    return "" if raw is None or _text(raw) == "" else _text(raw)


def _board(row: dict) -> str:
    return _text(row.get("board") or row.get("box"))


def _source(row: dict) -> str:
    """分组用的来源：source > action > device。"""
    return _text(row.get("source") or row.get("action") or row.get("device"))


def _action(row: dict) -> str:
    """摘要里的动作名：action 优先，其次 source。"""
    return _text(row.get("action") or row.get("source"))


def _delta(row: dict) -> float:
    old = row.get("old_qty")
    new = row.get("new_qty")
    if old is not None or new is not None:
        if old is None:
            return float(new or 0)
        if new is None:
            return -float(old or 0)
        return float(new) - float(old)
    if row.get("net_delta") is not None:
        return float(row["net_delta"])
    if row.get("delta") is not None:
        return float(row["delta"])
    return 0.0


def _row_refs(row: dict) -> list[str]:
    refs: list[str] = []
    for key in ("refs", "ref", "designator"):
        value = row.get(key)
        if value is None:
            continue
        if isinstance(value, str):
            parts = value.replace("，", ",").split(",")
        else:
            parts = [str(part) for part in value]
        refs.extend(part.strip() for part in parts if part.strip())
    if not refs:
        label = _text(row.get("label"))
        if label:
            refs.append(label)
    return refs


def _entry(row: dict, order: int) -> _Entry:
    raw_ts = _text(row.get("ts"))
    ts = _parse_ts(raw_ts)
    return _Entry(
        row=dict(row),
        order=order,
        ts=ts,
        ts_text=raw_ts,
        batch_id=_batch_id(row),
        board=_board(row),
        source=_source(row),
        delta=_delta(row),
    )


def _started_text(entries: list[_Entry]) -> str:
    for entry in entries:
        if entry.ts_text:
            return entry.ts_text
    return ""


def _make_batch(key: str, entries: list[_Entry]) -> Batch:
    entries = sorted(
        entries,
        key=lambda e: (e.ts is None, e.ts or datetime.min, e.order),
    )
    board = next((e.board for e in entries if e.board), "")
    return Batch(
        key=key,
        board=board,
        started_at=_started_text(entries),
        count=len(entries),
        net_delta=sum(e.delta for e in entries),
        items=[e.row for e in entries],
    )


def _group_explicit(entries: list[_Entry]) -> list[Batch]:
    groups: dict[str, list[_Entry]] = {}
    for entry in entries:
        groups.setdefault(entry.batch_id, []).append(entry)
    return [_make_batch(batch_id, group) for batch_id, group in groups.items()]


def _group_auto(entries: list[_Entry]) -> list[Batch]:
    """同板 + 同来源，且相邻两条间隔 ≤ GROUP_GAP 秒。"""
    ordered = sorted(entries, key=lambda e: (e.ts is None, e.ts or datetime.min, e.order))
    groups: list[list[_Entry]] = []
    last_of_stream: dict[tuple[str, str], int] = {}
    for entry in ordered:
        stream = (entry.board, entry.source)
        index = last_of_stream.get(stream)
        if index is not None:
            last = groups[index][-1]
            if (
                entry.ts is not None
                and last.ts is not None
                and (entry.ts - last.ts).total_seconds() <= GROUP_GAP
            ):
                groups[index].append(entry)
                continue
        groups.append([entry])
        last_of_stream[stream] = len(groups) - 1

    batches: list[Batch] = []
    for group in groups:
        first = min(group, key=lambda e: (e.ts is None, e.ts or datetime.min, e.order))
        key = f"auto:{first.board}:{first.source}:{first.ts_text}"
        batches.append(_make_batch(key, group))
    return batches


def group_history(rows: list[dict]) -> list[Batch]:
    """按批次（优先）或时间窗聚合变动记录，返回按开始时间倒序的批次。"""
    entries = [_entry(row, i) for i, row in enumerate(rows or [])]
    explicit = [e for e in entries if e.batch_id]
    auto = [e for e in entries if not e.batch_id]

    batches = _group_explicit(explicit) + _group_auto(auto)
    batches.sort(
        key=lambda b: (_parse_ts(b.started_at) is None, _parse_ts(b.started_at) or datetime.min),
        reverse=True,
    )
    return batches


def _fmt_number(value: float) -> str:
    value = float(value or 0)
    if abs(value - round(value)) < 1e-9:
        return str(int(round(value)))
    return f"{value:.3f}".rstrip("0").rstrip(".")


def _signed_qty(value: float) -> str:
    value = float(value or 0)
    if abs(value) < 1e-9:
        return "±0"
    sign = "+" if value > 0 else "−"
    return sign + _fmt_number(abs(value))


def _minute_text(value: Any) -> str:
    ts = _parse_ts(value)
    if ts is not None:
        return ts.strftime("%Y-%m-%d %H:%M")
    text = _text(value)
    return text[:16].replace("T", " ") if text else "—"


def summarize(batch: Batch) -> str:
    """一行摘要：``PCB1 · 一次焊接 12 处 · 2026-11-05 14:20 · −27 个``。"""
    action = next((a for a in (_action(item) for item in batch.items) if a), "")
    if action and not action.startswith("一次"):
        action = "一次" + action
    if not action:
        action = "一次变动"
    board = batch.board or "—"
    return (
        f"{board} · {action} {batch.count} 处 · "
        f"{_minute_text(batch.started_at)} · {_signed_qty(batch.net_delta)} 个"
    )


def batch_refs(batch: Batch) -> list[str]:
    """批次里出现过的全部位号（去重，保持出现顺序），供搜索命中。"""
    refs: list[str] = []
    seen: set[str] = set()
    for item in batch.items:
        for ref in _row_refs(item):
            if ref not in seen:
                seen.add(ref)
                refs.append(ref)
    return refs
