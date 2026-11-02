"""库位图性能基准：不开窗口，直接把 MapPage / SlotGrid 画进 QImage。

用法（项目根目录）：
    py tools/bench_map.py
    py tools/bench_map.py --db data/stock.db --frames 12 --json out.json

基准库是 data/stock.db 的临时副本；脚本只往里加几个 bench_* 盒子，
不会改原库。盒子尺寸默认 7x8 / 14x8 / 28x8，全部格子填上料号。
测的是：
    open         新建 MapPage + 切到目标盒 + 首帧
    switch       已打开的页面切到目标盒 + 一帧
    zoom         连续滚轮缩放，交互中的单帧
    zoom_settle  停手后重画高清的一次
    pan          中键平移，交互中的单帧
    hover        同一缩放下移动悬停格并重绘，单帧
"""

from __future__ import annotations

import argparse
import json
import os
import shutil
import statistics
import sys
import tempfile
import time
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from PySide6.QtCore import QElapsedTimer, QPointF  # noqa: E402
from PySide6.QtGui import QImage  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

from stockloc.store import Store  # noqa: E402
from stockloc.ui.map_page import MapPage  # noqa: E402
from stockloc.ui.slotgrid import SlotGrid  # noqa: E402

SIZES = ("7x8", "14x8", "28x8")
PN = "RC0402FR-0710KL"
_app = QApplication.instance() or QApplication([])

_paint_orig = SlotGrid.paintEvent


def _counted_paint(self, event) -> None:
    self.bench_paints = getattr(self, "bench_paints", 0) + 1
    _paint_orig(self, event)


SlotGrid.paintEvent = _counted_paint


def _make_db(src: Path, workdir: Path) -> tuple[Store, dict[str, int]]:
    db = workdir / "bench_stock.db"
    if src.is_file():
        shutil.copy2(src, db)
    store = Store(db)
    ids: dict[str, int] = {}
    for size in SIZES:
        rows, cols = (int(v) for v in size.split("x"))
        name = f"bench_{size}"
        existing = next((b.id for b in store.boxes() if b.name == name), None)
        if existing is None:
            existing = store.add_box(name, rows, cols, cell_w=25.0, cell_h=22.0)
        ids[size] = existing
        if not store.slots(existing):
            for r in range(rows):
                for c in range(cols):
                    store.set_slot(existing, r, c, f"{PN}-{r:02d}{c:02d}", 100 + r + c)
    return store, ids


def _timer_ms(fn) -> float:
    timer = QElapsedTimer()
    timer.start()
    fn()
    return timer.nsecsElapsed() / 1e6


def _render(widget, image: QImage) -> None:
    image.fill(0)
    widget.render(image)


def _snapshot(grid) -> None:
    """旧版本没有快照接口，直接当 no-op，基准仍然量全量重绘。"""
    capture = getattr(grid, "_capture_snapshot", None)
    if capture is not None:
        capture()


def _end(grid) -> None:
    end = getattr(grid, "_end_interactive", None)
    if end is not None:
        end()


def _median(values: list[float]) -> float:
    return round(statistics.median(values), 2) if values else 0.0


