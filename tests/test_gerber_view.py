"""光板 3D 视图：贴图能画出来、板框以外透明、没文件时给提示。"""

from __future__ import annotations

import math
import os
import unittest
from unittest.mock import Mock, patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QPointF, QSize  # noqa: E402
from PySide6.QtGui import QImage  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

from stockloc import gerber  # noqa: E402
from stockloc.ui import gerber_view  # noqa: E402

_app = QApplication.instance() or QApplication([])

OUTLINE = """%FSLAX46Y46*%
%MOMM*%
%TF.FileFunction,Profile,NP*%
%ADD10C,0.100*%
D10*
G36*
X0Y0D02*
X40000000Y0D01*
X40000000Y20000000D01*
X0Y20000000D01*
X0Y0D01*
G37*
M02*
"""

COPPER = """%FSLAX46Y46*%
%MOMM*%
%TF.FileFunction,Copper,L1,Top*%
%ADD10C,0.300*%
D10*
X5000000Y5000000D02*
X35000000Y15000000D01*
M02*
"""

MASK = """%FSLAX46Y46*%
%MOMM*%
%TF.FileFunction,Soldermask,Top*%
%ADD10C,2.000*%
D10*
X15000000Y10000000D03*
M02*
"""

PAD = """%FSLAX46Y46*%
%MOMM*%
%TF.FileFunction,Copper,L1,Top*%
%ADD10R,2.000X1.000*%
D10*
X15000000Y10000000D03*
M02*
"""

BOTTOM_PAD = """%FSLAX46Y46*%
%MOMM*%
%TF.FileFunction,Copper,L2,Bot*%
%ADD10C,2.000*%
D10*
X25000000Y10000000D03*
M02*
"""


def _fab() -> gerber.Fabrication:
    layers = {
        gerber.OUTLINE: gerber.parse_gerber(OUTLINE, gerber.OUTLINE),
        gerber.COPPER_TOP: gerber.parse_gerber(COPPER, gerber.COPPER_TOP),
    }
    fab = gerber.Fabrication(layers=layers)
    gerber._finish(fab)
    return fab


# L 形的板：右上角那块是空的，用来验证贴图在板框以外是透明的
L_OUTLINE = """%FSLAX46Y46*%
%MOMM*%
%TF.FileFunction,Profile,NP*%
%ADD10C,0.100*%
D10*
G36*
X0Y0D02*
X40000000Y0D01*
X40000000Y10000000D01*
X20000000Y10000000D01*
X20000000Y20000000D01*
X0Y20000000D01*
X0Y0D01*
G37*
M02*
"""


def _l_fab() -> gerber.Fabrication:
    layers = {
        gerber.OUTLINE: gerber.parse_gerber(L_OUTLINE, gerber.OUTLINE),
        gerber.COPPER_TOP: gerber.parse_gerber(COPPER, gerber.COPPER_TOP),
    }
    fab = gerber.Fabrication(layers=layers)
    gerber._finish(fab)
    return fab


