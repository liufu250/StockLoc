"""制版文件解析：合成一份「嘉立创风格」的 Gerber 包，看能不能读出板框和各层。"""

from __future__ import annotations

import json
import math
import tempfile
import unittest
import zipfile
from collections import Counter
from pathlib import Path

from stockloc import gerber

LOCAL_FAB = (Path(__file__).resolve().parents[1] / "data/board_files/board-2-fab"
             / "Gerber_PCB6_5_2026-11-16.zip")

OUTLINE = """%TF.GenerationSoftware,Test,1,0*%
%FSLAX46Y46*%
%MOMM*%
%TF.FileFunction,Profile,NP*%
G01*
%ADD10C,0.100*%
D10*
G36*
X0Y0D02*
X50000000Y0D01*
X50000000Y30000000D01*
X0Y30000000D01*
X0Y0D01*
G37*
M02*
"""

COPPER = """%FSLAX46Y46*%
%MOMM*%
%TF.FileFunction,Copper,L1,Top*%
%ADD10C,0.250*%
%ADD11R,1.200X0.800*%
D10*
X10000000Y10000000D02*
X40000000Y10000000D01*
X40000000Y20000000D01*
D11*
X20000000Y20000000D03*
M02*
"""

SILK = """%FSLAX46Y46*%
%MOMM*%
%TF.FileFunction,Legend,Top*%
%ADD10C,0.150*%
D10*
X5000000Y5000000D02*
X15000000Y5000000D01*
M02*
"""

DRILL = """M48
METRIC,TZ
T1C0.300
T2C0.800
%
T1
X01000Y02000
X03000Y02000
T2
X025000Y015000
T0
M30
"""


def _zip(path: Path) -> Path:
    with zipfile.ZipFile(path, "w") as archive:
        archive.writestr("board.GKO", OUTLINE)
        archive.writestr("board.GTL", COPPER)
        archive.writestr("board.GTO", SILK)
        archive.writestr("board.DRL", DRILL)
    return path


# 嘉立创下单包的板框：一段段独立的线（顺序是乱的，圆角处还是圆弧），
# 而且没有 G36 填充区域。按「最长的那条多段线」挑会挑到一小段圆角。
FRAGMENTED_OUTLINE = """%FSLAX45Y45*%
%MOMM*%
%ADD10C,0.1*%
G75*
G01X0Y0D02*
G01X4000000Y0D01*
G01X4000000Y2000000D02*
G01X0Y2000000D01*
G01X0Y2000000D02*
G01X0Y0D01*
G01X4000000Y0D02*
G01X4000000Y2000000D01*
M02*
"""

# 一个 40×20 的框 + 里面 5×5 的板孔（孔要能挖掉，不能把外形算成实心的）
OUTLINE_WITH_HOLE = """%FSLAX45Y45*%
%MOMM*%
%ADD10C,0.1*%
G01X0Y0D02*
G01X4000000Y0D01*
G01X4000000Y2000000D02*
G01X0Y2000000D01*
G01X0Y2000000D02*
G01X0Y0D01*
G01X4000000Y0D02*
G01X4000000Y2000000D01*
G01X500000Y500000D02*
G01X1000000Y500000D01*
G01X1000000Y1000000D02*
G01X500000Y1000000D01*
G01X500000Y1000000D02*
G01X500000Y500000D01*
G01X1000000Y500000D02*
G01X1000000Y1000000D01*
M02*
"""


