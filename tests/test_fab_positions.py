import json
import math
import unittest
from dataclasses import FrozenInstanceError

from stockloc.fab_positions import parse_flying_probe


# Deliberately not the column order used in the real export.
COMP = ['ANGLE', 'Y_COORDINATE', 'COMPONENT_NAME', 'X_COORDINATE', 'LAYER']
PIN = ['PAD_SIZEY', 'PIN_X', 'PAD_ANGLE', 'PIN_NAME', 'PIN_Y', 'PAD_SIZEX']


def sample(rows, pins=(), unit='mm', fields=COMP, pin_fields=PIN):
    return json.dumps({'lengthUnit': unit, 'components': {'fields': fields, 'rows': rows},
                       'pins': {'fields': pin_fields, 'rows': pins}}).encode()


class FlyingProbeTest(unittest.TestCase):
    def test_mil_bottom_keeps_raw_origin_and_angle(self):
        pos, = parse_flying_probe(sample([[90, 200, 'R1', -100, 'B']],
                                          [[10, -100, 90, 'R1_1', 220, 30]], 'mil'))
        self.assertEqual((pos.ref, pos.side, pos.rotation), ('R1', 'bottom', 90))
        for actual, mil in ((pos.x, -100), (pos.y, 200), (pos.width, 30), (pos.height, 10),
                            (pos.pad_center[0], -100), (pos.pad_center[1], 220)):
            self.assertAlmostEqual(actual, mil * 0.0254)
        with self.assertRaises(FrozenInstanceError):
            pos.x = 0

    def test_pin_owner_is_exact_and_split_at_last_underscore(self):
        positions = parse_flying_probe(sample(
            [[0, 0, ref, 0, 'T'] for ref in ('R1', 'R10', 'R1_A')],
            [[1, 0, 0, ref + '_1', 0, w] for ref, w in [('R1', 1), ('R10', 8), ('R1_A', 3)]]))
        self.assertEqual([(p.ref, p.width, p.side) for p in positions],
                         [('R1', 1, 'top'), ('R10', 8, 'top'), ('R1_A', 3, 'top')])

    def test_oblique_pad_is_projected_relative_to_component(self):
        pos, = parse_flying_probe(sample([[30, 0, 'U1', 0, 'T']], [[2, 0, 75, 'U1_1', 0, 4]]))
        self.assertAlmostEqual(pos.width, 6 / math.sqrt(2))
        self.assertAlmostEqual(pos.height, 6 / math.sqrt(2))

    def test_repeated_ref_at_different_origins_does_not_merge_both_copies_pads(self):
        positions = parse_flying_probe(sample([[0, 2, 'U7', 3, 'B'], [0, 2, 'U7', 53, 'B']],
            [[1, 3, 0, 'U7_1', 2, 1], [1, 53, 0, 'U7_1', 2, 1]]))
        self.assertEqual([(p.x, p.pad_center) for p in positions], [(3, None), (53, None)])

    def test_unknown_unit_or_incomplete_components_are_not_guessed(self):
        row = [0, 2, 'D1', 3, 'T']
        for data in (b'bad json', b'null', sample([row], unit='pixels'),
                     sample([row], fields=COMP[:-1]), sample([row[:-1]])):
            with self.subTest(data=data):
                self.assertEqual(parse_flying_probe(data), [])

    def test_bad_component_rows_do_not_create_positions_at_zero(self):
        rows = [[0, 0, 'C1', 0, 'T'], [0, 0, 'C2', 'NaN', 'B'], [False, 0, 'C3', 4, 'T'],
                [0, '1e999', 'C4', 0, 'B'], [0, 0, 'C5', 0, '?'], [None, 0, 'C6', 9, 'T']]
        self.assertEqual([p.ref for p in parse_flying_probe(sample(rows))], ['C1'])

    def test_no_usable_pads_preserve_center_with_default_box(self):
        rows = [[0, 7, 'U1', -3, 'T']]
        for pins, fields in [([], PIN), ([[2, 0, 0, 'U1_1', 0]], PIN[:-1]),
                             ([[2, 'inf', 0, 'U1_1', 0, 1], [2, 0, 0, 'U1_2', 0, -1]], PIN)]:
            with self.subTest(pins=pins):
                pos, = parse_flying_probe(sample(rows, pins, pin_fields=fields))
                self.assertEqual((pos.x, pos.y, pos.width, pos.height), (-3, 7, 1.6, 1.0))
                self.assertIsNone(pos.pad_center)
