"""把已解析的 Gerber 生成为一份自包含、无需服务器的本地三维场景。"""

from __future__ import annotations

import json
from dataclasses import asdict
from functools import lru_cache
from pathlib import Path

from PySide6.QtCore import QBuffer, QFile, QIODevice

from .gerber_view import BOARD_THICKNESS_MM, _outline_points, board_face


def _texture(fab, side: str, scale: float) -> str:
    image = board_face(fab, scale, side)
    buf = QBuffer()
    buf.open(QIODevice.OpenModeFlag.WriteOnly)
    if not image.save(buf, "PNG"):
        raise ValueError("制版文件的板面贴图未能生成")
    return "data:image/png;base64," + bytes(buf.data().toBase64()).decode("ascii")


@lru_cache(maxsize=2)
def _script(name: str) -> str:
    return (Path(__file__).with_name("fab_assets") / name).read_text(encoding="utf-8")


def write_preview(
    path: Path, fab, placements=(), caption: str = "", *,
    generation: int = 0, welded_refs=(),
) -> None:
    if not fab.width or not fab.height:
        raise ValueError("没有可以生成预览的板子范围")
    scale = min(48.0, 3072 / max(fab.width, fab.height))
    data = {
        "width": fab.width, "height": fab.height, "thickness": BOARD_THICKNESS_MM,
        "outline": _outline_points(fab), "holes": fab.holes, "drills": fab.drills,
        "top": _texture(fab, "top", scale), "bottom": _texture(fab, "bottom", scale),
        "placements": [asdict(mark) for mark in placements],
        "welded": sorted({str(ref).strip().upper() for ref in welded_refs if ref}),
        "caption": caption or fab.summary(),
    }
    # 文件名、位号均来自用户文件；在 script 里作为 JSON 数据，不作为 HTML。
    payload = json.dumps(data, ensure_ascii=True, separators=(",", ":"), allow_nan=False).replace("<", "\\u003c")
    # 嵌入时由 Qt 的既有工具栏控制，浏览器单独打开时显示页内切面按钮。
    bridge = ""
    if generation:
        channel_js = QFile(":/qtwebchannel/qwebchannel.js")
        if not channel_js.open(QIODevice.OpenModeFlag.ReadOnly):
            raise OSError("Qt WebChannel 资源不可用")
        bridge = "<script>" + bytes(channel_js.readAll()).decode("utf-8") + "</script>"
        bridge += f'''<script>
        new QWebChannel(qt.webChannelTransport, channel => {{
          const bridge = channel.objects.fab;
          window.fabPicked = ref => bridge.picked({generation}, ref);
          window.reportReady = ok => bridge.ready({generation}, ok);
          if (typeof window.rendered === 'boolean') window.reportReady(window.rendered);
        }});</script>'''
    with Path(path).open("w", encoding="utf-8") as out:
        out.write('''<!doctype html><html lang="zh-CN"><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; script-src 'unsafe-inline'; style-src 'unsafe-inline'; img-src data: blob:; connect-src data: blob:">
<title>PCB 3D</title><style>
*{box-sizing:border-box}body{margin:0;background:#242728;color:#ecefed;font:13px system-ui,sans-serif}
#viewport{position:absolute;inset:0;touch-action:none}canvas{display:block}#ref-label{pointer-events:none;position:absolute;z-index:2;background:#202626;color:white;border-radius:3px;max-width:90vw;overflow-wrap:anywhere;padding:3px 6px}#ref-label:empty{display:none}
nav{position:absolute;left:12px;top:12px;display:flex;gap:1px}button,input{color:#f1f3f1;background:#373d3e;border:1px solid #606666;padding:5px 10px}button{cursor:pointer}input{width:90px;margin-left:6px}input::placeholder{color:#ced6d3}
footer{position:absolute;bottom:8px;left:12px;right:12px;text-align:center;pointer-events:none;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
#error{position:absolute;inset:45% 12px auto;text-align:center;pointer-events:none}
</style><div id="viewport"></div><span id="ref-label"></span><div id="error" role="status"></div>''')
        if not generation:
            out.write('''<nav aria-label="板面"><button data-side="top">顶面</button><button data-side="iso">立体</button><button data-side="bottom">底面</button>''')
            if placements:
                out.write('<form><input aria-label="查位号" placeholder="查位号" autocomplete="off" maxlength="80"></form>')
            out.write('</nav><footer aria-live="polite"></footer>')
        out.write("<script>window.fabData=" + payload + ";\n")
        out.write('''window.fabReady = ok => {
  window.rendered = ok; document.getElementById('error').textContent = ok ? '' : '3D 不可用：请使用支持 WebGL 2 的浏览器'; window.reportReady?.(ok);
};
document.title = fabData.caption;
if (document.querySelector('footer')) document.querySelector('footer').textContent = fabData.caption;
document.querySelectorAll('[data-side]').forEach(b => b.onclick = () => window.fabView?.setSide(b.dataset.side));
const search = document.querySelector('form');
if (search) search.onsubmit = e => {
  e.preventDefault(); const ref = search.elements[0].value.trim().toUpperCase();
  const mark = fabData.placements.find(p => p.ref.toUpperCase() === ref);
  if (mark) window.fabView?.setSide(mark.side);
  window.fabView?.highlight(mark ? [ref] : []);
  document.querySelector('footer').textContent = !ref ? fabData.caption : mark ? `${mark.ref} · ${mark.detail || '未提供元件值'}` : `${ref} 没有板上坐标`;
};
</script>''')
        out.write(bridge)
        for name in ("three.min.js", "viewer.js"):
            out.write("<script>" + _script(name).replace("</script", "<\\/script") + "\n</script>")
        out.write("</html>")
