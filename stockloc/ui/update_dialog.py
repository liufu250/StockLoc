"""检查更新对话框：当前/最新版本、更新说明、下载进度、安装并重启。

只在用户点「帮助 → 检查更新…」时打开；启动 5 秒后的自动检查由
``MainWindow`` 自己做，失败静默、只在菜单项上挂个点。

下载在 ``QThread`` 里跑，进度用信号回 UI；取消是 ``threading.Event``，
关窗时先取消再等线程收尾，不会留下半个安装包。
"""

from __future__ import annotations

import tempfile
import threading
import time
import urllib.parse
from pathlib import Path

from PySide6.QtCore import QCoreApplication, QThread, QTimer, QUrl, Signal
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import (
    QDialog,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPlainTextEdit,
    QProgressBar,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from .. import update
from ..update import Manifest, UpdateCancelled, UpdateError

DOWNLOAD_DIR_NAME = "StockLoc-update"

# 下载/检查线程可能比对话框活得久（用户关窗时网络读还在阻塞）。QThread 在
# 运行中被销毁会让进程 abort，所以不放对话框做 parent，先在模块里挂住。
_ACTIVE_WORKERS: set[QThread] = set()


def _keep(worker: QThread) -> None:
    _ACTIVE_WORKERS.add(worker)
    worker.finished.connect(lambda: _ACTIVE_WORKERS.discard(worker))


def download_dir() -> Path:
    """固定临时目录：安装包要活到本进程退出之后（不能放临时清理目录）。"""
    return Path(tempfile.gettempdir()) / DOWNLOAD_DIR_NAME


def _size_text(size: int) -> str:
    if size >= 1024**3:
        return f"{size / 1024**3:.2f} GB"
    if size >= 1024**2:
        return f"{size / 1024**2:.1f} MB"
    if size >= 1024:
        return f"{size / 1024:.0f} KB"
    return f"{size} B"


def _eta_text(seconds: float) -> str:
    if seconds < 1:
        return "不到 1 秒"
    if seconds < 60:
        return f"{int(seconds)} 秒"
    minutes, rest = divmod(int(seconds), 60)
    return f"{minutes} 分 {rest} 秒"


def _platform() -> str:
    return update.platform_key()


def _package(manifest: Manifest) -> update.Package | None:
    """当前平台的包；没有就返回 None（界面据此提示「这个平台还没发包」）。"""
    return manifest.package_for(_platform())


def _installer_name(manifest: Manifest) -> str:
    package = _package(manifest)
    url = package.url if package is not None else manifest.url
    name = Path(urllib.parse.unquote(urllib.parse.urlsplit(url).path)).name
    suffixes = update.PLATFORM_SUFFIXES.get(_platform(), (".exe", ".msi", ".pkg", ".dmg"))
    if not name or not name.lower().endswith(suffixes):
        fallback = suffixes[0]
        name = f"StockLoc-{manifest.version}{fallback}"
    return name


class CheckWorker(QThread):
    """后台拉 update.json。"""

    done = Signal(object)
    failed = Signal(str)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.repo = update.load_repo()

    def run(self) -> None:
        try:
            manifest = update.fetch_manifest(
                update.manifest_url(self.repo), timeout=15.0, repo=self.repo
            )
        except UpdateError as exc:
            self.failed.emit(str(exc))
        except Exception as exc:  # noqa: BLE001 —— 线程里不能崩掉整个程序
            self.failed.emit(f"检查更新失败：{exc}")
        else:
            self.done.emit(manifest)


class DownloadWorker(QThread):
    progress = Signal(int, int)
    done = Signal(str)
    failed = Signal(str)
    cancelled = Signal()

    def __init__(self, manifest: Manifest, dest: Path, parent=None):
        super().__init__(parent)
        self.manifest = manifest
        self.package = _package(manifest)
        self.dest = Path(dest)
        self._cancel = threading.Event()

    def cancel(self) -> None:
        self._cancel.set()

    @property
    def cancel_event(self) -> threading.Event:
        return self._cancel

    def run(self) -> None:
        url = self.package.url if self.package is not None else self.manifest.url
        try:
            update.download(
                url,
                self.dest,
                on_progress=self.progress.emit,
                cancel=self._cancel,
            )
        except UpdateCancelled:
            self.cancelled.emit()
        except UpdateError as exc:
            self.failed.emit(str(exc))
        except Exception as exc:  # noqa: BLE001
            self.failed.emit(f"下载失败：{exc}")
        else:
            self.done.emit(str(self.dest))


class UpdateDialog(QDialog):
    def __init__(self, parent: QWidget | None = None, *, auto_check: bool = True):
        super().__init__(parent)
        self.setWindowTitle("检查更新")
        self.setMinimumWidth(560)
        self.manifest: Manifest | None = None
        self.installer: Path | None = None
        self._check_worker: CheckWorker | None = None
        self._download_worker: DownloadWorker | None = None
        self._download_started = 0.0

        self.current_label = QLabel(update.current_version())
        self.current_label.setObjectName("summary")
        self.latest_label = QLabel("—")
        self.latest_label.setObjectName("summary")
        self.platform_label = QLabel(update.platform_label(_platform()))
        self.platform_label.setObjectName("summary")
        version_row = QHBoxLayout()
        version_row.setSpacing(24)
        for title, value in (
            ("当前版本", self.current_label),
            ("最新版本", self.latest_label),
            ("系统", self.platform_label),
        ):
            column = QVBoxLayout()
            column.setSpacing(2)
            caption = QLabel(title)
            caption.setObjectName("hint")
            column.addWidget(caption)
            column.addWidget(value)
            version_row.addLayout(column)
        version_row.addStretch(1)

        self.notes = QPlainTextEdit()
        self.notes.setReadOnly(True)
        self.notes.setMinimumHeight(96)
        self.notes.setMaximumHeight(180)
        self.notes.setPlaceholderText("（这次没有写更新说明）")

        self.meta_label = QLabel("")
        self.meta_label.setObjectName("hint")
        self.meta_label.setWordWrap(True)

        self.progress = QProgressBar()
        self.progress.setRange(0, 1000)
        self.progress.setValue(0)
        self.progress.setTextVisible(False)
        self.progress.hide()
        self.speed_label = QLabel("")
        self.speed_label.setObjectName("hint")
        self.speed_label.hide()  # 没在下载时不占位，窗口可以更紧凑

        self.status = QLabel("")
        self.status.setObjectName("hint")
        self.status.setWordWrap(True)

        self.repo_edit = QLineEdit()
        self.repo_edit.setPlaceholderText(f"owner/repo（默认 {update.default_repo()}）")
        self.repo_edit.setText(
            update.load_repo() if update.load_repo() != update.default_repo() else ""
        )
        self.repo_edit.setClearButtonEnabled(True)
        save_repo_btn = QPushButton("保存更新源")
        save_repo_btn.clicked.connect(self._save_repo)
        self.repo_hint = QLabel(f"留空使用默认：{update.default_repo()}")
        self.repo_hint.setObjectName("hint")
        repo_row = QHBoxLayout()
        repo_row.setSpacing(6)
        repo_row.addWidget(QLabel("更新源"))
        repo_row.addWidget(self.repo_edit, 1)
        repo_row.addWidget(save_repo_btn)

        self.release_btn = QPushButton("打开发布页")
        self.release_btn.clicked.connect(self._open_release_page)
        self.folder_btn = QPushButton("打开下载文件夹")
        self.folder_btn.clicked.connect(self._open_download_dir)
        self.folder_btn.hide()
        self.check_btn = QPushButton("重新检查")
        self.check_btn.clicked.connect(self.check_now)
        self.download_btn = QPushButton("下载更新")
        self.download_btn.setObjectName("accent")
        self.download_btn.clicked.connect(self.start_download)
        self.download_btn.setEnabled(False)
        self.cancel_btn = QPushButton("取消下载")
        self.cancel_btn.clicked.connect(self.cancel_download)
        self.cancel_btn.hide()
        self.install_btn = QPushButton("安装并重启")
        self.install_btn.setObjectName("accent")
        self.install_btn.clicked.connect(self.install)
        self.install_btn.setEnabled(False)
        close_btn = QPushButton("关闭")
        close_btn.clicked.connect(self.reject)

        buttons = QHBoxLayout()
        buttons.setSpacing(8)
        buttons.addWidget(self.release_btn)
        buttons.addWidget(self.folder_btn)
        buttons.addStretch(1)
        buttons.addWidget(self.check_btn)
        buttons.addWidget(self.download_btn)
        buttons.addWidget(self.cancel_btn)
        buttons.addWidget(self.install_btn)
        buttons.addWidget(close_btn)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(18, 16, 18, 14)
        layout.setSpacing(10)
        title = QLabel("检查更新")
        title.setObjectName("section")
        layout.addWidget(title)
        layout.addLayout(version_row)
        notes_title = QLabel("更新说明")
        notes_title.setObjectName("hint")
        layout.addWidget(notes_title)
        layout.addWidget(self.notes, 1)
        layout.addWidget(self.meta_label)
        layout.addWidget(self.progress)
        layout.addWidget(self.speed_label)
        layout.addWidget(self.status)
        layout.addLayout(repo_row)
        layout.addWidget(self.repo_hint)
        layout.addLayout(buttons)

        # 更新说明是只读的，别让它抢到焦点（否则默认焦点落在它身上，边框发蓝像输入框）
        self.check_btn.setFocus()

        if auto_check:
            QTimer.singleShot(0, self.check_now)

    # ---------------- 检查 ----------------
    def check_now(self) -> None:
        if self._check_worker is not None and self._check_worker.isRunning():
            return
        self.check_btn.setEnabled(False)
        self.download_btn.setEnabled(False)
        self.install_btn.setEnabled(False)
        self.manifest = None
        self.installer = None
        self.progress.hide()
        self.folder_btn.hide()
        self.speed_label.clear()
        self.latest_label.setText("…")
        self.notes.clear()
        self.meta_label.clear()
        self._set_status("正在检查 Gitee 上的版本清单…")
        worker = CheckWorker()
        worker.done.connect(self._on_checked)
        worker.failed.connect(self._on_check_failed)
        worker.finished.connect(self._on_check_finished)
        self._check_worker = worker
        _keep(worker)
        worker.start()

    def _on_check_finished(self) -> None:
        self.check_btn.setEnabled(True)
        worker, self._check_worker = self._check_worker, None
        if worker is not None:
            worker.deleteLater()

    def _on_checked(self, manifest: Manifest) -> None:
        self.manifest = manifest
        self.latest_label.setText(manifest.version)
        self.notes.setPlainText(manifest.notes or "（这次没有写更新说明）")
        repo = update.load_repo()
        package = _package(manifest)
        label = update.platform_label(_platform())
        if package is not None:
            self.meta_label.setText(
                f"{label} 安装包 {_size_text(package.size)} · 来源 gitee.com/{repo}"
            )
        else:
            self.meta_label.setText(
                f"来源 gitee.com/{repo} · 清单里还没有 {label} 安装包"
            )
        newer = (
            manifest.has_update(_platform())
            if package is not None
            else False
        )
        if package is None:
            self._set_status(
                f"清单里还没有 {label} 安装包（发布时补上 platforms."
                f"{_platform()}），可以打开发布页手动下载。",
                error=True,
            )
            self.download_btn.setEnabled(False)
            return
        if not newer:
            self._set_status("已经是最新版本。", ok=True)
            self.download_btn.setEnabled(False)
            return
        self._set_status(
            f"发现新版本 {manifest.version}（{label}），可以下载。", ok=True
        )
        self.download_btn.setEnabled(True)
        existing = download_dir() / _installer_name(manifest)
        self.installer = existing if existing.is_file() else None
        if self.installer is not None:
            ok, _reason = update.verify(
                self.installer, package.size, package.sha256
            )
            if ok:
                self._on_downloaded(str(self.installer), verified=True)
            else:
                self.installer = None

    def _on_check_failed(self, message: str) -> None:
        self.latest_label.setText("—")
        self.download_btn.setEnabled(False)
        self._set_status(
            f"{message}\n可以点「打开发布页」手动下载安装包。", error=True
        )

    # ---------------- 下载 ----------------
    def start_download(self) -> None:
        if self.manifest is None or _package(self.manifest) is None:
            return
        if self._download_worker is not None:
            return
        dest = download_dir() / _installer_name(self.manifest)
        dest.parent.mkdir(parents=True, exist_ok=True)
        self.download_btn.setEnabled(False)
        self.check_btn.setEnabled(False)
        self.install_btn.setEnabled(False)
        self.progress.show()
        self.progress.setRange(0, 0)  # 总大小未知时先转圈
        self.speed_label.setText("")
        self.folder_btn.hide()
        self.cancel_btn.setEnabled(True)
        self.cancel_btn.setText("取消下载")
        self.cancel_btn.show()
        self._download_started = time.monotonic()
        self._set_status("正在下载安装包…")
        worker = DownloadWorker(self.manifest, dest)
        worker.progress.connect(self._on_progress)
        worker.done.connect(self._on_downloaded)
        worker.failed.connect(self._on_download_failed)
        worker.cancelled.connect(self._on_download_cancelled)
        worker.finished.connect(self._on_download_finished)
        self._download_worker = worker
        _keep(worker)
        worker.start()

    def _on_progress(self, done: int, total: int) -> None:
        if total > 0:
            self.progress.setRange(0, 1000)
            self.progress.setValue(min(1000, int(done * 1000 / total)))
        else:
            self.progress.setRange(0, 0)
        elapsed = max(time.monotonic() - self._download_started, 0.001)
        speed = done / elapsed
        text = f"{_size_text(done)}"
        if total:
            text += f" / {_size_text(total)}"
        text += f" · {speed / 1024 / 1024:.1f} MB/s"
        if total > done and speed > 0:
            text += f" · 剩余 {_eta_text((total - done) / speed)}"
        self.speed_label.setText(text)
        self.speed_label.show()

    def _on_downloaded(self, path: str, verified: bool = False) -> None:
        if self.manifest is None:
            return
        target = Path(path)
        package = _package(self.manifest)
        if not verified:
            ok, reason = update.verify(
                target,
                package.size if package is not None else self.manifest.size,
                package.sha256 if package is not None else self.manifest.sha256,
            )
            if not ok:
                target.unlink(missing_ok=True)
                self.installer = None
                self.folder_btn.hide()
                self._set_status(
                    f"{reason}。安装包已删除，可以重试，或点「打开发布页」手动下载。",
                    error=True,
                )
                return
        self.installer = target
        self.install_btn.setEnabled(True)
        self.folder_btn.show()
        self._set_status(f"下载完成并通过 sha256 校验：{target.name}", ok=True)
        self.speed_label.setText(f"{_size_text(target.stat().st_size)} · 校验通过")
        self.speed_label.show()

    def _on_download_failed(self, message: str) -> None:
        self.progress.hide()
        self.speed_label.clear()
        self.speed_label.hide()
        self._set_status(
            f"{message}\n可以重试，或点「打开发布页」手动下载。", error=True
        )

    def _on_download_cancelled(self) -> None:
        self.progress.hide()
        self.speed_label.clear()
        self.speed_label.hide()
        self.download_btn.setEnabled(True)
        self._set_status("已取消下载。")

    def _on_download_finished(self) -> None:
        self.progress.hide()
        self.cancel_btn.hide()
        self.check_btn.setEnabled(True)
        worker, self._download_worker = self._download_worker, None
        if worker is not None:
            worker.deleteLater()
        if self.installer is None and (
            self.manifest is not None and self.manifest.has_update(_platform())
        ):
            self.download_btn.setEnabled(True)

    def cancel_download(self) -> None:
        if self._download_worker is None:
            return
        self.cancel_btn.setEnabled(False)
        self.cancel_btn.setText("正在取消…")
        self._download_worker.cancel()

    # ---------------- 安装 ----------------
    def install(self) -> None:
        if self.installer is None:
            return
        version = self.manifest.version if self.manifest else ""
        if _platform() == update.PLATFORM_MACOS:
            question = (
                f"现在打开 {version} 的安装包？\n"
                "打开后把 StockLoc 拖进「应用程序」覆盖旧版本，再重新打开程序。"
            )
        else:
            question = (
                f"现在安装 {version} 并重启程序？\n"
                "安装器如果弹出管理员确认，请点「是」；安装期间程序会退出。"
            )
        answer = QMessageBox.question(
            self,
            "安装并重启",
            question,
            QMessageBox.Yes | QMessageBox.No,
            QMessageBox.Yes,
        )
        if answer != QMessageBox.Yes:
            return
        try:
            update.launch_installer(self.installer)
        except UpdateError as exc:
            self._set_status(str(exc), error=True)
            self.folder_btn.show()
            QMessageBox.warning(self, "安装没有启动", str(exc))
            return
        self.install_btn.setEnabled(False)
        self.download_btn.setEnabled(False)
        self.check_btn.setEnabled(False)
        if _platform() == update.PLATFORM_MACOS:
            # 打开的是 dmg，不退出程序：用户是拖拽覆盖，程序还能继续用
            self._set_status("安装包已打开，拖进「应用程序」即可完成更新。", ok=True)
            return
        self._set_status("安装程序已启动，正在退出程序…", ok=True)
        QTimer.singleShot(600, self._quit_app)

    def _quit_app(self) -> None:
        app = QCoreApplication.instance()
        if app is not None:
            app.quit()
        self.accept()

    # ---------------- 其它 ----------------
    def _save_repo(self) -> None:
        repo = update.save_repo(self.repo_edit.text())
        self.repo_edit.setText("" if repo == update.default_repo() else repo)
        self.repo_hint.setText(f"当前使用：{repo}")
        self._set_status(f"更新源已保存：{repo}，正在重新检查…")
        self.check_now()

    def _open_release_page(self) -> None:
        QDesktopServices.openUrl(QUrl(update.release_page(update.load_repo())))

    def _open_download_dir(self) -> None:
        folder = self.installer.parent if self.installer else download_dir()
        folder.mkdir(parents=True, exist_ok=True)
        QDesktopServices.openUrl(QUrl.fromLocalFile(str(folder)))

    def _set_status(self, text: str, *, ok: bool = False, error: bool = False) -> None:
        self.status.setText(text)
        self.status.setStyleSheet(
            f"color: {'#c62828' if error else '#197a45' if ok else '#7a8497'};"
        )

    def closeEvent(self, event) -> None:
        worker = self._download_worker
        if worker is not None and worker.isRunning():
            worker.cancel()
            worker.wait(2000)
        check = self._check_worker
        if check is not None and check.isRunning():
            check.wait(2000)
        super().closeEvent(event)
