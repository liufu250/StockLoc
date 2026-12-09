"""一比一 3D 的两个正交视图：顶面只看顶层元件、底面只看底层，切换要稳。

模型数据来自立创离线 Html（坐标 + 三维网格），这里造一块小 Demo 板来验渲染
和视角逻辑，不去碰真文件。
"""

from __future__ import annotations

import os
import unittest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QApplication  # noqa: E402

from stockloc.obj_mesh import Mesh  # noqa: E402
from stockloc.ui.board3d import Board3DView  # noqa: E402
from stockloc.ui.model3d import Camera, Model3DView, Part3D, Scene  # noqa: E402

_app = QApplication.instance() or QApplication([])

_CUBE = """
v -0.5 -0.25 0
v 0.5 -0.25 0
v 0.5 0.25 0
v -0.5 0.25 0
v -0.5 -0.25 0.6
v 0.5 -0.25 0.6
v 0.5 0.25 0.6
v -0.5 0.25 0.6
f 1 2 6 5
f 2 3 7 6
f 3 4 8 7
f 4 1 5 8
f 5 6 7 8
f 4 3 2 1
"""


def _cube() -> Mesh:
    from stockloc.obj_mesh import parse_obj

    return parse_obj(_CUBE)


def _scene() -> Scene:
    scene = Scene(
        outline=[
            (0.0, 0.0),
            (40.0, 0.0),
            (40.0, 20.0),
            (0.0, 20.0),
        ],
        width=40.0,
        height=20.0,
        thickness=1.6,
    )
    mesh = _cube()
    scene.parts = [
        Part3D(ref="U1", x=10.0, y=10.0, side="top", mesh=mesh),
        Part3D(ref="R1", x=30.0, y=10.0, side="bottom", mesh=mesh),
    ]
    return scene


class CameraTest(unittest.TestCase):
    def test_top_is_flat_and_not_looking_up(self):
        camera = Camera()
        camera.to_top()
        self.assertTrue(camera.is_flat())
        self.assertFalse(camera.looking_up)

    def test_bottom_is_flat_and_looking_up(self):
        camera = Camera()
        camera.to_bottom()
        self.assertTrue(camera.is_flat())
        self.assertTrue(camera.looking_up)

    def test_default_view_is_not_flat(self):
        camera = Camera()
        self.assertFalse(camera.is_flat())


class VisiblePartsTest(unittest.TestCase):
    def test_top_view_only_shows_top_parts(self):
        view = Model3DView(_scene())
        view.camera.to_top()
        self.assertEqual([p.ref for p in view.visible_parts()], ["U1"])

    def test_bottom_view_only_shows_bottom_parts(self):
        view = Model3DView(_scene())
        view.camera.to_bottom()
        self.assertEqual([p.ref for p in view.visible_parts()], ["R1"])

    def test_iso_view_shows_everything(self):
        view = Model3DView(_scene())
        self.assertEqual(
            sorted(p.ref for p in view.visible_parts()), ["R1", "U1"]
        )

    def test_pick_ignores_parts_on_the_hidden_face(self):
        view = Model3DView(_scene())
        view.camera.to_top()
        view.fit(view._rect.adjusted(0, 0, 800, 400))
        part = view.scene.by_ref("U1")[0]
        x, y, _depth = view.project(part.x, part.y, 1.6)
        self.assertEqual(view.pick(x, y).ref, "U1")
        other = view.scene.by_ref("R1")[0]
        x2, y2, _depth2 = view.project(other.x, other.y, 0.0)
        self.assertIsNone(view.pick(x2, y2))


class Board3DViewTest(unittest.TestCase):
    def setUp(self):
        self.view = Board3DView()
        self.view.resize(960, 600)
        self.view.set_scene(_scene(), "Demo 板")

    def tearDown(self):
        self.view.deleteLater()
        _app.processEvents()

    def test_side_switches_and_line_follows(self):
        self.assertEqual(self.view.side(), "iso")
        self.view.show_top()
        self.assertEqual(self.view.side(), "top")
        self.assertIn("顶面", self.view.line())
        self.view.show_bottom()
        self.assertEqual(self.view.side(), "bottom")
        self.assertIn("底面", self.view.line())
        self.view.show_isometric()
        self.assertEqual(self.view.side(), "iso")
        self.assertIn("斜视", self.view.line())

    def test_dragging_turns_back_to_iso(self):
        from PySide6.QtCore import QPointF, Qt
        from PySide6.QtGui import QMouseEvent

        self.view.show_top()
        press = QMouseEvent(
            QMouseEvent.Type.MouseButtonPress,
            QPointF(100, 100),
            QPointF(100, 100),
            Qt.MouseButton.LeftButton,
            Qt.MouseButton.LeftButton,
            Qt.KeyboardModifier.NoModifier,
        )
        self.view.mousePressEvent(press)
        move = QMouseEvent(
            QMouseEvent.Type.MouseMove,
            QPointF(200, 120),
            QPointF(200, 120),
            Qt.MouseButton.NoButton,
            Qt.MouseButton.LeftButton,
            Qt.KeyboardModifier.NoModifier,
        )
        self.view.mouseMoveEvent(move)
        self.assertEqual(self.view.side(), "iso")

    def test_highlight_survives_view_switch(self):
        self.view.highlight(["U1"])
        self.assertEqual(self.view.selected_refs(), {"U1"})
        self.view.show_bottom()
        self.assertEqual(self.view.selected_refs(), {"U1"})

    def test_caption_mentions_counts(self):
        self.view.show_top()
        self.assertIn("顶层 1 颗", self.view.line())
        self.view.show_bottom()
        self.assertIn("底层 1 颗", self.view.line())


if __name__ == "__main__":
    unittest.main()