class BoardFaceTest(unittest.TestCase):
    def test_face_is_opaque_inside_and_clear_outside(self):
        fab = _l_fab()
        image = gerber_view.board_face(fab, 6.0)
        self.assertEqual(image.size(), QSize(240, 120))
        inside = image.pixelColor(30, 60)
        self.assertGreater(inside.alpha(), 240)
        # L 形右上角是空的：贴图那里必须透明，否则 3D 上会多出一块方角
        outside = image.pixelColor(230, 8)
        self.assertEqual(outside.alpha(), 0)

    def test_pixmap_has_the_requested_size(self):
        pix = gerber_view.board_pixmap(_fab(), QSize(320, 200))
        self.assertFalse(pix.isNull())
        self.assertEqual(pix.size(), QSize(320, 200))

    def test_soldermask_opening_exposes_the_copper_pad(self):
        fab = _fab()
        fab.layers[gerber.MASK_TOP] = gerber.parse_gerber(MASK, gerber.MASK_TOP)
        fab.layers[gerber.COPPER_TOP] = gerber.parse_gerber(PAD, gerber.COPPER_TOP)
        image = gerber_view.board_face(fab, 4.0)

        exposed = image.pixelColor(60, 40)
        covered = image.pixelColor(66, 40)
        self.assertGreater(exposed.red(), 150)
        self.assertLess(abs(exposed.red() - exposed.green()), 40)
        self.assertGreater(covered.green(), covered.red())

    def test_bottom_view_uses_bottom_copper_and_silkscreen(self):
        fab = _fab()
        fab.layers[gerber.COPPER_BOTTOM] = gerber.parse_gerber(
            BOTTOM_PAD, gerber.COPPER_BOTTOM
        )
        fab.layers[gerber.SILK_BOTTOM] = gerber.parse_gerber(
            MASK.replace("Soldermask", "Legend").replace(
                "X15000000Y10000000", "X35000000Y15000000"
            ),
            gerber.SILK_BOTTOM,
        )

        top = gerber_view.board_face(fab, 4.0, "top")
        bottom = gerber_view.board_face(fab, 4.0, "bottom")

        self.assertGreater(bottom.pixelColor(100, 40).red(), 150)
        self.assertNotEqual(top.pixelColor(100, 40), bottom.pixelColor(100, 40))

    def test_copper_trace_remains_visible_through_soldermask(self):
        fab = _fab()
        fab.layers[gerber.MASK_TOP] = gerber.parse_gerber(MASK, gerber.MASK_TOP)
        image = gerber_view.board_face(fab, 4.0)

        trace = image.pixelColor(80, 40)
        nearby = image.pixelColor(80, 48)
        self.assertNotEqual(trace, nearby)
        self.assertGreater(trace.green(), nearby.green())

    def test_covered_pad_stays_green_and_bottom_copper_never_bleeds_through_top(self):
        fab = _fab()
        fab.layers[gerber.COPPER_TOP] = gerber.parse_gerber(PAD, gerber.COPPER_TOP)
        fab.layers[gerber.MASK_TOP] = gerber.parse_gerber(
            MASK.replace("X15000000", "X32000000"), gerber.MASK_TOP
        )
        covered = gerber_view.board_face(fab, 4).pixelColor(60, 40)
        self.assertGreater(covered.green() - covered.red(), 50)
        del fab.layers[gerber.COPPER_TOP]
        fab.layers[gerber.COPPER_BOTTOM] = gerber.parse_gerber(BOTTOM_PAD, gerber.COPPER_BOTTOM)
        top = gerber_view.board_face(fab, 4, "top")
        self.assertEqual(top.pixelColor(100, 40), top.pixelColor(108, 40))

    def test_excellon_drill_cuts_a_transparent_hole(self):
        fab = _fab()
        fab.drills = [(20.0, 10.0, 2.0)]
        image = gerber_view.board_face(fab, 4.0)

        self.assertEqual(image.pixelColor(80, 40).alpha(), 0)
        self.assertGreater(image.pixelColor(72, 40).alpha(), 240)

        pix = gerber_view.board_pixmap(fab, QSize(320, 200))
        self.assertFalse(pix.isNull())

    def test_board_outline_hole_is_transparent(self):
        fab = gerber.Fabrication(
            width=40.0,
            height=20.0,
            outline=[(0, 0), (40, 0), (40, 20), (0, 20)],
            holes=[[(5, 5), (10, 5), (10, 10), (5, 10)]],
        )
        image = gerber_view.board_face(fab, 4.0)

        self.assertEqual(image.pixelColor(30, 50).alpha(), 0)
        self.assertGreater(image.pixelColor(48, 50).alpha(), 240)

    def test_pixmap_is_not_a_flat_rectangle(self):
        """3D 图应该是一块梯形 + 侧面：四个角不全同色，底部有影子。"""
        pix = gerber_view.board_pixmap(_fab(), QSize(320, 200))
        image = pix.toImage().convertToFormat(QImage.Format.Format_ARGB32)
        top_left = image.pixelColor(2, 2)
        bottom = image.pixelColor(160, 196)
        middle = image.pixelColor(160, 90)
        self.assertNotEqual(top_left, middle)
        self.assertNotEqual(bottom, middle)

    def test_rotation_foreshortens_at_fixed_scale(self):
        dims = (480, 180, 90, 10)
        opening = gerber_view._quad(*dims).boundingRect()
        self.assertGreaterEqual(opening.top(), 0)
        self.assertLessEqual(opening.bottom(), dims[1])
        flat = gerber_view._quad(*dims, yaw=0, depth=1)
        scale = (flat.at(1).x() - flat.at(0).x()) / dims[2]
        for yaw, depth in ((0, .4), (.8, .74), (math.pi / 2, 1)):
            quad = gerber_view._quad(*dims, yaw=yaw, depth=depth)
            edge = (quad.at(1) - quad.at(0)) / dims[2]
            self.assertAlmostEqual(edge.x(), scale * math.cos(yaw))
            self.assertAlmostEqual(edge.y(), -scale * math.sin(yaw) * depth)

    def test_planar_presets_pan_drawn_face_without_tilt_or_zoom_reset(self):
        view = gerber_view.FabBoardView()
        self.addCleanup(view.deleteLater)
        view.resize(600, 360)
        view.set_fab(_fab())
        view.set_placements((gerber_view.PlacementMark('R1', 20, 10),))
        start, delta = QPointF(90, 70), QPointF(62, 32)
        view.wheelEvent(_wheel_event(start, 120))
        zoom = view._zoom
        for side, sign in (('top', 1), ('bottom', -1)):
            view.set_side(side)
            self.assertEqual(view._zoom, zoom)
            with patch.object(gerber_view, '_draw_placements') as draw, patch.object(gerber_view, '_draw_walls') as walls:
                view.grab()
                before = draw.call_args.args[2]
                dx, dy = before.at(1) - before.at(0), before.at(3) - before.at(0)
                self.assertAlmostEqual(dx.y(), 0)
                self.assertAlmostEqual(dy.x(), 0)
                self.assertAlmostEqual(sign * dx.x() / 40, dy.y() / 20)
                view.mousePressEvent(_mouse_event(start))
                view.mouseMoveEvent(_mouse_move_event(start + delta))
                view.mouseReleaseEvent(_mouse_release_event(start + delta))
                view.grab()
                after = draw.call_args.args[2]
                for i in range(4):
                    self.assertEqual(after.at(i), before.at(i) + delta)
                walls.assert_not_called()

    def test_bottom_picks_drawn_neighbors_but_not_gap_after_pan(self):
        view = gerber_view.FabBoardView()
        self.addCleanup(view.deleteLater)
        view.resize(600, 360)
        fab = _fab()
        view.set_fab(fab)
        view.set_side('bottom')
        mark = gerber_view.PlacementMark
        view.set_placements((mark('R62', 13, 8.6, .6, .4, 90, 'bottom'),
                             mark('U7', 13, 10, 6, 1, 0, 'bottom'),
                             mark('TOP', 13, 9.2)))
        start, end = QPointF(90, 70), QPointF(155, 101)
        view.mousePressEvent(_mouse_event(start))
        view.mouseMoveEvent(_mouse_move_event(end))
        view.mouseReleaseEvent(_mouse_release_event(end))
        with patch.object(gerber_view, '_draw_placements') as draw:
            view.grab()
            quad = draw.call_args.args[2]
        picked = []
        view.placementPicked.connect(picked.append)
        for y, ref in ((8.85, 'R62'), (10, 'U7'), (9.2, '')):
            screen = gerber_view._project(quad, fab, 13, y)
            self.assertEqual(view._pick_at(screen), ref)
            view.mousePressEvent(_mouse_event(screen))
            view.mouseReleaseEvent(_mouse_release_event(screen))
        self.assertEqual(picked, ['R62', 'U7'])

    def test_missing_board_still_renders_a_hint(self):
        empty = gerber.Fabrication()
        pix = gerber_view.board_pixmap(empty, QSize(200, 120))
        self.assertFalse(pix.isNull())

    def test_view_reports_whether_it_has_a_board(self):
        view = gerber_view.FabBoardView()
        self.assertFalse(view.has_board())
        view.set_fab(_fab(), "测试")
        self.assertTrue(view.has_board())
        self.assertEqual(view.side(), "iso")
        view.set_side("bottom")
        self.assertEqual(view.side(), "bottom")
        view.grab()  # 画一遍不抛异常
        view.deleteLater()

    def test_placement_marks_follow_gerber_origin_and_package_size(self):
        from stockloc.machine import Placement

        fab = _fab()
        fab.origin_x, fab.origin_y = 10.0, 20.0
        marks = gerber_view.placement_marks(
            [
                Placement(
                    ref="R1", footprint="0603", x=15.0, y=25.0,
                    rotation=90.0, side="top",
                )
            ],
            fab,
        )

        self.assertEqual(len(marks), 1)
        self.assertEqual((marks[0].x, marks[0].y), (5.0, 5.0))
        self.assertEqual((marks[0].width, marks[0].height), (1.6, 0.8))
        corners = gerber_view._placement_polygon(marks[0])
        self.assertAlmostEqual(max(x for x, _y in corners) - min(x for x, _y in corners), 0.8)
        self.assertAlmostEqual(max(y for _x, y in corners) - min(y for _x, y in corners), 1.6)

    def test_footprint_dimensions_use_library_size_when_available(self):
        self.assertEqual(gerber_view._footprint_size("R0603"), (1.6, 0.8))
        self.assertEqual(
            gerber_view._footprint_size("SOT-23-3_L2.9-W1.3-P0.95"),
            (2.9, 1.3),
        )

    def test_view_can_pick_and_highlight_placement(self):
        from PySide6.QtCore import QPointF

        mark = gerber_view.PlacementMark("R1", 20.0, 10.0)
        view = gerber_view.FabBoardView()
        view.resize(600, 360)
        view.set_fab(_fab())
        view.set_side("top")
        view.set_placements((mark,))
        quad = gerber_view._quad(
            600.0, 326.0, 40.0, 20.0,
            yaw=0.0, depth=1.0,
        )
        screen = gerber_view._project(quad, _fab(), mark.x, mark.y)
        self.assertEqual(view._pick_at(screen), "R1")
        picked = []
        view.placementPicked.connect(picked.append)
        view.mousePressEvent(_mouse_event(screen))
        view.mouseReleaseEvent(_mouse_release_event(screen))
        self.assertEqual(picked, ["R1"])
        view.highlight(("R1",))
        self.assertEqual(view._selected, {"R1"})
        view.set_welded(("R1",))
        with patch.object(gerber_view, "_draw_placements") as draw:
            view.grab()
        self.assertEqual(draw.call_args.args[-1], {"R1"})
        view.deleteLater()

    def test_selected_placement_is_yellow_and_hover_keeps_welded_state_color(self):
        marks = (
            gerber_view.PlacementMark("R1", 10, 10),
            gerber_view.PlacementMark("R2", 20, 10),
            gerber_view.PlacementMark("R3", 30, 10),
        )
        painter = Mock()
        painter.font.return_value = gerber_view.QFont()
        quad = gerber_view._quad(600, 326, 40, 20, yaw=0, depth=1)

        gerber_view._draw_placements(
            painter, _fab(), quad, marks, {"R1"}, "R2", "top", 600, 326, {"R1", "R3"}
        )

        pens = [call.args[0] for call in painter.setPen.call_args_list
                if isinstance(call.args[0], gerber_view.QPen)]
        self.assertEqual(
            [pen.color().name() for pen in pens[:3]],
            ["#ffd34d", "#ff4d4f", "#2fbf71"],
        )
        self.assertGreater(pens[0].widthF(), pens[2].widthF())
        self.assertGreater(pens[1].widthF(), pens[2].widthF())

    def test_view_can_rotate_by_dragging_and_zoom_by_wheel(self):
        from PySide6.QtCore import QPointF

        view = gerber_view.FabBoardView()
        view.resize(600, 360)
        view.set_fab(_fab())
        start_yaw, start_depth, start_zoom = (
            view._yaw, view._depth, view._zoom
        )
        view.mousePressEvent(_mouse_event(QPointF(80, 80)))
        view.mouseMoveEvent(_mouse_move_event(QPointF(150, 112)))
        view.mouseReleaseEvent(_mouse_release_event(QPointF(150, 112)))

        self.assertFalse(view._dragging)
        self.assertFalse(view._moved)
        self.assertNotEqual(view._yaw, start_yaw)
        self.assertNotEqual(view._depth, start_depth)

        view.wheelEvent(_wheel_event(QPointF(150, 112), 120))
        self.assertGreater(view._zoom, start_zoom)
        view.grab()
        view.deleteLater()

    def test_out_of_board_placement_is_not_pinned_to_edge(self):
        fab = _fab()
        quad = gerber_view._quad(
            600.0, 326.0, 40.0, 20.0,
            yaw=0.0, depth=1.0,
        )
        outside = gerber_view._project(quad, fab, -5.0, 10.0)
        edge = gerber_view._project(quad, fab, 0.0, 10.0)
        self.assertLess(outside.x(), edge.x())


