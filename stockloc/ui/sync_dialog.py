"""多设备同步（WebDAV / 云盘中转）：地址、账号、启用开关、立即同步、状态与日志。

默认 **关闭**：关闭时不构造客户端、不发任何网络请求（面板只读本地状态文件）。
真正的发布/拉取在 ``QThreadPool`` 里用自己的 SQLite 连接跑，UI 不卡；
完成后通过 ``dataChanged`` 让主窗口刷新各页。

密码用系统凭据保护后存 QSettings（Windows DPAPI / macOS 钥匙串），
与 AI Key 的做法一致，不进库存数据库、不进日志。
"""

from __future__ import annotations

import json
import sqlite3
import threading
from pathlib import Path

from PySide6.QtCore import QObject, QRunnable, Qt, QThreadPool, Signal
from PySide6.QtWidgets import (
    QApplication,
    QCheckBox,
    QDialog,
    QFormLayout,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPlainTextEdit,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from ..dav import build_transport
from ..dav.config import (
    DavSettings,
    load_settings,
    normalize_base_url,
    normalize_library,
    save_settings,
)
from ..dav.state import state_path
from ..store import Store

CARD_QSS = """
QFrame#card { background: #ffffff; border: 1px solid #e2e7ef; border-radius: 12px; }
QLabel#syncTitle { font-size: 16pt; font-weight: 600; color: #1b2331; }
QLabel#cardTitle { font-weight: 600; font-size: 10.5pt; color: #1b2331; }
QLabel#summary { font-size: 10.5pt; font-weight: 600; color: #1b2331; }
QCheckBox#power { font-size: 10.5pt; font-weight: 600; }
QPlainTextEdit#log {
    background: #f7f8fa; border: 1px solid #e6eaf1; border-radius: 8px;
    color: #55607a; font-family: "Cascadia Mono", "Menlo", "Consolas", monospace;
}
"""


def _read_state(db_path: Path) -> dict:
    try:
        data = json.loads(state_path(db_path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def _pending_count(db_path: Path) -> int:
    """只读查询：本机还没发布的 op 条数。面板打开/同步结束时各查一次。"""
    try:
        conn = sqlite3.connect(db_path, timeout=1.0)
    except sqlite3.Error:
        return 0
    try:
        row = conn.execute(
            "SELECT COUNT(*) FROM ops WHERE published=0"
        ).fetchone()
        return int(row[0]) if row else 0
    except sqlite3.Error:
        return 0
    finally:
        conn.close()


class _WorkerSignals(QObject):
    done = Signal(object)
    failed = Signal(str)


class _SyncJob(QRunnable):
    """后台跑一次同步：自己开 Store（SQLite 连接不能跨线程用）。"""

    def __init__(self, db_path: Path, settings: DavSettings, signals: _WorkerSignals):
        super().__init__()
        self.db_path = Path(db_path)
        self.settings = settings
        self.signals = signals
        self.cancel_event = threading.Event()

    def cancel(self) -> None:
        """程序退出时调用：让传输层在下一个可中断点停下，别把退出拖几十秒。"""
        self.cancel_event.set()

    def run(self) -> None:
        store = None
        try:
            store = Store(self.db_path, check_same_thread=False)
            try:
                # 同步和 UI 各用一条连接：忙等 + WAL 减少「database is locked」。
                store.conn.execute("PRAGMA busy_timeout=5000")
                store.conn.execute("PRAGMA journal_mode=WAL")
            except sqlite3.Error:
                pass
            result = build_transport(
                store, self.settings, cancel=self.cancel_event
            ).sync_once()
        except Exception as exc:  # 网络/权限/设备冲突都只写状态行，不崩主程序
            self._emit(self.signals.failed, str(exc))
        else:
            self._emit(self.signals.done, result)
        finally:
            if store is not None:
                try:
                    store.conn.close()
                except Exception:
                    pass

    @staticmethod
    def _emit(signal, value) -> None:
        # 退出时面板可能已经销毁：发不出去就算了，不能让 run() 抛异常。
        try:
            signal.emit(value)
        except RuntimeError:
            pass


class SyncDialog(QDialog):
    dataChanged = Signal()

    def __init__(self, store: Store, parent: QWidget | None = None):
        super().__init__(parent)
        self.store = store
        self.setWindowTitle("多设备同步")
        self.setWindowModality(Qt.NonModal)
        self.setMinimumSize(640, 560)
        self.resize(680, 620)
        self.setStyleSheet(CARD_QSS)
        self._pool = QThreadPool.globalInstance()
        self._job: _SyncJob | None = None
        self._running = False
        self._loaded = load_settings()
        try:
            # 同步线程写库时，UI 连接不要立刻抛 "database is locked"。
            self.store.conn.execute("PRAGMA busy_timeout=5000")
        except sqlite3.Error:
            pass

        title = QLabel("多设备同步")
        title.setObjectName("syncTitle")
        self.switch = QCheckBox("启用同步")
        self.switch.setObjectName("power")
        self.switch.setChecked(self._loaded.enabled)
        title_row = QHBoxLayout()
        title_row.setSpacing(12)
        title_row.addWidget(title)
        title_row.addStretch(1)
        title_row.addWidget(self.switch)

        subtitle = QLabel(
            "电脑、手机通过一个 WebDAV 目录交换 ops（坚果云 / Nextcloud / 群晖都行）。"
            "默认关闭；关闭时不发任何网络请求。"
            "两台设备要填同一个地址和同一个「库标识」，设备标识各自不同、不要复制 data 目录。"
        )
        subtitle.setObjectName("hint")
        subtitle.setWordWrap(True)

        self.status = QLabel("")
        self.status.setWordWrap(True)

        content = QWidget()
        body = QVBoxLayout(content)
        body.setContentsMargins(0, 0, 6, 0)
        body.setSpacing(12)
        body.addWidget(self._connection_card())
        body.addWidget(self._status_card())
        body.addStretch(1)

        self.save_btn = QPushButton("保存")
        self.save_btn.clicked.connect(lambda: self._save(quiet=False))
        self.sync_btn = QPushButton("立即同步")
        self.sync_btn.setObjectName("accent")
        self.sync_btn.clicked.connect(self._sync_clicked)
        self.close_btn = QPushButton("关闭")
        self.close_btn.clicked.connect(self.close)

        footer = QHBoxLayout()
        footer.addWidget(self.save_btn)
        footer.addWidget(self.sync_btn)
        footer.addStretch(1)
        footer.addWidget(self.close_btn)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(18, 16, 18, 14)
        layout.setSpacing(12)
        layout.addLayout(title_row)
        layout.addWidget(subtitle)
        layout.addWidget(self.status)
        layout.addWidget(content, 1)
        layout.addLayout(footer)

        self.switch.toggled.connect(self._on_toggle)
        app = QApplication.instance()
        if app is not None:
            app.aboutToQuit.connect(self._cancel_running)
        self._refresh_state()

    # ---------------- 卡片 ----------------
    def _card(self, title: str) -> tuple[QFrame, QVBoxLayout]:
        frame = QFrame()
        frame.setObjectName("card")
        box = QVBoxLayout(frame)
        box.setContentsMargins(14, 12, 14, 12)
        box.setSpacing(8)
        label = QLabel(title)
        label.setObjectName("cardTitle")
        box.addWidget(label)
        return frame, box

    def _connection_card(self) -> QFrame:
        frame, box = self._card("WebDAV")

        self.base_url = QLineEdit(self._loaded.base_url)
        self.base_url.setPlaceholderText("https://dav.jianguoyun.com/dav/ 或 https://nas/remote.php/dav/files/me/")
        self.username = QLineEdit(self._loaded.username)
        self.username.setPlaceholderText("账号 / 邮箱")
        self.password = QLineEdit(self._loaded.password)
        self.password.setEchoMode(QLineEdit.Password)
        self.password.setPlaceholderText("应用密码（坚果云不要填登录密码）")
        show = QPushButton("显示")
        show.setFixedWidth(52)
        show.setCheckable(True)
        show.toggled.connect(
            lambda on: self.password.setEchoMode(
                QLineEdit.Normal if on else QLineEdit.Password
            )
        )
        password_row = QHBoxLayout()
        password_row.setSpacing(6)
        password_row.addWidget(self.password, 1)
        password_row.addWidget(show)

        self.library = QLineEdit(normalize_library(self._loaded.library))
        self.library.setPlaceholderText("default")
        self.library.setMaximumWidth(220)

        form = QFormLayout()
        form.setSpacing(8)
        form.addRow("地址", self.base_url)
        form.addRow("账号", self.username)
        form.addRow("密码", password_row)
        form.addRow("库标识", self.library)

        hint = QLabel(
            "目录：<地址>/stockloc/<库标识>/devices/<设备>/000123.jsonl，另有一份 manifest.json。"
            "每台设备只写自己的目录，段文件发布后不再修改，所以云盘不会产生「冲突副本」。"
            "密码用系统凭据（Windows DPAPI / macOS 钥匙串）加密后只存本机。"
        )
        hint.setObjectName("hint")
        hint.setWordWrap(True)

        box.addLayout(form)
        box.addWidget(hint)
        return frame

    def _status_card(self) -> QFrame:
        frame, box = self._card("状态")
        self.summary_label = QLabel("尚未同步")
        self.summary_label.setObjectName("summary")
        self.summary_label.setWordWrap(True)
        self.cursor_label = QLabel("")
        self.cursor_label.setObjectName("hint")
        self.cursor_label.setWordWrap(True)
        self.log_view = QPlainTextEdit()
        self.log_view.setObjectName("log")
        self.log_view.setReadOnly(True)
        self.log_view.setMaximumHeight(170)
        self.log_view.setPlaceholderText("同步日志（最近 50 行）")
        box.addWidget(self.summary_label)
        box.addWidget(self.cursor_label)
        box.addWidget(self.log_view)
        return frame

    # ---------------- 开关 / 保存 ----------------
    def _on_toggle(self, checked: bool) -> None:
        settings = self._collect()
        settings = DavSettings(
            enabled=checked,
            base_url=settings.base_url,
            username=settings.username,
            password=settings.password,
            library=settings.library,
        )
        save_settings(settings)
        self._loaded = settings
        self._refresh_state()
        self._set_status(
            "已启用：点「立即同步」开始" if checked else "已关闭：不会发出任何网络请求",
            ok=checked,
        )

    def _collect(self) -> DavSettings:
        return DavSettings(
            enabled=self.switch.isChecked(),
            base_url=self.base_url.text().strip(),
            username=self.username.text().strip(),
            password=self.password.text(),
            library=normalize_library(self.library.text()),
        )

    def _save(self, *, quiet: bool) -> bool:
        settings = self._collect()
        url = normalize_base_url(settings.base_url)
        if url and not url.lower().startswith(("http://", "https://")):
            self._set_status("地址要以 http:// 或 https:// 开头", error=True)
            return False
        if settings.enabled and not url:
            self._set_status("启用同步前请先填 WebDAV 地址", error=True)
            return False
        self.library.setText(normalize_library(settings.library))
        settings = DavSettings(
            enabled=settings.enabled,
            base_url=url,
            username=settings.username,
            password=settings.password,
            library=normalize_library(settings.library),
        )
        save_settings(settings)
        self._loaded = settings
        if not quiet:
            self._set_status(
                "已保存" if settings.configured else "已保存（还差地址）",
                ok=settings.configured,
            )
        return True

    # ---------------- 同步 ----------------
    def _sync_clicked(self) -> None:
        if not self.switch.isChecked():
            self._set_status("同步未启用：先打开右上角「启用同步」", error=True)
            return
        if self._running:
            return
        if not self._save(quiet=True):
            return
        settings = self._collect()
        if not settings.configured:
            self._set_status("还没有填地址", error=True)
            return

        self._running = True
        self.sync_btn.setEnabled(False)
        self.save_btn.setEnabled(False)
        self._set_status("同步中…", ok=False)
        # 不挂 parent：面板先被销毁时信号对象仍然有效，不会在退出时报
        # “Signal source has been deleted”。
        signals = _WorkerSignals()
        signals.done.connect(self._on_done)
        signals.failed.connect(self._on_failed)
        self._job = _SyncJob(self.store.path, settings, signals)
        self._pool.start(self._job)

    def _cancel_running(self) -> None:
        """退出程序：让后台同步在下一个可中断点停下。"""
        if self._job is not None:
            self._job.cancel()

    def _finish(self) -> None:
        self._running = False
        self.sync_btn.setEnabled(True)
        self.save_btn.setEnabled(True)
        self._job = None
        self._refresh_state()

    def _on_done(self, result) -> None:
        self._finish()
        self._set_status(result.summary(), ok=True)
        if result.errors:
            self._set_status(
                result.summary() + "；" + result.errors[0], error=True
            )
        if result.applied_ops:
            self.dataChanged.emit()

    def _on_failed(self, message: str) -> None:
        self._finish()
        if "同步已取消" in message:
            self._set_status("同步已取消；下次「立即同步」会从断点继续", ok=False)
        else:
            self._set_status(f"同步失败：{message}", error=True)

    # ---------------- 刷新 ----------------
    def _refresh_state(self) -> None:
        data = _read_state(self.store.path)
        last = data.get("last_result") or {}
        pending = _pending_count(self.store.path)
        if last.get("ok") is False and last.get("error"):
            headline = f"上次失败：{last['error']}"
        else:
            headline = last.get("summary") or "尚未同步"
        self.summary_label.setText(
            headline
            + f"　·　待发布 {pending} 条"
            + (f"　·　{data.get('last_run')}" if data.get("last_run") else "")
        )
        cursors = data.get("cursors") or {}
        if cursors:
            pairs = [
                f"{str(device)[:8]} → {int(seq)}"
                for device, seq in sorted(cursors.items())
            ]
            self.cursor_label.setText("已读：" + "　·　".join(pairs))
        else:
            self.cursor_label.setText("已读：还没有拉取过远端 op")
        log = data.get("log") or []
        self.log_view.setPlainText("\n".join(str(line) for line in log[-50:]))
        if data.get("need_upgrade"):
            self._set_status(
                "有设备的 op 版本比本机新，已停在那一处；请升级本机程序后再同步",
                error=True,
            )
        elif not self.switch.isChecked():
            self._set_status("未启用 · 不会发出网络请求", ok=False)

    def _set_status(self, text: str, *, ok: bool = False, error: bool = False) -> None:
        self.status.setText(text)
        if error:
            color = "#c62828"
        elif ok:
            color = "#197a45"
        else:
            color = "#7a8497"
        self.status.setStyleSheet(f"color: {color};")


_DIALOG: SyncDialog | None = None


def show_sync_dialog(parent: QWidget) -> SyncDialog:
    """菜单入口：复用同一个面板，避免重复创建/重复跑后台任务。"""
    global _DIALOG
    store = getattr(parent, "store", None)
    if store is None:
        raise RuntimeError("同步面板需要主窗口的 Store")
    if _DIALOG is None:
        _DIALOG = SyncDialog(store, parent)
    _DIALOG.show()
    _DIALOG.raise_()
    _DIALOG.activateWindow()
    return _DIALOG
