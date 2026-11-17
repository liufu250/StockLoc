"""一次性探针：焊接页的 3D 板图能不能抓成图片（跑完就删）。

两条路都试：
1) 页面内 canvas.toDataURL（不依赖系统截图，跨平台）
2) WebView2 CoreWebView2.CapturePreviewAsync（Windows 下最稳，但吃 pythonnet）
"""

from __future__ import annotations

import base64
import json
import os
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
os.environ.setdefault("QT_QPA_FONTDIR", r"C:\Windows\Fonts")

from PySide6.QtCore import QSettings, QTimer  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

OUT = ROOT / ".promo_tmp" / "board_img"
HTML = ROOT / "data" / "exports" / "乐享100V2.html"

CANVAS_JS = r"""
(function () {
  var cs = Array.prototype.slice.call(document.querySelectorAll('canvas'));
  var best = null, bestArea = 0;
  for (var i = 0; i < cs.length; i++) {
    var c = cs[i];
    var area = (c.width || 0) * (c.height || 0);
    if (area > bestArea) { bestArea = area; best = c; }
  }
  if (!best) return JSON.stringify({ok: false, why: 'no-canvas'});
  var out = {ok: true, w: best.width, h: best.height, id: best.id || '', cls: best.className || ''};
  try {
    var url = best.toDataURL('image/png');
    out.len = url.length;
    out.url = url;
  } catch (e) {
    out.ok = false;
    out.why = String(e);
  }
  return JSON.stringify(out);
})()
"""


def save_data_url(text: str, path: Path) -> tuple[int, int]:
    raw = base64.b64decode(text.split(",", 1)[1])
    path.write_bytes(raw)
    return len(raw), 0


def main() -> int:
    OUT.mkdir(parents=True, exist_ok=True)
    QSettings(str(ROOT / ".promo_tmp" / "probe_settings.ini"), QSettings.IniFormat)
    app = QApplication(sys.argv)
    from stockloc import theme as theme_mod

    theme_mod.apply_theme(app)

    from stockloc.store import Store
    from stockloc.ui.weld_page import WeldPage

    tmp = tempfile.mkdtemp(prefix="probe_", dir=str(ROOT / ".promo_tmp"))
    store = Store(Path(tmp) / "probe.db")
    page = WeldPage(store)
    page.resize(1400, 900)
    page.show()

    report: dict = {"html": str(HTML)}
    t0 = time.monotonic()

    def step_loaded() -> None:
        report["using_web2"] = bool(page._using_web2)
        report["saw_3d"] = bool(page._saw_3d)
        report["rows"] = len(page._rows)
        web = page._web
        report["web"] = type(web).__name__ if web is not None else None

        def got(result) -> None:
            report["canvas_raw"] = (result or "")[:400] if not isinstance(result, dict) else str(result)[:400]
            try:
                data = result if isinstance(result, dict) else json.loads(result or "{}")
            except (TypeError, ValueError):
                data = {}
            report["canvas"] = {
                k: v for k, v in (data or {}).items() if k not in {"url"}
            }
            url = (data or {}).get("url") or ""
            if url.startswith("data:image"):
                path = OUT / "canvas.png"
                size = save_data_url(url, path)
                report["canvas_file"] = [str(path), size]

        page._run_js(CANVAS_JS, got)

        # WebView2 原生截图
        try:
            wv = getattr(web, "_webview", None)
            core = getattr(wv, "CoreWebView2", None) if wv is not None else None
            report["has_core"] = core is not None
            if core is not None:
                from System.IO import MemoryStream  # type: ignore

                stream = MemoryStream()
                task = core.CapturePreviewAsync(
                    stream, 0  # 0 = CoreWebView2CapturePreviewImageFormat.Png
                )
                task.Wait()
                data = bytes(stream.ToArray())
                path = OUT / "native.png"
                path.write_bytes(data)
                report["native_file"] = [str(path), len(data)]
        except Exception as exc:  # noqa: BLE001
            report["native_error"] = f"{type(exc).__name__}: {exc}"

        QTimer.singleShot(800, finish)

    def finish() -> None:
        report["elapsed"] = round(time.monotonic() - t0, 2)
        (OUT / "probe.json").write_text(
            json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8"
        )
        print(json.dumps(report, ensure_ascii=False, indent=2))
        app.quit()

    QTimer.singleShot(300, lambda: page.open_path(str(HTML)))
    QTimer.singleShot(14000, step_loaded)
    QTimer.singleShot(30000, finish)
    return app.exec()


if __name__ == "__main__":
    sys.exit(main())
