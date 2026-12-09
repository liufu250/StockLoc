try:  # 无头 + 禁弹窗（tests/support.py）：discover 与 py -m tests.xxx 两种跑法都覆盖
    import tests.support  # noqa: F401
except ImportError:
    import support  # noqa: F401

import unittest

import lzokay

from stockloc.ui.printer_hanma import FOOTER, PREFIX, build_payload


class HanmaTest(unittest.TestCase):
    def test_band_is_lzo_and_trimmed(self):
        # 上面 10 行黑、下面 10 行白；底部空白应被裁掉。
        raster = b"\xff" * (20 * 10) + b"\x00" * (20 * 10)
        data = build_payload(raster, 20, 20)

        self.assertTrue(data.startswith(PREFIX))
        self.assertTrue(data.endswith(FOOTER))

        index = len(PREFIX)
        bands = []
        while data[index : index + 4] == b"\x1d\x76\x30\x30":
            width = int.from_bytes(data[index + 4 : index + 6], "little")
            height = int.from_bytes(data[index + 6 : index + 8], "little")
            size = int.from_bytes(data[index + 8 : index + 12], "little")
            raw = lzokay.decompress(data[index + 12 : index + 12 + size], width * height)
            bands.append((width, height, raw))
            index += 12 + size

        self.assertEqual(data[index:], FOOTER)
        self.assertEqual(len(bands), 1)
        self.assertEqual(bands[0][:2], (20, 10))
        self.assertEqual(bands[0][2], b"\xff" * 200)

    def test_blank_payload_has_no_footer(self):
        self.assertEqual(build_payload(b"\x00" * 200, 20, 10), PREFIX)

    def test_default_and_single_copy_contain_one_job(self):
        raster = b"\xff" * 200
        default = build_payload(raster, 20, 10)
        single = build_payload(raster, 20, 10, copies=1)

        self.assertEqual(default, single)
        self.assertEqual(default.count(PREFIX), 1)

    def test_copies_repeat_whole_job(self):
        data = build_payload(b"\xff" * 200, 20, 10, copies=2)
        self.assertEqual(data.count(PREFIX), 2)
        self.assertTrue(data.endswith(FOOTER))


if __name__ == "__main__":
    unittest.main()
