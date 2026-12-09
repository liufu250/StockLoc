"""板子档案的附件：立创离线 Html、BOM、制版文件、坐标文件。

一份板子除了 BOM 行和一张板图，还可能要带着这四样文件：能画出真 3D 的
离线 Html、BOM 原表、嘉立创下单的 Gerber 包、贴片机坐标文件。它们都能
单独上传 / 替换 / 删掉，互不牵连。

内容按 sha1 存在 ``bom_board_images``（内容寻址表，和板图共用），跨设备
走 WebDAV 的 ``board-images`` 通道；``bom_boards.files_json`` 里只记
``角色 → {sha1, name, bytes, added}``，所以 op 依然很小。

路径是本机的，别人机器上没有，所以用的时候现写到 ``data/board_files``
（``materialize``），换台电脑从云上补下来也一样能开到。
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

HTML = "html"
BOM = "bom"
FAB = "fab"
CPL = "cpl"

ROLES = (HTML, BOM, FAB, CPL)


@dataclass(frozen=True)
class Role:
    key: str
    label: str
    short: str
    tip: str
    suffixes: tuple[str, ...]


_ROLE_INFO = {
    HTML: Role(
        HTML,
        "立创离线焊接助手 Html",
        "3D版图",
        "立创 EDA「工具 → 焊接辅助工具 → 导出 → 离线 Html」的那份文件；"
        "有它才有能转到看的真 3D。",
        (".html", ".htm"),
    ),
    BOM: Role(
        BOM,
        "BOM 表",
        "BOM",
        "父件/子件/用量，或者立创导出的 BOM 表（CSV / Excel）。"
        "传上来会按它重建这份档案的清单。",
        (".csv", ".xlsx", ".xlsm", ".txt", ".tsv"),
    ),
    FAB: Role(
        FAB,
        "制版文件（Gerber 包）",
        "制版",
        "嘉立创下单导出的 Gerber 压缩包（或解压后的目录）。"
        "只有它也能画光板 3D：板框、铜箔、丝印、钻孔。",
        (".zip", ".gbr", ".rar", ".7z"),
    ),
    CPL: Role(
        CPL,
        "坐标文件（贴片机 CPL）",
        "坐标",
        "贴片机 / 立创导出的坐标文件（PickAndPlace、CPL、坐标 CSV），"
        "用来知道哪些位号交给机贴。",
        (".csv", ".txt", ".xlsx", ".xlsm", ".cpl", ".pos"),
    ),
}

# 同一个后缀在不同角色里都合法（.csv 既是 BOM 也可能是坐标）：
# 判角色时先看文件名里的关键词，再看后缀，最后按对话框给的默认角色。
_NAME_HINTS = (
    (("position", "pick", "place", "cpl", "坐标", "贴片", "mount"), CPL),
    (("gerber", "制版", "光绘", "板框", "fab", "gbrjob"), FAB),
    (("bom", "物料", "清单", "元件表", "用料"), BOM),
    (("interactive", "焊接", "weld", "html", "离线"), HTML),
)


def info(role: str) -> Role:
    return _ROLE_INFO.get(str(role or ""), _ROLE_INFO[HTML])


def label(role: str) -> str:
    return info(role).label


def short(role: str) -> str:
    return info(role).short


def guess_role(name: str, default: str = "") -> str:
    """按文件名判断这是哪一类文件；拿不准就用调用方给的默认角色。"""
    text = str(name or "").strip().lower()
    suffix = Path(text).suffix
    # 后缀最不含糊的先判：Html 里也可能带「BOM」字样（InteractiveBOM_…）
    if suffix in (".html", ".htm"):
        return HTML
    if suffix in (".zip", ".rar", ".7z"):
        return FAB
    for keywords, role in _NAME_HINTS:
        if any(keyword in text for keyword in keywords):
            return role
    if suffix in (".xlsx", ".xlsm"):
        return BOM if default != CPL else CPL
    if suffix in (".csv", ".tsv", ".txt"):
        if default in (BOM, CPL):
            return default
        return CPL if any(k in text for k in ("position", "place", "cpl")) else BOM
    if suffix in (".gbr", ".gtl", ".gbl", ".gko", ".drl"):
        return FAB
    return default


def accepts(role: str, name: str) -> bool:
    """对话框的过滤器用：这个角色认不认这个后缀（zip 里可以是任何层）。"""
    if role == FAB:
        return True
    return Path(str(name or "")).suffix.lower() in info(role).suffixes


def filters(role: str) -> str:
    """文件对话框的过滤器字符串。"""
    item = info(role)
    patterns = " ".join(f"*{suffix}" for suffix in item.suffixes)
    if role == FAB:
        patterns = f"*.zip *.gbr *.rar *.7z {patterns}"
    return f"{item.label} ({patterns});;所有文件 (*)"


def clean_name(name: str, role: str, fallback: str = "") -> str:
    """存进档案的文件名：去掉路径和非法字符，保证带一个像样的后缀。"""
    text = str(name or "").replace("\\", "/").rsplit("/", 1)[-1].strip()
    text = "".join(ch for ch in text if ch not in '<>*?"|').strip(" .")
    if not text:
        text = fallback or f"{short(role)}.bin"
    if len(text) > 120:
        suffix = Path(text).suffix
        text = text[: 120 - len(suffix)] + suffix
    return text


def materialize(store, board, role: str) -> Path | None:
    """把附件写到本机磁盘（WebView / 解析器要的是文件），返回路径。

    写一次就复用：内容没变（sha1 相同）时直接返回已有的那份。
    """
    found = store.bom_board_file(board.id, role)
    if found is None:
        return None
    name, data, sha1 = found
    uid = str(getattr(board, "uid", "") or "") or f"id{board.id}"
    folder = Path(store.path).parent / "board_files" / f"{uid}-{role}"
    target = folder / clean_name(name, role)
    try:
        if target.is_file():
            # 同名同大小就是上次写的那份（sha1 已不同时下面会覆盖掉）
            if _sha1_of(target) == sha1:
                return target
        folder.mkdir(parents=True, exist_ok=True)
        tmp = target.with_name(target.name + f".{sha1[:8]}.tmp")
        tmp.write_bytes(data)
        tmp.replace(target)
    except OSError:
        return None
    return target


def html_of(store, board) -> Path | None:
    """这块板的立创离线 Html 在哪（本机路径），没有返回 None。

    这份文件走的是自己的通道（按板子 uid 存在 ``<库>/board-html/<uid>.html``），
    不进上面那张附件表：一块板十几 MB，存两份没必要。记录在
    ``weld_html.json``（本机路径 + uid），换机器时由同步通道补下来。
    """
    from .weld_html import HtmlSourceStore, html_path

    sources = HtmlSourceStore(html_path(store.path))
    sources.reload()
    uid = str(getattr(board, "uid", "") or "")
    if uid:
        found = sources.find_by_uid(uid)
        if found is not None:
            return found[1]
    prefix = source_prefix(board)
    if prefix:
        found = sources.find(prefix, uid)
        if found is not None:
            return found[1]
    return None


def save_html(store, board, source_name: str, data: bytes) -> Path | None:
    """把一份离线 Html 收进板子档案（``<库>/board_html/<板子 uid>.html``）。

    板子库弹窗的「上传 Html」和首页把文件拖到板子上都走这一条：文件写到按 uid
    命名的位置（同步按 uid 补），再把路径记进 ``weld_html.json``。
    """
    from .weld_html import HtmlSourceStore, html_path

    if not data:
        return None
    uid = str(getattr(board, "uid", "") or "") or f"id{board.id}"
    target = Path(store.path).parent / "board_html" / f"{uid}.html"
    try:
        target.parent.mkdir(parents=True, exist_ok=True)
        tmp = target.with_name(target.name + ".tmp")
        tmp.write_bytes(data)
        tmp.replace(target)
    except OSError:
        return None
    if not set_html(store, board, target):
        return None
    html_store = HtmlSourceStore(html_path(store.path))
    if board.uid:
        html_store.set_file(board.uid, str(target))
    return target


def set_html(store, board, path) -> bool:
    """记下这块板的 Html（上传 / 替换时用），返回记录成功与否。"""
    from .weld_html import HtmlSourceStore, html_path

    uid = str(getattr(board, "uid", "") or "")
    target = Path(str(path))
    if not target.is_file():
        return False
    sources = HtmlSourceStore(html_path(store.path))
    if uid:
        sources.set_file(uid, str(target))
        return True
    prefix = source_prefix(board)
    if not prefix:
        return False
    # 老档案：没有 uid 但有标识前缀，直接按前缀记（页面读到 BOM 后会补成完整标识）
    sources.set(prefix, str(target), "")
    return True


def source_prefix(board) -> str:
    """档案来源里的板子标识前缀（``焊接辅助 · c7acca52ad`` → 那 10 位）。"""
    source = str(getattr(board, "source", "") or "")
    if "·" not in source:
        return ""
    tail = source.rsplit("·", 1)[-1].strip().lower()
    return tail if len(tail) >= 8 else ""


def html_name(store, board) -> str:
    path = html_of(store, board)
    return path.name if path is not None else ""


def html_size(store, board) -> int:
    path = html_of(store, board)
    try:
        return path.stat().st_size if path is not None else 0
    except OSError:
        return 0


def forget_html(store, board) -> bool:
    """把这块板记着的 Html 撤掉（删掉 / 换成本机别的文件时用）。"""
    from .weld_html import HtmlSourceStore, html_path

    uid = str(getattr(board, "uid", "") or "")
    prefix = source_prefix(board)
    sources = HtmlSourceStore(html_path(store.path))
    if uid:
        return sources.drop_uid(uid, prefix)
    if prefix:
        return sources.drop_uid("", prefix)
    return False


def _sha1_of(path: Path) -> str:
    import hashlib

    try:
        return hashlib.sha1(path.read_bytes()).hexdigest()
    except OSError:
        return ""


def cpl_of(store, board) -> Path | None:
    """档案的坐标文件（CPL）在本机的临时落点；没有返回 None。"""
    return materialize(store, board, CPL)


def fab(store, board):
    """档案的制版文件解析结果（``gerber.Fabrication``）；没有就返回 None。

    同一个 sha1 只解析一次（解析一个 zip 要几十毫秒到几秒）。
    """
    from . import gerber

    found = store.bom_board_file(board.id, FAB)
    if found is None:
        return None
    _name, _data, sha1 = found
    cached = _FAB_CACHE.get(sha1)
    if cached is not None:
        return cached
    path = materialize(store, board, FAB)
    if path is None:
        return None
    parsed = gerber.load_fab(path)
    if parsed.width <= 0 or parsed.height <= 0:
        return None
    _FAB_CACHE[sha1] = parsed
    if len(_FAB_CACHE) > 8:
        # 只留最近几块板：制版解析结果不小，别一直攒着
        for stale in list(_FAB_CACHE)[:-8]:
            _FAB_CACHE.pop(stale, None)
    return parsed


def fab_thumb(store, board, size) -> "object | None":
    """把制版文件画成一张光板图（板子库卡片 / 焊接页补板图用）。"""
    parsed = fab(store, board)
    if parsed is None:
        return None
    from .ui import gerber_view

    return gerber_view.board_pixmap(parsed, size)


_FAB_CACHE: dict[str, object] = {}


def clear_cache() -> None:
    """换了制版文件 / 测试收尾时把解析缓存清掉。"""
    _FAB_CACHE.clear()
