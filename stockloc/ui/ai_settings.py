"""AI 识图设置：接口地址、Key、模型。"""

from __future__ import annotations

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QFormLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from ..ai_client import (
    AIClient,
    AISettings,
    THINKING_LABELS,
    THINKING_LEVELS,
    load_ai_settings,
    save_ai_settings,
)
from .ai_thread import AIWorker


class AISettingsDialog(QDialog):
    def __init__(self, parent: QWidget | None = None):
        super().__init__(parent)
        self.setWindowTitle("AI 设置")
        self.setMinimumWidth(560)
        self._worker: AIWorker | None = None
        current = load_ai_settings()
        self._stored_key = current.api_key
        self._key_cleared = False

        self.enabled = QCheckBox("启用 AI（识图 / BOM 解析 / 订单解析）")
        self.enabled.setChecked(current.enabled or not current.base_url)

        self.base_url = QLineEdit(current.base_url)
        self.base_url.setPlaceholderText("例如 https://api.openai.com/v1 或 http://127.0.0.1:11434/v1")
        self.api_key = QLineEdit("")
        self.api_key.setEchoMode(QLineEdit.Password)
        self.api_key.setPlaceholderText(self._key_placeholder())
        self.api_key.textEdited.connect(self._on_key_edited)
        show_key = QPushButton("显示")
        show_key.setFixedWidth(52)
        show_key.setCheckable(True)
        show_key.toggled.connect(
            lambda on: self.api_key.setEchoMode(
                QLineEdit.Normal if on else QLineEdit.Password
            )
        )
        clear_key = QPushButton("清除")
        clear_key.setFixedWidth(52)
        clear_key.clicked.connect(self._clear_key)
        key_row = QHBoxLayout()
        key_row.setSpacing(6)
        key_row.addWidget(self.api_key, 1)
        key_row.addWidget(show_key)
        key_row.addWidget(clear_key)

        self.model = QComboBox()
        self.model.setEditable(True)
        self.model.setInsertPolicy(QComboBox.NoInsert)
        if current.model:
            self.model.addItem(current.model)
            self.model.setCurrentText(current.model)
        self.model.setMinimumWidth(300)
        fetch_btn = QPushButton("获取模型")
        fetch_btn.clicked.connect(self._fetch_models)
        model_row = QHBoxLayout()
        model_row.setSpacing(6)
        model_row.addWidget(self.model, 1)
        model_row.addWidget(fetch_btn)

        self.thinking = QComboBox()
        for level in THINKING_LEVELS:
            self.thinking.addItem(THINKING_LABELS[level], level)
        self.thinking.setCurrentIndex(
            max(0, self.thinking.findData(current.thinking))
        )
        self.thinking.setToolTip(
            "AI 的思考等级：关最省 token；低适合复杂/模糊内容；"
            "高最准，但输出预算会明显增加。识图页顶部的「思考」和这里是同一项。"
        )

        self.status = QLabel("")
        self.status.setObjectName("hint")
        self.status.setWordWrap(True)
        self.status.setTextInteractionFlags(Qt.TextSelectableByMouse)
        test_btn = QPushButton("测试连接")
        test_btn.clicked.connect(self._test)
        self.test_btn = test_btn
        self.fetch_btn = fetch_btn

        hint = QLabel(
            "接口按 OpenAI 兼容格式调用（/chat/completions、/models）。\n"
            "照片会发送到上面的接口；API Key 用系统凭据（Windows DPAPI / macOS 钥匙串）加密后只存本机，"
            "不会写进库存数据库或导出文件。\n"
            "思考等级对 BOM 解析、库存匹配、订单解析等文本请求生效；识图页顶部的「思考」和这里是同一项。"
            "关最省 token；低适合复杂/模糊内容；高最准，但输出预算会明显增加。"
            "接口不认思考参数时会自动退回普通请求，输出会变多。\n"
            "测试连接会生成随机字符图，验证模型是否真的能看图；推理模型会先思考，"
            "识图进度窗口会实时显示思考内容和正式输出。"
        )
        hint.setObjectName("hint")
        hint.setWordWrap(True)

        form = QFormLayout()
        form.setSpacing(10)
        form.addRow("", self.enabled)
        form.addRow("接口地址", self.base_url)
        form.addRow("API Key", key_row)
        form.addRow("模型", model_row)
        form.addRow("思考等级", self.thinking)
        form.addRow("状态", self.status)
        form.addRow("", test_btn)

        buttons = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        buttons.button(QDialogButtonBox.Ok).setText("保存")
        buttons.button(QDialogButtonBox.Cancel).setText("取消")
        buttons.accepted.connect(self._save)
        buttons.rejected.connect(self.reject)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(18, 16, 18, 14)
        layout.setSpacing(12)
        layout.addLayout(form)
        layout.addWidget(hint)
        layout.addWidget(buttons)

    def _key_placeholder(self) -> str:
        if self._key_cleared:
            return "已清除，保存后删除已存的 Key" if self._stored_key else "本地模型可留空"
        if self._stored_key:
            return "已隐藏已保存的 Key，如需更改请粘贴到此处"
        return "本地模型可留空"

    def _on_key_edited(self, _text: str) -> None:
        self._key_cleared = False
        self.api_key.setPlaceholderText(self._key_placeholder())

    def _clear_key(self) -> None:
        self.api_key.clear()
        self._key_cleared = True
        self.api_key.setPlaceholderText(self._key_placeholder())

    def _settings(self) -> AISettings:
        key = self.api_key.text().strip()
        if not key:
            key = "" if self._key_cleared else self._stored_key
        return AISettings(
            enabled=True,
            base_url=self.base_url.text().strip().rstrip("/"),
            model=self.model.currentText().strip(),
            api_key=key,
            thinking=str(self.thinking.currentData() or "off"),
        )

    def _start(self, fn, done) -> None:
        if self._worker is not None and self._worker.isRunning():
            return
        self.status.setText("请求中…")
        self.test_btn.setEnabled(False)
        self.fetch_btn.setEnabled(False)
        self._worker = AIWorker(fn, self)
        self._worker.done.connect(done)
        self._worker.failed.connect(self._failed)
        self._worker.finished.connect(self._finished)
        self._worker.start()

    def _finished(self) -> None:
        self.test_btn.setEnabled(True)
        self.fetch_btn.setEnabled(True)

    def _failed(self, message: str) -> None:
        self.status.setText(f"失败：{message}")
        self.status.setStyleSheet("color: #c62828;")

    def _test(self) -> None:
        settings = self._settings()
        if not settings.base_url or not settings.model:
            QMessageBox.warning(self, "还没填完", "先填接口地址和模型。")
            return
        self._start(
            lambda: AIClient(settings).test_connection(),
            lambda text: self._ok(f"连接成功：{text}"),
        )

    def _fetch_models(self) -> None:
        settings = self._settings()
        if not settings.base_url:
            QMessageBox.warning(self, "还没填完", "先填接口地址。")
            return

        def done(models) -> None:
            if not models:
                self._failed("接口返回空模型列表，请手填模型名")
                return
            current = self.model.currentText().strip()
            self.model.clear()
            self.model.addItems(models)
            if current and current in models:
                self.model.setCurrentText(current)
            self._ok(f"找到 {len(models)} 个模型，选一个支持图片输入的视觉模型")

        self._start(lambda: AIClient(settings).list_models(), done)

    def _ok(self, text: str) -> None:
        self.status.setText(text)
        self.status.setStyleSheet("color: #197a45;")

    def _save(self) -> None:
        if self._worker is not None and self._worker.isRunning():
            QMessageBox.information(self, "还在请求", "等当前请求结束再保存。")
            return
        settings = self._settings()
        if settings.enabled:
            if not settings.base_url.startswith(("http://", "https://")):
                QMessageBox.warning(self, "地址不对", "接口地址要以 http:// 或 https:// 开头。")
                return
            if not settings.model:
                QMessageBox.warning(self, "没填模型", "请填模型名，或点「获取模型」。")
                return
        save_ai_settings(
            AISettings(
                enabled=self.enabled.isChecked(),
                base_url=settings.base_url,
                model=settings.model,
                api_key=settings.api_key,
                thinking=settings.thinking,
            )
        )
        self.accept()

    def closeEvent(self, event) -> None:
        if self._worker is not None and self._worker.isRunning():
            QMessageBox.information(self, "还在请求", "等当前请求结束再关闭设置。")
            event.ignore()
            return
        super().closeEvent(event)

    def reject(self) -> None:
        if self._worker is not None and self._worker.isRunning():
            QMessageBox.information(self, "还在请求", "等当前请求结束再关闭设置。")
            return
        super().reject()