class FragmentedOutlineTest(unittest.TestCase):
    """板框是一段段乱序的线时也要接成一块完整的板。"""

    def test_scattered_segments_are_joined_into_one_board(self):
        layer = gerber.parse_gerber(FRAGMENTED_OUTLINE, gerber.OUTLINE)
        fab = gerber.Fabrication(layers={gerber.OUTLINE: layer})
        gerber._finish(fab)
        self.assertAlmostEqual(fab.width, 40.0, places=2)
        self.assertAlmostEqual(fab.height, 20.0, places=2)

    def test_a_hole_inside_the_outline_is_cut_out(self):
        layer = gerber.parse_gerber(OUTLINE_WITH_HOLE, gerber.OUTLINE)
        fab = gerber.Fabrication(layers={gerber.OUTLINE: layer})
        gerber._finish(fab)
        self.assertAlmostEqual(fab.width, 40.0, places=2)
        self.assertAlmostEqual(fab.height, 20.0, places=2)
        self.assertEqual(len(fab.holes), 1)
        xs = [x for x, _y in fab.holes[0]]
        self.assertAlmostEqual(min(xs), 5.0, places=2)
        # 挖掉的孔在板框里面（不然就不算孔）
        self.assertTrue(gerber._inside(fab.outline, fab.holes[0]))

    def test_open_segments_are_not_a_board(self):
        """接不成闭环的线不能当板框（那会把一条线算成一块板）。"""
        layer = gerber.parse_gerber(
            "%FSLAX45Y45*%%MOMM*%%ADD10C,0.1*%\n"
            "G01X0Y0D02*\nG01X10000000Y0D01*\nM02*\n",
            gerber.OUTLINE,
        )
        self.assertEqual(gerber._outline_loops(layer), [])


