"""导入待入库完成后，给这一批起名字。"""

from __future__ import annotations

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QDialog,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPushButton,
    QVBoxLayout,
)

from ..store import Store


class PendingBatchNameDialog(QDialog):
    def __init__(
        self,
        store: Store,
        parent=None,
        source: str = "",
        default_name: str = "",
    ) -> None:
        super().__init__(parent)
        self.store = store
        self.source = source
        self.setWindowTitle("给这批起个名字")
        self.setModal(True)
        self.setMinimumWidth(420)
        base_name = (default_name or "").strip() or store.default_pending_batch_name()
        self.default_name = store.unique_pending_batch_name(base_name)
        unique_default = self.default_name

        title = QLabel("给这批起个名字")
        title.setObjectName("section")
        tip = QLabel("以后在「待入库」里按这个名字找它")
        tip.setObjectName("hint")
        tip.setWordWrap(True)

        self.name_edit = QLineEdit(unique_default)
        self.name_edit.setPlaceholderText(self.default_name)
        self.name_edit.selectAll()

        save = QPushButton("保存")
        save.setObjectName("accent")
        save.setDefault(True)
        save.clicked.connect(self._save)
        use_default = QPushButton("沿用默认名")
        use_default.clicked.connect(self._use_default)

        buttons = QHBoxLayout()
        buttons.addStretch(1)
        buttons.addWidget(use_default)
        buttons.addWidget(save)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(18, 16, 18, 14)
        layout.setSpacing(10)
        layout.addWidget(title)
        layout.addWidget(tip)
        layout.addWidget(self.name_edit)
        layout.addLayout(buttons)
        self.name_edit.returnPressed.connect(self._save)
        self.name_edit.setFocus(Qt.FocusReason.OtherFocusReason)

    def chosen_name(self) -> str:
        return self.name_edit.text().strip() or self.default_name

    def _save(self) -> None:
        self.accept()

    def _use_default(self) -> None:
        self.name_edit.setText(
            self.store.unique_pending_batch_name(self.default_name)
        )
        self.accept()
