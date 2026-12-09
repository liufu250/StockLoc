import math
import unittest

from stockloc.fab_positions import parse_flying_probe
from stockloc.gerber import Fabrication, Layer, SILK_BOTTOM, SILK_TOP
from stockloc.machine import Placement
from stockloc.ui.gerber_view import placement_marks
from tests.test_fab_positions import sample


class FabFrameTest(unittest.TestCase):
    def setUp(self):
        # Raw placement is at pin 1, not the physical center of this bottom IC.
        self.fab = Fabrication(origin_x=-20, origin_y=-8, width=40, height=20)
        self.fab.positions = parse_flying_probe(sample(
            [[180, 3, 'U7', -7, 'B'], [90, 2, 'R62', -6, 'B']],
            [[0.4, -7, 0, 'U7_1', 3, 0.4], [0.4, -9, 0, 'U7_8', 1, 0.4],
             [0.4, -6, 0, 'R62_1', 2, 0.4]]))

    def test_chamfered_silk_wins_over_pads_and_stays_out_of_neighbor(self):
        # Split at D02/D01 boundaries, including a clipped pin-1 corner.
        pts = [(10.7, 8.7), (13.3, 8.7), (13.3, 11.1), (13.1, 11.3), (10.7, 11.3)]
        strokes = [([a, b], .1) for a, b in zip(pts, pts[1:] + pts[:1])]
        self.fab.layers[SILK_BOTTOM] = Layer(strokes=strokes[::-1])
        chip, resistor = placement_marks(self.fab.positions, self.fab)
        for actual, expected in zip((chip.x, chip.y, chip.width, chip.height), (12, 10, 2.6, 2.6)):
            self.assertAlmostEqual(actual, expected)
        self.assertAlmostEqual(resistor.width, .4)
        self.assertAlmostEqual(resistor.x, 14)

    def test_unrelated_or_opposite_side_lines_do_not_override_the_pad_envelope(self):
        box = [(10.6, 8.6), (13.4, 8.6), (13.4, 11.4), (10.6, 11.4)]
        self.fab.layers[SILK_TOP] = Layer(strokes=[(box + box[:1], .1)])
        # Three body edges plus an unrelated long line at the missing edge.
        self.fab.layers[SILK_BOTTOM] = Layer(strokes=[(box, .1), ([(10.6, 1), (10.6, 18)], .1)])
        chip, _ = placement_marks(self.fab.positions, self.fab)
        for actual, expected in zip((chip.x, chip.y, chip.width, chip.height), (12, 10, 2.4, 2.4)):
            self.assertAlmostEqual(actual, expected)

    def test_four_separated_rotated_corners_make_one_frame(self):
        angle = math.radians(35)
        def xy(u, v):
            return (16 + u * math.cos(angle) - v * math.sin(angle),
                    12 + u * math.sin(angle) + v * math.cos(angle))
        corners = [([xy(sx * 1.6, sy * 1.2), xy(sx * 2, sy * 1.2),
                     xy(sx * 2, sy * .8)], .12) for sx in (-1, 1) for sy in (-1, 1)]
        self.fab.layers[SILK_TOP] = Layer(strokes=corners)
        cpl = Placement('U1', x=-4, y=4, side='top', rotation=35, footprint='IC_L3-W2')
        mark, = placement_marks([cpl], self.fab)
        self.assertAlmostEqual(mark.width, 4)
        self.assertAlmostEqual(mark.height, 2.4)
        self.assertEqual(mark.rotation, 35)

    def test_cpl_preserves_value_and_uses_only_matching_probe_pads(self):
        cpl = Placement('u7', value='ABC', x=-7, y=3, side='bottom', rotation=180)
        mark, = placement_marks([cpl], self.fab)
        self.assertIn('ABC', mark.detail)
        self.assertAlmostEqual(mark.x, 12)
        self.assertAlmostEqual(mark.width, 2.4)
        cpl = Placement('u7', x=-15, y=1, side='bottom', footprint='0402')
        mark, = placement_marks([cpl], self.fab)
        self.assertEqual((mark.x, mark.y, mark.width), (5, 9, 1))

    def test_common_frame_enclosing_another_part_is_not_claimed(self):
        self.fab.layers[SILK_BOTTOM] = Layer(strokes=[
            ([(8.5, 8), (15.5, 8), (15.5, 12), (8.5, 12), (8.5, 8)], .15)])
        chip, _ = placement_marks(self.fab.positions, self.fab)
        self.assertAlmostEqual(chip.width, 2.4)

    def test_rounded_smd_outline_is_not_confused_with_pin_extent(self):
        # Radius .15 mm; horizontal and vertical tangents meet via a quarter arc.
        segs = [([(4.15, y), (5.85, y)], .15) for y in (3.5, 4.5)]
        segs += [([(x, 3.65), (x, 4.35)], .15) for x in (4, 6)]
        self.fab.layers[SILK_TOP] = Layer(strokes=segs)
        mark, = placement_marks([Placement('C1', x=-15, y=-4, side='top', footprint='0402')], self.fab)
        self.assertEqual((mark.x, mark.y, mark.width, mark.height), (5, 4, 2, 1))