class GerberParseTest(unittest.TestCase):
    def test_outline_region_gives_the_board_size(self):
        layer = gerber.parse_gerber(OUTLINE, function=gerber.OUTLINE)
        self.assertEqual(len(layer.regions), 1)
        self.assertEqual(len(layer.regions[0]), 4)

    def test_trace_and_flash_are_kept(self):
        layer = gerber.parse_gerber(COPPER, function=gerber.COPPER_TOP)
        self.assertEqual(len(layer.strokes), 2)
        self.assertAlmostEqual(layer.strokes[0][1], 0.25, places=4)
        self.assertEqual(len(layer.flashes), 1)
        x, y, shape, w, h, _sides, _rotation = layer.flashes[0]
        self.assertEqual(shape, "rect")
        self.assertAlmostEqual(w, 1.2, places=3)
        self.assertAlmostEqual(h, 0.8, places=3)
        self.assertAlmostEqual(x, 20.0, places=3)

    def test_clear_features_are_kept_in_draw_order(self):
        text = (
            "%FSLAX45Y45*%%MOMM*%%ADD10R,2X1*%D10*"
            "X1000000Y1000000D03*%LPC*%X1000000Y1000000D03*%LPD*%"
            "X3000000Y1000000D03*M02*"
        )
        layer = gerber.parse_gerber(text, function=gerber.MASK_TOP)

        self.assertEqual(
            [(kind, clear) for kind, _feature, clear in layer.operations],
            [("flash", False), ("flash", True), ("flash", False)],
        )
        self.assertEqual(len(layer.flashes), 2)

    def test_macro_rectangle_rotates_its_offset_and_preserves_clear_order(self):
        layer = gerber.parse_gerber(
            "%FSLAX23Y23*%%MOMM*%%AMBox7*21,1,$1,$2,1,0,$3*%"
            "%ADD10Box7,4X2X90*%D10*X5000Y7000D03*%LPC*%X9000D03*"
        )
        self.assertEqual([(k, c) for k, _, c in layer.operations],
                         [("flash", False), ("flash", True)])
        self.assertEqual(layer.flashes, [(5, 8, "rect", 4, 2, 0, 90)])
        self.assertEqual(layer.operations[1][1], (9, 8, "rect", 4, 2, 0, 90))

    def test_macro_circles_vector_and_negated_parameters_in_inches(self):
        layer = gerber.parse_gerber(
            "%FSLAX24Y24*%%MOIN*%"
            "%AMCaps*1,1,$1,$2,$3*1,1,$1,0-$2,0-$3*"
            "20,1,$1,0-$2,0-$3,$2,$3,0*%"
            "%ADD10Caps,0.1X0.15X0.2*%D10*X10000Y20000D03*"
        )
        first, second, line = layer.flashes
        for feature, (x, y) in zip((first, second), ((29.21, 55.88), (21.59, 45.72))):
            self.assertEqual(feature[2], "circle")
            self.assertAlmostEqual(feature[0], x)
            self.assertAlmostEqual(feature[1], y)
            self.assertAlmostEqual(feature[3], 2.54)
        self.assertEqual(line[2], "rect")  # 20 是平头矢量，不能向两端多伸半个刀径
        for value, expected in zip((line[0], line[1], line[3], line[4], line[6]),
                                   (25.4, 50.8, 12.7, 2.54, math.degrees(math.atan2(4, 3)))):
            self.assertAlmostEqual(value, expected)

    def test_parameterless_macro_outline_and_unknown_primitive(self):
        layer = gerber.parse_gerber(
            "%FSLAX23Y23*%%MOMM*%%AMTri2*4,1,3,0,0,2,0,0,1,0,0,90*%"
            "%AMRect*1,1,1,0,0*99,1,0*%%ADD10Tri2*%%ADD11Rect,4X2*%"
            "D10*X3000Y4000D03*D11*X0Y0D03*"
        )
        self.assertFalse(layer.flashes)  # 看不懂整个宏不能按名字猜，也不能只画前半截
        self.assertEqual(layer.regions, [[(3, 4), (3, 6), (2, 4)]])

    def test_rounded_mask_macro_bounds_include_caps_sides_and_centre(self):
        # 6×4 开窗、圆角半径 1：四角圆、四条平头边和一个实心矩形。
        corners = ["-2,-1", "2,-1", "2,1", "-2,1", "-2,-1"]
        parts = [f"1,1,2,{p}" for p in corners[:-1]]
        parts.extend(f"20,1,2,{a},{b},0" for a, b in zip(corners, corners[1:]))
        parts.append("4,1,4," + ",".join(corners) + ",0")
        layer = gerber.parse_gerber(
            "%FSLAX23Y23*%%MOMM*%%AMWindow*" + "*".join(parts)
            + "*%%ADD10Window*%D10*X7000Y-3000D03*", gerber.MASK_TOP
        )
        fab = gerber.Fabrication(layers={gerber.MASK_TOP: layer})
        gerber._finish(fab)
        self.assertEqual((fab.origin_x, fab.origin_y, fab.width, fab.height), (4, -5, 6, 4))
        window = fab.get(gerber.MASK_TOP)
        self.assertEqual(window.regions, [[(1, 1), (5, 1), (5, 3), (1, 3)]])
        self.assertEqual([(x, y, w) for x, y, shape, w, *_ in window.flashes if shape == "circle"],
                         [(1, 1, 2), (5, 1, 2), (5, 3, 2), (1, 3, 2)])
        self.assertEqual([(x, y, w, h) for x, y, shape, w, h, *_ in window.flashes if shape == "rect"],
                         [(3, 1, 4, 2), (5, 2, 2, 2), (3, 3, 4, 2), (1, 2, 2, 2)])

    def test_file_function_attribute_wins_over_the_extension(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "layers.zip"
            with zipfile.ZipFile(path, "w") as archive:
                archive.writestr("a.gbr", OUTLINE)
                archive.writestr("b.GTL", COPPER.replace("L1,Top", "L4,Bot,Signal"))
                archive.writestr("c.GBL", SILK.replace(
                    "%TF.FileFunction,Legend,Top*%", "G04 #@! TF.FileFunction,Legend,Top*"
                ))
            fab = gerber.load_fab(path)
        self.assertEqual(set(fab.layers), {gerber.OUTLINE, gerber.COPPER_BOTTOM, gerber.SILK_TOP})
        self.assertEqual(fab.get(gerber.COPPER_BOTTOM).flashes[0][:5], (20, 20, "rect", 1.2, 0.8))

    def test_inner_and_paste_attributes_do_not_fall_back_to_surface_filenames(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "layers.zip"
            with zipfile.ZipFile(path, "w") as archive:
                for name, value in (("a.GBL", "Copper,L2,Inr,Plane"), ("b.GTL", "Copper,L2"),
                                    ("c.GTS", "Paste,Top")):
                    archive.writestr(name, COPPER.replace("Copper,L1,Top", value))
            fab = gerber.load_fab(path)
        self.assertFalse(fab.layers)

    def test_chinese_export_names_are_recognized(self):
        self.assertEqual(
            gerber.guess_layer("Gerber_x_1_顶层线路.gbr"), gerber.COPPER_TOP
        )
        self.assertEqual(
            gerber.guess_layer("Gerber_x_2_底层丝印.gbr"), gerber.SILK_BOTTOM
        )
        self.assertEqual(gerber.guess_layer("Gerber_x_3_板框.gbr"), gerber.OUTLINE)
        self.assertEqual(gerber.guess_layer("x.GTS"), gerber.MASK_TOP)
        self.assertEqual(gerber.guess_layer("readme.md"), "")

    def test_excellon_holes_and_tools(self):
        holes, inch = gerber.parse_excellon(DRILL)
        self.assertFalse(inch)
        self.assertEqual(len(holes), 3)
        self.assertAlmostEqual(holes[0][0], 10.0, places=3)
        self.assertAlmostEqual(holes[0][1], 20.0, places=3)
        self.assertAlmostEqual(holes[0][2], 0.3, places=3)
        self.assertAlmostEqual(holes[1][0], 30.0, places=3)
        self.assertAlmostEqual(holes[2][2], 0.8, places=3)

    def test_excellon_inch_tools_and_coordinates_are_millimeters(self):
        text = """M48
INCH,LZ,00.0000
T1C0.025
%
T1
X010000Y020000
M30
"""
        holes, inch = gerber.parse_excellon(text)
        self.assertTrue(inch)
        self.assertAlmostEqual(holes[0][0], 25.4, places=4)
        self.assertAlmostEqual(holes[0][1], 50.8, places=4)
        self.assertAlmostEqual(holes[0][2], 0.635, places=4)

    def test_excellon_metric_decimal_format_uses_declared_precision(self):
        text = """M48
METRIC,LZ,000.0000
T1C0.300
%
T1
X010000Y020000
M30
"""
        holes, inch = gerber.parse_excellon(text)

        self.assertFalse(inch)
        self.assertAlmostEqual(holes[0][0], 1.0, places=4)
        self.assertAlmostEqual(holes[0][1], 2.0, places=4)
        self.assertAlmostEqual(holes[0][2], 0.3, places=4)

    def test_excellon_metric_trailing_zero_suppression(self):
        text = """M48
METRIC,TZ,3:3
T1C0.300
%
T1
X01000Y02000
X010000Y020000
M30
"""
        holes, inch = gerber.parse_excellon(text)

        self.assertFalse(inch)
        self.assertAlmostEqual(holes[0][0], 10.0, places=4)
        self.assertAlmostEqual(holes[0][1], 20.0, places=4)
        self.assertAlmostEqual(holes[1][0], 10.0, places=4)
        self.assertAlmostEqual(holes[1][1], 20.0, places=4)

    def test_excellon_omitted_axes_survive_zero_and_tool_changes(self):
        text = "M48\nMETRIC,LZ,3:3\nT1C0.4\nT2C0.8\n%\nT1\nX-2000Y3000\nX0\nY-500\nT2\nY0\nX1000\nM30"
        holes, _ = gerber.parse_excellon(text)
        self.assertEqual(holes, [(-2, 3, 0.4), (0, 3, 0.4), (0, -0.5, 0.4),
                                 (0, 0, 0.8), (1, 0, 0.8)])

    def test_g85_slot_and_profile_cutout_share_the_board_origin(self):
        outline = ("%FSLAX23Y23*%%MOMM*%G36*X-5000Y-2000D02*X15000D01*Y8000D01*"
                   "X-5000D01*Y-2000D01*G37*G36*X8000Y0D02*X9000D01*Y1000D01*"
                   "X8000D01*Y0D01*G37*")
        drill = "M48\nMETRIC,LZ,3:3\nT1C2\n%\nT1\nX-3000Y2000\nX-2000G85X2000\nY0\nM30"
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "slots.zip"
            with zipfile.ZipFile(path, "w") as archive:
                archive.writestr("slots.drl", drill)
                archive.writestr("edge.gko", outline)
            fab = gerber.load_fab(path)
        self.assertEqual((fab.origin_x, fab.origin_y, fab.width, fab.height), (-5, -2, 20, 10))
        self.assertEqual(fab.drills, [(2, 4, 2), (7, 2, 2)])
        self.assertEqual(len(fab.holes), 2)
        square, slot = sorted(fab.holes, key=len)
        self.assertEqual(set(square), {(13, 2), (14, 2), (14, 3), (13, 3)})
        self.assertEqual(gerber._outline_bbox(slot), (2, 3, 8, 5))
        self.assertAlmostEqual(abs(gerber._area(slot)), 8 + math.pi, delta=0.005)
        self.assertTrue(gerber._point_in(slot, (5, 4)))
        self.assertFalse(gerber._point_in(slot, (2.15, 3.15)))

    def test_diagonal_inch_slot_alone_has_full_cutter_bounds(self):
        text = "M48\nINCH,LZ,00.0000\nT1C0.1\n%\nT1\nG85X-0.3Y0.4\nM30"
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "slot.drl"
            path.write_text(text, encoding="ascii")
            fab = gerber.load_fab(path)
        self.assertFalse(fab.drills)
        self.assertTrue(fab.has(gerber.DRILL))
        self.assertEqual(len(fab.holes), 1)
        for value, expected in zip((fab.origin_x, fab.origin_y, fab.width, fab.height),
                                   (-8.89, -1.27, 10.16, 12.7)):
            self.assertAlmostEqual(value, expected)

    def test_overlapping_drill_files_merge_only_identical_round_holes(self):
        header = "M48\nMETRIC,LZ,3:3\nT1C0.3\nT2C0.8\n%\nT1\n"
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "drills.zip"
            with zipfile.ZipFile(path, "w") as archive:
                archive.writestr("board.gko", OUTLINE)
                archive.writestr("all.drl", header + "X1001Y2000\nT2\nX1001Y2000\nM30")
                archive.writestr("vias.drl", header + "X+1.001Y2.\nX1.002\nM30")
            fab = gerber.load_fab(path)
        self.assertEqual(len(fab.drills), 3)
        self.assertEqual(fab.drills, [(1.001, 2, 0.3), (1.001, 2, 0.8), (1.002, 2, 0.3)])

    def test_bbox_without_outline_includes_flashes_from_every_layer(self):
        top = gerber.parse_gerber(
            "%FSLAX46Y46*%%MOMM*%%ADD10C,2.000*%D10*X10000000Y20000000D03*",
            gerber.COPPER_TOP,
        )
        bottom = gerber.parse_gerber(
            "%FSLAX46Y46*%%MOMM*%%ADD10R,4.000X2.000*%D10*"
            "X30000000Y25000000D03*",
            gerber.COPPER_BOTTOM,
        )
        fab = gerber.Fabrication(
            layers={gerber.COPPER_TOP: top, gerber.COPPER_BOTTOM: bottom}
        )
        gerber._finish(fab)

        self.assertAlmostEqual(fab.width, 23.0, places=3)
        self.assertAlmostEqual(fab.height, 7.0, places=3)
        self.assertAlmostEqual(fab.layers[gerber.COPPER_TOP].flashes[0][0], 1.0)

    def test_zip_gives_size_layers_and_drills(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = _zip(Path(tmp) / "fab.zip")
            fab = gerber.load_fab(path)
        self.assertAlmostEqual(fab.width, 50.0, places=2)
        self.assertAlmostEqual(fab.height, 30.0, places=2)
        self.assertEqual(len(fab.outline), 4)
        self.assertTrue(fab.has(gerber.COPPER_TOP))
        self.assertTrue(fab.has(gerber.SILK_TOP))
        self.assertEqual(len(fab.drills), 3)
        self.assertAlmostEqual(fab.drills[0][0], 10.0, places=3)
        self.assertIn("50×30 mm", fab.summary())

    def test_coordinates_are_moved_to_the_origin(self):
        """板框不在原点时（很多导出从 100,100 开始）也要归零，否则画到框外。"""
        shifted = (
            OUTLINE.replace("X0Y", "X100000000Y")
            .replace("X50000000Y", "X150000000Y")
            .replace("Y0", "Y100000000")
            .replace("Y30000000", "Y130000000")
        )
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "fab.zip"
            with zipfile.ZipFile(path, "w") as archive:
                archive.writestr("board.GKO", shifted)
            fab = gerber.load_fab(path)
        self.assertAlmostEqual(fab.width, 50.0, places=2)
        self.assertAlmostEqual(fab.height, 30.0, places=2)
        self.assertAlmostEqual(fab.origin_x, 100.0, places=2)
        self.assertAlmostEqual(fab.origin_y, 100.0, places=2)
        xs = [x for x, _y in fab.outline]
        ys = [y for _x, y in fab.outline]
        self.assertAlmostEqual(min(xs), 0.0, places=2)
        self.assertAlmostEqual(min(ys), 0.0, places=2)

    def test_directory_and_single_file_also_load(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "board.GKO").write_text(OUTLINE, encoding="utf-8")
            (root / "board.GTL").write_text(COPPER, encoding="utf-8")
            fab = gerber.load_fab(root)
            self.assertAlmostEqual(fab.width, 50.0, places=2)
            single = gerber.load_fab(root / "board.GKO")
        self.assertEqual(len(single.outline), 4)

    def test_only_flying_probe_basename_yields_positions_in_raw_mm(self):
        payload = json.dumps({"lengthUnit": "mm", "components": {
            "fields": ["COMPONENT_NAME", "LAYER", "X_COORDINATE", "Y_COORDINATE", "ANGLE"],
            "rows": [["U7", "B", -3, 5, 45]],
        }}).encode("utf-16")
        outline = "%FSLAX23Y23*%%MOMM*%G36*X-5000Y1000D02*X1000D01*Y6000D01*X-5000D01*G37*"
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "probe.zip"
            with zipfile.ZipFile(path, "w") as archive:
                archive.writestr("board.gko", outline)
                archive.writestr("other-FlyingProbeTesting.json", payload)
                archive.writestr("report/FLYINGprobeTESTING.JSON", payload)
            fab = gerber.load_fab(path)
        self.assertEqual((fab.origin_x, fab.origin_y), (-5, 1))
        self.assertEqual([(p.ref, p.x, p.y, p.rotation, p.side) for p in fab.positions],
                         [("U7", -3, 5, 45, "bottom")])
        self.assertFalse(gerber.Fabrication().positions)

    @unittest.skipUnless(LOCAL_FAB.is_file(), "本地未安装该样板包")
    def test_local_board_reference_geometry(self):
        fab = gerber.load_fab(LOCAL_FAB)  # 只读；仓库不带用户的制版文件
        self.assertEqual(fab.summary().split(" · ")[0], "80.005×22.731 mm")
        for value, expected in zip((fab.origin_x, fab.origin_y, fab.width, fab.height),
                                   (-80.005, -11.731, 80.005, 22.731)):
            self.assertAlmostEqual(value, expected)
        self.assertEqual(set(fab.layers), {gerber.OUTLINE, gerber.DRILL, gerber.COPPER_TOP,
                         gerber.COPPER_BOTTOM, gerber.MASK_TOP, gerber.MASK_BOTTOM,
                         gerber.SILK_TOP, gerber.SILK_BOTTOM})
        self.assertEqual(Counter(d for _, _, d in fab.drills), {0.305: 162, 2.2: 7})
        slots = sorted(tuple(round(n, 5) for n in gerber._outline_bbox(h)) for h in fab.holes)
        self.assertEqual(slots, [(78.02236, 7.17087, 79.52236, 7.67087),
                                 (78.02236, 15.79087, 79.52236, 16.29087)])
        self.assertEqual(Counter(p.side for p in fab.positions), {"top": 37, "bottom": 59})

    def test_arc_is_approximated_by_short_segments(self):
        text = (
            "%FSLAX46Y46*%%MOMM*%%ADD10C,0.200*%D10*\n"
            "X0Y0D02*\nG75*\nG03X10000000Y0D01I5000000J0*\nM02*\n"
        )
        layer = gerber.parse_gerber(text, function=gerber.COPPER_TOP)
        self.assertEqual(len(layer.strokes), 1)
        points = layer.strokes[0][0]
        self.assertGreater(len(points), 30)  # 半圆被折成几十段
        self.assertAlmostEqual(points[0][0], 0.0, places=3)
        self.assertAlmostEqual(points[-1][0], 10.0, places=3)

    def test_x2_component_attribute_is_noticed(self):
        text = COPPER.replace(
            "%ADD10C,0.250*%", "%TO.C,R8*%\n%ADD10C,0.250*%"
        )
        layer = gerber.parse_gerber(text, function=gerber.COPPER_TOP)
        self.assertTrue(layer.has_refdes)

    def test_empty_when_file_is_missing(self):
        fab = gerber.load_fab("nowhere/never.zip")
        self.assertEqual(fab.width, 0.0)
        self.assertTrue(fab.warnings)

    def test_layer_names_are_chinese(self):
        self.assertEqual(gerber.layer_name(gerber.COPPER_TOP), "顶层铜箔")
        self.assertEqual(gerber.layer_name(gerber.SILK_BOTTOM), "底层丝印")


if __name__ == "__main__":
    unittest.main()
