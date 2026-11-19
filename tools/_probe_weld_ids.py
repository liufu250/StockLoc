"""在离屏 QtWebEngine 里真跑导出 HTML，探明引擎 modelIndex 里到底有哪些 UniqueID。

不判断画面（README 规定 3D 视觉检查人工看），只把 `getFrameBBox` 当探针：
引擎里没有这个 ID 就 throw，有就回一个 bbox。

用法：py tools/_probe_weld_ids.py
"""

from __future__ import annotations

import json
import os
import sys
import tempfile
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
os.environ.setdefault("QTWEBENGINE_CHROMIUM_FLAGS", "--disable-gpu --no-sandbox")

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

HTML = ROOT / "data" / "exports" / "乐享100V2.html"

PROBE_JS = r"""
(function (ids) {
  var win = window;
  var bus = win._MSG_BUS_;
  if (!bus || !bus.rpcCall) return JSON.stringify({ error: "no bus" });
  if (!win.__probeState) {
    win.__probeState = { hits: [], misses: [], pending: ids.length };
    for (var i = 0; i < ids.length; i++) {
      (function (id) {
        try {
          var p = bus.rpcCall("/engine/model/getFrameBBox", [id]);
          if (p && p.then) {
            p.then(function (box) {
              win.__probeState.hits.push(id);
            }, function () {
              win.__probeState.misses.push(id);
            }).then(function () { win.__probeState.pending--; });
          } else {
            win.__probeState.pending--;
          }
        } catch (e) {
          win.__probeState.misses.push(id + " :: " + String(e));
          win.__probeState.pending--;
        }
      })(ids[i]);
    }
  } else {
    for (var j = 0; j < ids.length; j++) {
      if (win.__probeState.hits.indexOf(ids[j]) >= 0) continue;
      if (win.__probeState.misses.indexOf(ids[j]) >= 0) continue;
      win.__probeState.pending++;
      (function (id) {
        try {
          var p = bus.rpcCall("/engine/model/getFrameBBox", [id]);
          if (p && p.then) {
            p.then(function () { win.__probeState.hits.push(id); },
                   function () { win.__probeState.misses.push(id); })
             .then(function () { win.__probeState.pending--; });
          } else { win.__probeState.pending--; }
        } catch (e) { win.__probeState.misses.push(id); win.__probeState.pending--; }
      })(ids[j]);
    }
  }
  return JSON.stringify({
    pending: win.__probeState.pending,
    hits: win.__probeState.hits.length,
    misses: win.__probeState.misses.length,
    ready: !!(win.files)
  });
})(__IDS__)
"""

READ_JS = r"""
(function () {
  var s = window.__probeState;
  if (!s) return JSON.stringify({ ready: false });
  return JSON.stringify({
    pending: s.pending,
    hits: s.hits,
    misses: s.misses.slice(0, 40),
    missCount: s.misses.length,
    hasFiles: !!window.files,
    bus: !!window._MSG_BUS_
  });
})()
"""


def candidate_ids() -> list[str]:
    """两份 loadMerge 各自可能拼出的 ID 家族，加上一些常见变体。"""
    ids = [
        "T-default-1", "T-default-2", "B-default-1", "B-default-2",
        "top-default-1", "top-default-2", "bottom-default-1", "bottom-default-2",
        "T-1", "B-1", "default-1", "1",
    ]
    return ids


def main() -> int:
    from PySide6.QtCore import QTimer, QUrl
    from PySide6.QtWidgets import QApplication
    from PySide6.QtWebEngineWidgets import QWebEngineView

    app = QApplication.instance() or QApplication([])
    view = QWebEngineView()
    view.resize(900, 700)
    view.show()

    state = {"done": False, "polls": 0, "injected": False}
    out: dict = {}

    def poll() -> None:
        state["polls"] += 1

        def got(raw) -> None:
            try:
                data = json.loads(raw) if isinstance(raw, str) else (raw or {})
            except Exception:
                data = {}
            if not state["injected"] and data.get("ready"):
                state["injected"] = True
                js = PROBE_JS.replace("__IDS__", json.dumps(candidate_ids()))
                view.page().runJavaScript(js)
            if state["injected"] and data.get("pending") == 0 and "hits" in data:
                out.update(data)
                state["done"] = True
                print(json.dumps(data, ensure_ascii=False, indent=2))
                app.quit()
                return
            if state["polls"] > 90:
                print("超时；最后一次读数：", json.dumps(data, ensure_ascii=False)[:400])
                app.quit()
                return
            QTimer.singleShot(1000, poll)

        view.page().runJavaScript(READ_JS, got)

    def loaded(ok: bool) -> None:
        print("loadFinished", ok)
        QTimer.singleShot(4000, poll)

    view.loadFinished.connect(loaded)
    view.load(QUrl.fromLocalFile(str(HTML)))
    QTimer.singleShot(120_000, app.quit)
    app.exec()
    view.close()
    return 0 if out.get("hits") else 2


if __name__ == "__main__":
    raise SystemExit(main())