def _mouse_event(point):
    from PySide6.QtCore import QPointF, Qt
    from PySide6.QtGui import QMouseEvent

    return QMouseEvent(
        QMouseEvent.Type.MouseButtonPress,
        QPointF(point),
        Qt.MouseButton.LeftButton,
        Qt.MouseButton.LeftButton,
        Qt.KeyboardModifier.NoModifier,
    )


def _mouse_move_event(point):
    from PySide6.QtCore import QPointF, Qt
    from PySide6.QtGui import QMouseEvent

    return QMouseEvent(
        QMouseEvent.Type.MouseMove,
        QPointF(point),
        Qt.MouseButton.NoButton,
        Qt.MouseButton.LeftButton,
        Qt.KeyboardModifier.NoModifier,
    )


def _mouse_release_event(point):
    from PySide6.QtCore import QPointF, Qt
    from PySide6.QtGui import QMouseEvent

    return QMouseEvent(
        QMouseEvent.Type.MouseButtonRelease,
        QPointF(point),
        Qt.MouseButton.LeftButton,
        Qt.MouseButton.NoButton,
        Qt.KeyboardModifier.NoModifier,
    )


def _wheel_event(point, delta):
    from PySide6.QtCore import QPoint, QPointF, Qt
    from PySide6.QtGui import QWheelEvent

    return QWheelEvent(
        QPointF(point),
        QPointF(point),
        QPoint(0, 0),
        QPoint(0, delta),
        Qt.MouseButton.NoButton,
        Qt.KeyboardModifier.NoModifier,
        Qt.ScrollPhase.ScrollUpdate,
        False,
    )


if __name__ == "__main__":
    unittest.main()
