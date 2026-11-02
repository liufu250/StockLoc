"""真实服务端，给 `test/offline_e2e_test.dart` 用（不是生产启动器）。

用法：
    py mobile_app/tool/mobile_test_server.py --root <临时目录>

- 在一个临时目录里建一份真实 `stock.db` 并预置一个盒子/料号/格位；
- 起 `MobileApp`（明文 HTTP，随机端口），配对一次并把 token 写进
  `<root>/token.txt`；
- 往 stdout 打印一行 JSON：{"port":..., "token":..., "db":...}；
- 从 stdin 读到 `stop` 时干净地停服务、关库、退出。

Dart 测试会启动它两次（模拟「关电脑 → 开电脑」），第二次复用同一个 root，
token 也复用，不重新配对。
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import threading
from pathlib import Path

# 必须在 import PySide6 之前：无头运行，不弹窗口。
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import requests  # noqa: E402
from PySide6.QtCore import QCoreApplication, QTimer  # noqa: E402

from stockloc.mobile.app import MobileApp  # noqa: E402
from stockloc.mobile.auth import AuthStore  # noqa: E402
from stockloc.store import Store  # noqa: E402


def seed(store: Store) -> None:
    box = store.add_box("贴片元件盒 · 56格", 7, 8, "工作台左侧", 2)
    store.upsert_part(
        "10K", "贴片电阻", "0805", "个", "50V", "", "C25804", "", "1%", ""
    )
    store.set_slot(box, 0, 6, "10K", 100, "盘过", "0805", "50V")
    other = store.add_box("电容盒 · 6格", 2, 3, "", 1)
    store.upsert_part(
        "100nF", "贴片电容", "0603", "个", "25V", "", "C1590", "X7R", "10%", ""
    )
    store.set_slot(other, 0, 1, "100nF", 50, "", "0603", "25V")


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--root", required=True, help="临时数据目录")
    args = parser.parse_args()

    root = Path(args.root).resolve()
    root.mkdir(parents=True, exist_ok=True)
    db_path = root / "stock.db"
    fresh = not db_path.exists()

    qapp = QCoreApplication.instance() or QCoreApplication([])
    store = Store(db_path)
    if fresh:
        seed(store)

    app = MobileApp(
        store,
        root=root,
        port=0,
        tls=False,
        auth=AuthStore(root / "mobile_tokens.json"),
    )
    app.start()
    base = f"http://127.0.0.1:{app.port}"

    token_path = root / "token.txt"
    if token_path.exists():
        token = token_path.read_text(encoding="utf-8").strip()
    else:
        code, _ttl = app.pairing_code()
        if not code:
            code = app.refresh_pairing_code()
        session = requests.Session()
        session.trust_env = False
        response = session.post(
            base + "/api/pair",
            json={
                "code": code,
                "device_name": "离线测试机",
                "platform": "Windows test",
            },
            timeout=8,
        )
        response.raise_for_status()
        token = response.json()["token"]
        token_path.write_text(token, encoding="utf-8")

    print(
        json.dumps(
            {
                "port": int(app.port),
                "token": token,
                "db": str(db_path),
                "root": str(root),
            },
            ensure_ascii=False,
        ),
        flush=True,
    )

    stopping = threading.Event()
    stop_requested = threading.Event()
    poll = QTimer()
    poll.setInterval(100)

    def shutdown() -> None:
        if stopping.is_set():
            return
        stopping.set()
        poll.stop()
        try:
            app.stop()
        finally:
            try:
                store.conn.close()
            except Exception:
                pass
            qapp.quit()

    poll.timeout.connect(lambda: shutdown() if stop_requested.is_set() else None)
    poll.start()

    def watch_stdin() -> None:
        for line in sys.stdin:
            if line.strip().lower() == "stop":
                stop_requested.set()
                return

    threading.Thread(target=watch_stdin, daemon=True).start()
    qapp.exec()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
