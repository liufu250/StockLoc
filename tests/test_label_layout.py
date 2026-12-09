try:
    import tests.support  # noqa: F401
except ImportError:
    import support  # noqa: F401

import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from PySide6.QtCore import QSettings, QRectF
from PySide6.QtGui import QColor, QImage, QPainter
from PySide6.QtWidgets import QApplication

from stockloc.store import Slot
from stockloc.ui.label import (
    DEFAULT_PAPER_PROFILE,
    _prepare_usb_image,
    draw_label,
    label_template_key,
    LabelPanel,
    load_paper_profiles,
    render_label_gray,
    save_paper_profiles,
)

_APP = QApplication.instance() or QApplication([])


class LabelLayoutTest(unittest.TestCase):
    def setUp(self):
        self.slot = Slot(
            box_id=1,
            box="B",
            cols=10,
            blocks=1,
            row=0,
            col=0,
            pn="100K",
            qty=1,
            name="贴片电阻",
            note="1%",
            spec="0402",
            lcsc="C123456",
        )

    def test_wide_label_uses_large_pn_and_lower_spec_band(self):
        image = QImage(400, 200, QImage.Format_Grayscale8)
        image.fill(255)
        painter = QPainter(image)
        draw_label(painter, QRectF(0, 0, 400, 200), self.slot)
        painter.end()

        stride = image.bytesPerLine()
        pixels = bytes(image.constBits())
        row_ink = [
            any(pixels[y * stride + x] < 128 for x in range(image.width()))
            for y in range(image.height())
        ]
        top = [y for y in range(10, 128) if row_ink[y]]
        bottom = [y for y in range(132, 196) if row_ink[y]]

        self.assertTrue(top)
        self.assertTrue(bottom)
        self.assertGreater(len(top), len(bottom))

    def test_usb_compensation_mirrors_only_left_and_right(self):
        source = QImage(3, 2, QImage.Format_Grayscale8)
        values = ((0, 64, 255), (255, 128, 0))
        for y, row in enumerate(values):
            for x, value in enumerate(row):
                source.setPixelColor(x, y, QColor(value, value, value))

        result = _prepare_usb_image(source, "auto")

        self.assertEqual(
            [[result.pixelColor(x, y).red() for x in range(3)] for y in range(2)],
            [[255, 64, 0], [0, 128, 255]],
        )

    def test_20x10_raster_has_physical_proportion(self):
        image = render_label_gray(self.slot, 160, 80, 203)
        self.assertEqual((image.width(), image.height()), (160, 80))

    def test_templates_and_optional_sequence_change_render(self):
        spec = render_label_gray(self.slot, 320, 160, 203, template="pn_spec")
        lcsc = render_label_gray(self.slot, 320, 160, 203, template="pn_lcsc")
        full = render_label_gray(self.slot, 320, 160, 203, template="full")
        numbered = render_label_gray(
            self.slot, 320, 160, 203, template="pn_spec", show_sequence=True
        )

        self.assertNotEqual(bytes(spec.constBits()), bytes(lcsc.constBits()))
        self.assertNotEqual(bytes(spec.constBits()), bytes(full.constBits()))
        self.assertNotEqual(bytes(spec.constBits()), bytes(numbered.constBits()))
        self.assertEqual(label_template_key("unknown"), "pn_spec")

    def test_selected_template_and_sequence_reach_both_bitmap_printers(self):
        from stockloc.ui.printer_hanma import build_job as build_hanma_job
        from stockloc.ui.printer_hprt import build_job as build_tspl_job

        with (
            patch(
                "stockloc.ui.printer_hanma.render_mono",
                return_value=(b"\xff", 1, 1),
            ) as hanma_render,
            patch(
                "stockloc.ui.printer_hanma.build_payload",
                return_value=b"hanma",
            ) as hanma_payload,
        ):
            build_hanma_job(
                self.slot, 20, 10, template="pn_lcsc", show_sequence=True
            )
            self.assertEqual(hanma_render.call_args.kwargs["template"], "pn_lcsc")
            self.assertTrue(hanma_render.call_args.kwargs["show_sequence"])
            hanma_payload.assert_called_once()

        with patch(
            "stockloc.ui.printer_hprt.render_mono", return_value=(b"\xff", 1, 1)
        ) as tspl_render:
            build_tspl_job(self.slot, 20, 10, template="full", show_sequence=True)
            self.assertEqual(tspl_render.call_args.kwargs["template"], "full")
            self.assertTrue(tspl_render.call_args.kwargs["show_sequence"])

    def test_paper_profiles_round_trip_and_reject_bad_sizes(self):
        with tempfile.TemporaryDirectory() as directory:
            settings = QSettings(
                str(Path(directory) / "label.ini"), QSettings.IniFormat
            )
            settings.setValue(
                "paper_profiles",
                json.dumps(
                    [
                        {
                            "name": "20×15 mm",
                            "width_mm": 20,
                            "height_mm": 15,
                            "gap_mm": 3,
                        },
                        {
                            "name": "bad",
                            "width_mm": 200,
                            "height_mm": 10,
                            "gap_mm": 2,
                        },
                    ]
                ),
            )

            profiles = load_paper_profiles(settings)
            self.assertEqual(profiles[0]["name"], DEFAULT_PAPER_PROFILE["name"])
            self.assertEqual(
                [(p["name"], p["width_mm"], p["height_mm"], p["gap_mm"]) for p in profiles[1:]],
                [("20×15 mm", 20.0, 15.0, 3.0)],
            )

            save_paper_profiles(settings, profiles[1:])
            self.assertEqual(len(load_paper_profiles(settings)), 2)

    def test_panel_preserves_legacy_custom_dimensions(self):
        with tempfile.TemporaryDirectory() as directory:
            settings = QSettings(
                str(Path(directory) / "label.ini"), QSettings.IniFormat
            )
            settings.setValue("width", 20)
            settings.setValue("height", 15)
            settings.setValue("gap", 2)
            settings.setValue("transport", "usb")
            settings.setValue(
                "paper_profiles",
                json.dumps(
                    [
                        {
                            "name": "30×15 标签",
                            "width_mm": 30,
                            "height_mm": 15,
                            "gap_mm": 3,
                        }
                    ]
                ),
            )
            settings.setValue("paper_profile_name", "30×15 标签")

            with patch("stockloc.ui.label.QSettings", return_value=settings):
                panel = LabelPanel(self.slot)
                self.assertEqual(
                    (panel.width_box.value(), panel.height_box.value(), panel.gap_box.value()),
                    (30, 15, 3),
                )
                panel.paper_profile_combo.setCurrentIndex(0)
                self.assertEqual(
                    (panel.width_box.value(), panel.height_box.value(), panel.gap_box.value()),
                    (20, 10, 2),
                )
                panel.close()


if __name__ == "__main__":
    unittest.main()