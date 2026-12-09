"""把离线立创 Html 和板子档案对上号：靠「位号 + 板形」，不靠文件名。

档案名是用户起的（`温度计`），导出的 Html 却是立创自己命名的
（`InteractiveBOM_PCB1_2026-11-13.html`）；只按同名去找，就永远找不到那块板
的真 3D，只能退回板图。

光比位号还不够：`C1`、`R1` 这种名字哪块板上都有，两块不同的板也能「几乎全
覆盖」。所以再核对一遍形状 —— 元件包围盒的长宽比要和板框（Gerber 量出来的
宽高）对得上（允许转 90°）。差太远的直接不算：宁可画光板，也不能把别人的
板当成你的板装上去。
"""

from __future__ import annotations

import re
from pathlib import Path

# Html 里的位号被转义了好几层（``\\"des\\":\\"U4\\"``），两种写法都认
_DES = re.compile(r'des\\*"\s*:\s*\\*"([^"\\]+)\\*"')
_DESIGNATOR = re.compile(r'designator\\*"\s*:\s*\\*"([^"\\]+)\\*"')
# 位号的样子：字母打头 + 数字（C1 / R10 / U4 / SW1 / TP2）；`+5V`、`BOOT` 不要
_REF = re.compile(r"^[A-Z]{1,3}\d{1,4}$")

# 覆盖率到这个数才算这块板的 3D（一块板缺了几颗不贴的元件也不至于掉下去）
MIN_COVERAGE = 0.6
# 位号太少（只有两三颗）时覆盖率没意义，宁可不认
MIN_REFS = 5
# 长宽比差多少倍之内还算同一块板（允许转 90° 后仍有偏差）
MAX_ASPECT_RATIO = 1.8


def refs_in_html(path) -> set[str]:
    """离线 Html 里出现的位号（只认像位号的那些）。"""
    return refs_in_text(_read(Path(str(path))))


def refs_in_text(text: str) -> set[str]:
    """按文本抓位号（已经读进内存时用，免得同一份文件读两遍）。"""
    refs: set[str] = set()
    for pattern in (_DES, _DESIGNATOR):
        for match in pattern.finditer(text):
            value = match.group(1).strip().upper()
            if _REF.match(value):
                refs.add(value)
    return refs


def coverage(board_refs, html_refs) -> float:
    """这块板的位号有多大比例在这份 Html 里。"""
    board = {str(ref).upper() for ref in board_refs or () if ref}
    if not board:
        return 0.0
    return len(board & {str(ref).upper() for ref in html_refs or ()}) / len(board)


def find(
    board_refs,
    folders,
    *,
    exclude=(),
    min_coverage: float = MIN_COVERAGE,
    board_size: tuple[float, float] | None = None,
    max_aspect: float = MAX_ASPECT_RATIO,
    shape_guard: bool = True,
) -> tuple[Path, float] | None:
    """在 ``folders`` 里找最像这块板的那个 Html；返回 (路径, 覆盖率)。

    给了 ``board_size``（板框的宽高，毫米）并且 ``shape_guard=True`` 时还核对
    形状：元件包围盒的长宽比和板子的长宽比对不上（差超过 ``max_aspect`` 倍）
    的候选直接跳过。

    同样的覆盖率下选「多出来的位号最少」的那份：同一天导的两版，新那版不会
    因为多几颗测试点就把老的那版挤掉。
    """
    best = _scan(
        board_refs,
        folders,
        exclude=exclude,
        min_coverage=min_coverage,
        board_size=board_size if shape_guard else None,
        max_aspect=max_aspect,
    )
    return best


def letters_match(board_refs, html_refs) -> bool:
    """位号前缀集合像不像（C/R/U/L… 的种类和大致比例）。

    拼板 / 相近的两块板位号都很像，但元件种类比例差别明显；拿它当第二道闸，
    比单看覆盖率稳。差异超过 40% 就当不是同一块板。
    """
    board = {str(ref).upper() for ref in board_refs or () if ref}
    other = {str(ref).upper() for ref in html_refs or () if ref}
    if not board or not other:
        return False
    board_kinds = {ref[:1] for ref in board}
    other_kinds = {ref[:1] for ref in other}
    if len(board_kinds & other_kinds) / max(len(board_kinds | other_kinds), 1) < 0.6:
        return False
    counts_board = _kinds(board)
    counts_other = _kinds(other)
    for kind, count in counts_board.items():
        other_count = counts_other.get(kind, 0)
        if other_count == 0:
            continue
        ratio = max(count, other_count) / min(count, other_count)
        if ratio > 1.4:
            return False
    return True


def _kinds(refs: set[str]) -> dict[str, int]:
    out: dict[str, int] = {}
    for ref in refs:
        kind = ref[:1]
        out[kind] = out.get(kind, 0) + 1
    return out


def _scan(
    board_refs,
    folders,
    *,
    exclude=(),
    min_coverage: float,
    board_size: tuple[float, float] | None,
    max_aspect: float,
) -> tuple[Path, float] | None:
    board = {str(ref).upper() for ref in board_refs or () if ref}
    if len(board) < MIN_REFS:
        return None
    skip = {str(Path(str(item)).resolve()).lower() for item in exclude or []}
    best: tuple[float, int, Path] | None = None
    for folder in folders:
        base = Path(str(folder))
        if not base.is_dir():
            continue
        for file in sorted(base.glob("*.htm*")):
            if not file.is_file():
                continue
            if str(file.resolve()).lower() in skip:
                continue
            text = _read(file)
            if not text:
                continue
            html_refs = refs_in_text(text)
            if not html_refs:
                continue
            score = coverage(board, html_refs)
            if score < min_coverage:
                continue
            if board_size is not None:
                span = span_of(file)
                if span is not None and not plausible(span, board_size, max_aspect):
                    continue
            extra = len(html_refs - board)
            if best is None or (score, -extra) > (best[0], -best[1]):
                best = (score, extra, file)
    if best is None:
        return None
    return best[2], best[0]


def span_of(path) -> tuple[float, float] | None:
    """一份 Html 里元件的包围盒宽高（毫米）；读不出来就是 ``None``。"""
    from . import html_model

    model = html_model.parse_file(path)
    if model is None or not model.components:
        return None
    xs = [item.x for item in model.components]
    ys = [item.y for item in model.components]
    return (max(xs) - min(xs), max(ys) - min(ys))


def plausible(
    span: tuple[float, float], board_size: tuple[float, float], limit: float
) -> bool:
    """元件包围盒的长宽比和板子对得上吗（允许转 90°）。"""
    width, height = board_size
    part_w, part_h = span
    if width <= 0 or height <= 0 or part_w <= 0 or part_h <= 0:
        return True
    board_aspect = max(width, height) / min(width, height)
    part_aspect = max(part_w, part_h) / min(part_w, part_h)
    ratio = max(board_aspect, part_aspect) / min(board_aspect, part_aspect)
    return ratio <= limit


def _read(path: Path) -> str:
    try:
        return path.read_text(encoding="utf-8", errors="ignore")
    except OSError:
        return ""


def candidates(store) -> list[Path]:
    """可能放着离线 Html 的目录（库目录下的 exports / board_html）。"""
    home = Path(store.path).parent
    return [home / "exports", home / "board_html"]