def _measure_page(store: Store, ids: dict[str, int], frames: int) -> dict:
    out: dict[str, dict[str, float]] = {}

    # 首次打开：每个尺寸都新建一次页面（含默认盒子加载，接近真实点开库位图）
    for size in SIZES:
        image = QImage(1400, 900, QImage.Format_ARGB32_Premultiplied)
        times: list[float] = []
        for _ in range(2):
            box_id = ids[size]
            page = MapPage(store)
            page.resize(1400, 900)
            page.layout().activate()
            ms = _timer_ms(lambda: page.refresh(select_id=box_id))
            ms += _timer_ms(lambda: _render(page.grid, image))
            times.append(ms)
            page.deleteLater()
        out.setdefault(size, {})["open"] = _median(times)

    # 后面的测量共用一个页面
    page = MapPage(store)
    page.resize(1400, 900)
    page.layout().activate()
    grid = page.grid
    image = QImage(1400, 900, QImage.Format_ARGB32_Premultiplied)

    for size in SIZES:
        box_id = ids[size]
        switch_times: list[float] = []
        for _ in range(max(3, frames)):
            # 先切到旁边盒子，再切回目标，保证每次都走 _load
            other = ids["7x8"] if size != "7x8" else ids["28x8"]
            page.refresh(select_id=other)
            _render(grid, image)

            def switch() -> None:
                page.refresh(select_id=box_id)
                _render(grid, image)

            switch_times.append(_timer_ms(switch))
        out[size]["switch"] = _median(switch_times)

        page.refresh(select_id=box_id)
        _render(page, image)

        # 缩放：连续滚轮，交互中只贴快照；停手后再算一次高清落定
        grid.reset_zoom()
        _render(grid, image)
        _snapshot(grid)
        grid._interactive = "zoom"
        zoom_times: list[float] = []
        for i in range(frames):
            zoom = 1.0 + 0.15 * (1 + i % 8)
            grid._zoom = zoom
            grid._pan = QPointF((i % 3 - 1) * 30, (i % 5 - 2) * 20)
            zoom_times.append(_timer_ms(lambda: _render(grid, image)))
        settle = _timer_ms(lambda: (_end(grid), _render(grid, image)))
        out[size]["zoom"] = _median(zoom_times)
        out[size]["zoom_settle"] = settle

        # 平移：缩放固定为 2，只改 pan；交互中用快照，松手重绘高清
        grid._zoom = 2.0
        grid._pan = QPointF()
        _end(grid)
        _render(grid, image)
        _snapshot(grid)
        grid._interactive = "pan"
        pan_times: list[float] = []
        for i in range(frames):
            grid._pan = QPointF((i % 7 - 3) * 25, (i % 5 - 2) * 20)
            pan_times.append(_timer_ms(lambda: _render(grid, image)))
        pan_settle = _timer_ms(lambda: (_end(grid), _render(grid, image)))
        out[size]["pan"] = _median(pan_times)
        out[size]["pan_settle"] = pan_settle

        # 悬停：回到 1:1，每次换一个格子重绘
        grid.reset_zoom()
        _render(grid, image)
        rows, cols = (int(v) for v in size.split("x"))
        hover_times: list[float] = []
        for i in range(frames * 4):
            grid._hover = ((i * 3) % rows, (i * 5) % cols)
            hover_times.append(_timer_ms(lambda: _render(grid, image)))
        out[size]["hover"] = _median(hover_times)

    paints = getattr(grid, "bench_paints", 0)
    out["_paints"] = paints  # type: ignore[assignment]
    page.deleteLater()
    return out


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--db", default="data/stock.db", help="原库路径（会被复制）")
    ap.add_argument("--frames", type=int, default=10)
    ap.add_argument("--json", default="", help="把结果写到这个 JSON 文件")
    args = ap.parse_args()

    src = Path(args.db)
    with tempfile.TemporaryDirectory(prefix="stockloc-bench-") as tmp:
        t0 = time.perf_counter()
        store, ids = _make_db(src, Path(tmp))
        setup_ms = (time.perf_counter() - t0) * 1000
        result = _measure_page(store, ids, max(3, args.frames))
        store.conn.close()

    print(f"库: {src if src.is_file() else '(没有原库，用空库)'}  准备: {setup_ms:.0f} ms")
    head = f"{'盒子':<8}" + "".join(
        f"{k:>10}" for k in ("首次打开", "切换", "缩放帧", "落定", "平移帧", "悬停帧")
    )
    print(head)
    for size in SIZES:
        row = result[size]
        print(
            f"{size:<10}"
            + "".join(
                f"{row[k]:>10.2f}"
                for k in ("open", "switch", "zoom", "zoom_settle", "pan", "hover")
            )
        )
    print(f"paintEvent 总计: {result['_paints']} 次")
    if args.json:
        payload = {s: {k: v for k, v in result[s].items()} for s in SIZES}
        Path(args.json).write_text(
            json.dumps({"setup_ms": setup_ms, "result": payload}, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
        print(f"已写入 {args.json}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
