"""焊接页导出的立创 HTML：给手机列目录、原样下载（契约 §3.12 / §3.13）。

文件落在 <数据目录>/exports —— 和 ``ui/online_page.py`` 里
``OnlinePage.export_dir = Path(store.path).parent / "exports"`` 是同一处，
也就是 WebView2 下载落地的目录。这里只读，只认 ``*.html``，不碰目录里的其它文件。
"""

from __future__ import annotations

import re
from datetime import datetime, timezone
from pathlib import Path

from . import API_VERSION
from .api_read import ApiError

EXPORTS_DIR_NAME = "exports"
HTML_SUFFIX = ".html"
# 只认这一种名字：普通字符 + .html（后缀大小写不敏感，与列表口径一致）。
# 不含 / \ : %，也就没有路径穿越的入口；即便匹配上了，调用方还要再检查
# resolve() 后是否仍在 exports 里（挡符号链接）。
NAME_RE = re.compile(r"^[A-Za-z0-9._-]+\.html$", re.IGNORECASE)
# InteractiveBOM_<板名>_<日期>.html。板名自己可能带下划线（PCB6_3），所以用贪婪匹配。
BOARD_RE = re.compile(r"^InteractiveBOM_(.+)_\d{4}-\d{2}-\d{2}\.html$")


class RangeNotSatisfiable(Exception):
    """Range 语法能解析，但要的字节不在文件里（回 416 + Content-Range: bytes */size）。"""


def exports_dir(backend) -> Path:
    """导出目录：MobileApp 的 root 就是数据库目录（见 MobileApp.__init__）。"""
    return Path(backend.root) / EXPORTS_DIR_NAME


def list_exports(backend) -> dict:
    """``GET /api/weld/exports``：只列 *.html，按 mtime 倒序。

    目录不存在就返回空列表 —— 手机端据此显示「电脑上还没有导出」，不是错误。
    """
    directory = exports_dir(backend)
    try:
        entries = list(directory.iterdir())
    except OSError:
        entries = []

    items: list[tuple[float, dict]] = []
    for entry in entries:
        if entry.suffix.lower() != HTML_SUFFIX:
            continue
        try:
            if not entry.is_file():
                continue
            stat = entry.stat()
        except OSError:
            continue
        items.append(
            (
                stat.st_mtime,
                {
                    "name": entry.name,
                    "size": int(stat.st_size),
                    "mtime": _utc(stat.st_mtime),
                    "board": board_of(entry.name),
                    "url": f"/api/weld/exports/{entry.name}",
                },
            )
        )

    # 同一秒写入的两个文件也有稳定顺序：mtime 相同时按名字倒序。
    items.sort(key=lambda pair: (pair[0], pair[1]["name"]), reverse=True)
    rows = [row for _mtime, row in items]
    payload = {"api": API_VERSION, "items": rows, "count": len(rows)}
    # 1.1.2 的安卓客户端读的是 exports[]（只用 name/size）；保留这个别名，
    # 免得手机端为字段名再发一版。以 items 为准，见契约 §3.12。
    payload["exports"] = rows
    return payload


def board_of(name: str) -> str:
    """从文件名取板名；不是 InteractiveBOM_<板名>_<日期>.html 就返回空串。"""
    match = BOARD_RE.match(name)
    return match.group(1) if match else ""


def export_path(backend, name: str) -> Path:
    """把请求里的 name 变成一个确实可读的文件路径；任何可疑情况都回 404。"""
    if not NAME_RE.match(name or ""):
        raise ApiError(404, "not_found", "导出文件不存在")
    directory = exports_dir(backend).resolve()
    path = (directory / name).resolve()
    # resolve() 之后再确认一次：name 里有 ..、或者是个指向外部的符号链接，都挡在这里。
    if path.parent != directory or not path.is_file():
        raise ApiError(404, "not_found", "导出文件不存在")
    return path


def parse_range(header: str, size: int) -> tuple[int, int] | None:
    """解析单段 Range，返回闭区间 (start, end)。

    - 返回 ``None``：没有 Range，或语法不是单段 ``bytes=`` —— 按整份回 200。
    - 抛 :class:`RangeNotSatisfiable`：语法对但要的字节不在文件里 —— 回 416。
    """
    text = (header or "").strip()
    if not text.lower().startswith("bytes="):
        return None
    spec = text[len("bytes="):].strip()
    # 多段 Range 不实现：按整份回，客户端也能拿到正确内容（RFC 7233 允许忽略）。
    if "," in spec or "-" not in spec:
        return None
    first, _sep, last = spec.partition("-")
    first, last = first.strip(), last.strip()
    if not first and not last:
        return None
    try:
        if not first:
            # bytes=-N：最后 N 字节
            suffix = int(last)
            if suffix <= 0:
                raise RangeNotSatisfiable
            start, end = max(0, size - suffix), size - 1
        else:
            start = int(first)
            end = int(last) if last else size - 1
    except ValueError:
        return None
    if start >= size or end < start:
        raise RangeNotSatisfiable
    return start, min(end, size - 1)


def _utc(mtime: float) -> str:
    """mtime → ISO8601 UTC 秒精度 Z 结尾（与 api_read.utc_now 同一格式）。"""
    return (
        datetime.fromtimestamp(mtime, timezone.utc)
        .replace(microsecond=0)
        .isoformat()
        .replace("+00:00", "Z")
    )
