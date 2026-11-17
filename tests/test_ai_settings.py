"""AI 设置窗口：思考等级读写。"""

from __future__ import annotations

import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import unittest
from unittest import mock

from PySide6.QtWidgets import QApplication

from stockloc.ai_client import AISettings
from stockloc.ui.ai_settings import AISettingsDialog

_app = QApplication.instance() or QApplication([])


class AISettingsThinkingTest(unittest.TestCase):
    def test_saved_thinking_level_is_selected(self):
        with mock.patch(
            "stockloc.ui.ai_settings.load_ai_settings",
            return_value=AISettings(
                True, "http://127.0.0.1/v1", "vl", "", thinking="high"
            ),
        ):
            dlg = AISettingsDialog()
        try:
            self.assertEqual(dlg.thinking.currentData(), "high")
            self.assertEqual(dlg._settings().thinking, "high")
            dlg.thinking.setCurrentIndex(dlg.thinking.findData("low"))
            self.assertEqual(dlg._settings().thinking, "low")
        finally:
            dlg.reject()

    def test_all_levels_are_listed(self):
        with mock.patch(
            "stockloc.ui.ai_settings.load_ai_settings",
            return_value=AISettings(False, "", "", "", thinking="off"),
        ):
            dlg = AISettingsDialog()
        try:
            levels = [
                dlg.thinking.itemData(index)
                for index in range(dlg.thinking.count())
            ]
            self.assertEqual(levels, ["off", "low", "high"])
        finally:
            dlg.reject()

    def test_save_passes_selected_thinking(self):
        with mock.patch(
            "stockloc.ui.ai_settings.load_ai_settings",
            return_value=AISettings(
                True, "http://127.0.0.1/v1", "vl", "", thinking="high"
            ),
        ):
            dlg = AISettingsDialog()
        try:
            dlg.thinking.setCurrentIndex(dlg.thinking.findData("low"))
            with mock.patch(
                "stockloc.ui.ai_settings.save_ai_settings"
            ) as save:
                dlg._save()
            saved = save.call_args.args[0]
            self.assertEqual(saved.thinking, "low")
        finally:
            dlg.reject()


if __name__ == "__main__":
    unittest.main()
