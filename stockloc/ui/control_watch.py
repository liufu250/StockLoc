"""后台定时拉全局开关（``control.json``），不阻塞界面。

主窗口建好后调 :meth:`ControlWatcher.start`：启动那一刻先用 QSettings 里的缓存，
6 秒后再联网确认一次，之后每 6 小时看一次。拉取放在
:class:`_Probe` 线程里，完成后发 :attr:`ControlWatcher.checked` 让主线程刷新界面。
"""

from __future__ import annotations

from PySide6.QtCore import QObject, QThread, QTimer, Signal

from .. import control


class _Probe(QThread):
    """一次远端查询；失败不抛给上层（``control.refresh`` 自己兜底）。"""

    def run(self) -> None:  # noqa: D102 - QThread 约定
        try:
            control.refresh()
        except Exception:  # noqa: BLE001 - 后台线程不能把异常冒到 Qt
            pass


class ControlWatcher(QObject):
    """定时检查远端开关，状态变了（或每次检查完）发 ``checked``。"""

    checked = Signal()

    def __init__(self, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self._probe: _Probe | None = None
        self._timer = QTimer(self)
        self._timer.setInterval(control.CHECK_INTERVAL * 1000)
        self._timer.timeout.connect(self.check)
        # 启动后那一次延迟检查也用成员定时器：窗口关掉时跟着销毁，
        # 不会在对象已经析构之后还把后台线程拉起来（测试里跑得久就会撞上）。
        self._oneshot = QTimer(self)
        self._oneshot.setSingleShot(True)
        self._oneshot.timeout.connect(self.check)

    # ---------------- 对外 ----------------
    def start(self, delay_ms: int = 6000) -> None:
        """启动后延迟检查一次，然后按 :data:`control.CHECK_INTERVAL` 周期检查。"""
        self._oneshot.start(delay_ms)
        self._timer.start()

    def check(self) -> None:
        """立刻查一次；上一次还没回来就跳过（不排队、不并发）。"""
        if self._probe is not None:
            return
        probe = _Probe(self)
        probe.finished.connect(self._done)
        probe.finished.connect(probe.deleteLater)
        self._probe = probe
        probe.start()

    def stop(self) -> None:
        """退出时调用：停表并等后台线程收尾，免得关窗口时线程还在跑。"""
        self._timer.stop()
        self._oneshot.stop()
        probe, self._probe = self._probe, None
        if probe is not None and probe.isRunning():
            probe.wait(2000)

    # ---------------- 内部 ----------------
    def _done(self) -> None:
        self._probe = None
        self.checked.emit()
