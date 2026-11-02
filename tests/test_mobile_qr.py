"""手机扫码配对：二维码载荷、图片尺寸/静区、缺 segno 时降级、保存 PNG。

载荷格式（与手机端约定，别改）：
stockloc://pair?host=<urlquote(主地址)>&alt=<urlquote(备用域名)>&code=<6 位码>&v=1
alt 可选；手机端不认识就忽略。
"""

from __future__ import annotations

try:  # 无头 + 禁弹窗（tests/support.py）：discover 与 py -m tests.xxx 两种跑法都覆盖
    import tests.support  # noqa: F401
except ImportError:
    import support  # noqa: F401

import tempfile
import unittest
from pathlib import Path
from unittest.mock import PropertyMock, patch
from urllib.parse import quote

from PySide6.QtGui import QImage
from PySide6.QtWidgets import QApplication

from stockloc.mobile.app import MobileApp
from stockloc.store import Store
from stockloc.ui import mobile_dialog
from stockloc.ui.mobile_dialog import (
    QR_MIN_PIXELS,
    QR_QUIET_PX,
    pair_payload,
    pair_qr_image,
)

_app = QApplication.instance() or QApplication([])

PAYLOAD_HTTP = (
    "stockloc://pair?host=http%3A%2F%2Fstockloc.local%3A8760&code=482913&v=1"
)
PAYLOAD_IP_ALT = (
    "stockloc://pair?host=http%3A%2F%2F192.168.1.9%3A8760"
    "&alt=http%3A%2F%2Fstockloc.local%3A8760&code=482913&v=1"
)


def _matrix(payload: str):
    """用同一个 segno 参数取矩阵，用来核对图片里的黑白块。"""
    import segno

    return segno.make(payload, error="m", micro=False).matrix


class PayloadTest(unittest.TestCase):
    def test_http_payload_is_exact(self):
        self.assertEqual(
            pair_payload("http://stockloc.local:8760", "482913"), PAYLOAD_HTTP
        )

    def test_https_payload_is_exact(self):
        self.assertEqual(
            pair_payload("https://mybox.local:8761", "000001"),
            "stockloc://pair?host=https%3A%2F%2Fmybox.local%3A8761"
            "&code=000001&v=1",
        )

    def test_alt_field_is_optional_and_follows_host(self):
        # 主地址 IP + 备用域名：alt 在 host 之后、code 之前，值同样要 urlencode。
        self.assertEqual(
            pair_payload(
                "http://192.168.1.9:8760", "482913", "http://stockloc.local:8760"
            ),
            PAYLOAD_IP_ALT,
        )
        # alt 不合法就整个省略，不能生成一张手机解析不了的二维码。
        for alt in ("", None, "stockloc.local:8760", "ftp://x:1"):
            self.assertEqual(
                pair_payload("http://stockloc.local:8760", "482913", alt),
                PAYLOAD_HTTP,
                alt,
            )

    def test_alt_change_changes_payload_even_if_host_is_same(self):
        first = pair_payload(
            "http://192.168.1.9:8760", "482913", "http://stockloc.local:8760"
        )
        second = pair_payload(
            "http://192.168.1.9:8760", "482913", "http://mybox.local:8760"
        )
        self.assertNotEqual(first, second)
        self.assertIn("alt=", second)

    def test_port_change_changes_payload(self):
        first = pair_payload("http://stockloc.local:8760", "482913")
        second = pair_payload("http://stockloc.local:8761", "482913")
        self.assertNotEqual(first, second)
        self.assertIn("8761", second)

    def test_path_and_trailing_slash_are_stripped(self):
        for raw in (
            "http://stockloc.local:8760/",
            "http://stockloc.local:8760/api/ping",
            "  http://stockloc.local:8760/cert.crt  ",
        ):
            self.assertEqual(pair_payload(raw, "482913"), PAYLOAD_HTTP, raw)

    def test_illegal_origin_falls_back_to_empty(self):
        for raw in (
            "",
            "   ",
            None,
            "stockloc.local:8760",  # 没有 scheme
            "ftp://stockloc.local:21",
            "http://stockloc.local",  # 没有端口
            "http://:8760",  # 没有主机
            "http://stockloc.local:99999",  # 端口越界
            "http://user:pw@stockloc.local:8760",
            "://坏地址",
        ):
            self.assertEqual(pair_payload(raw, "482913"), "", raw)

        # 地址合法但码不对：同样不给载荷，免得画一张扫了也没用的二维码。
        for code in ("", "12345", "1234567", "abcdef", "１２３４５６", None):
            self.assertEqual(
                pair_payload("http://stockloc.local:8760", code), "", code
            )


class QrImageTest(unittest.TestCase):
    def test_image_is_integer_scaled_with_eight_px_quiet_zone(self):
        image = pair_qr_image(PAYLOAD_HTTP)
        self.assertIsNotNone(image)
        matrix = _matrix(PAYLOAD_HTTP)
        modules = len(matrix)
        side = image.width()
        self.assertEqual(side, image.height())
        self.assertGreaterEqual(side, QR_MIN_PIXELS)

        scale = (side - 2 * QR_QUIET_PX) // modules
        self.assertGreaterEqual(scale, 1)
        self.assertEqual(side, modules * scale + 2 * QR_QUIET_PX)

        # 静区 8 像素，四边纯白。
        white = 0xFFFFFFFF
        for i in range(side):
            for j in range(QR_QUIET_PX):
                self.assertEqual(image.pixel(i, j), white)
                self.assertEqual(image.pixel(i, side - 1 - j), white)
                self.assertEqual(image.pixel(j, i), white)
                self.assertEqual(image.pixel(side - 1 - j, i), white)

        # 静区之后立刻就是第一个模块，且每个模块按整数倍对齐、整块实心。
        black = 0xFF000000
        for row in range(modules):
            for col in range(modules):
                expected = black if matrix[row][col] else white
                x0 = QR_QUIET_PX + col * scale
                y0 = QR_QUIET_PX + row * scale
                for dx in (0, scale - 1):
                    for dy in (0, scale - 1):
                        self.assertEqual(
                            image.pixel(x0 + dx, y0 + dy), expected, (row, col)
                        )

    def test_empty_payload_or_missing_segno_returns_none(self):
        self.assertIsNone(pair_qr_image(""))
        with patch.object(mobile_dialog, "_segno", None):
            self.assertIsNone(pair_qr_image(PAYLOAD_HTTP))


class _PanelBase(unittest.TestCase):
    """真服务 + offscreen 面板；不 show()、不弹框。"""

    tls = False

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.store = Store(self.root / "stock.db")
        self.service = MobileApp(self.store, root=self.root, port=0, tls=self.tls)
        self.service.start()
        self.addCleanup(self._teardown)

    def _teardown(self):
        self.service.stop()
        self.store.conn.close()

    def dialog(self, service=None):
        old = mobile_dialog._SERVICE
        mobile_dialog._SERVICE = service or self.service
        self.addCleanup(setattr, mobile_dialog, "_SERVICE", old)
        panel = mobile_dialog.MobileDialog(self.store)
        self.addCleanup(panel.deleteLater)
        return panel


class PanelQrTest(_PanelBase):
    def expected_payload(self, code: str, service=None) -> str:
        service = service or self.service
        return pair_payload(service.primary_url, code, service.alt_url)

    def test_payload_follows_primary_url_and_shows_qr(self):
        panel = self.dialog()
        code, _left = self.service.pairing_code()
        self.assertTrue(code)
        self.assertEqual(panel.qr_payload, self.expected_payload(code))
        self.assertEqual(
            panel.qr_payload,
            pair_payload(
                self.service.primary_url, code, self.service.alt_url
            ),
        )

        self.assertFalse(panel.qr_label.isHidden())
        pixmap = panel.qr_label.pixmap()
        self.assertIsNotNone(pixmap)
        self.assertGreaterEqual(pixmap.width(), QR_MIN_PIXELS)
        self.assertTrue(panel.save_qr_btn.isEnabled())
        # 6 位码与倒计时仍在文字区。
        self.assertEqual(panel.code_label.text(), f"{code[:3]} {code[3:]}")
        self.assertIn("后失效", panel.code_left.text())

    def test_payload_host_is_lan_ip_and_alt_is_domain(self):
        with patch(
            "stockloc.mobile.app.lan_ipv4_addresses", return_value=["10.1.2.3"]
        ):
            panel = self.dialog()
            code = self.service.pairing_code()[0]
            payload = panel.qr_payload
        self.assertEqual(
            payload,
            f"stockloc://pair?host={quote(f'http://10.1.2.3:{self.service.port}', safe='')}"
            f"&alt={quote(f'http://stockloc.local:{self.service.port}', safe='')}"
            f"&code={code}&v=1",
        )
        self.assertIn("host=http%3A%2F%2F10.1.2.3", payload)
        self.assertIn("alt=http%3A%2F%2Fstockloc.local", payload)

    def test_port_change_rebuilds_payload(self):
        panel = self.dialog()
        first = panel.qr_payload
        with patch.object(MobileApp, "port", new_callable=PropertyMock) as prop:
            prop.return_value = 9999
            panel._refresh_code()
            second = panel.qr_payload
        self.assertNotEqual(first, second)
        self.assertIn("9999", second)
        self.assertIn("alt=", second)

    def test_domain_change_rebuilds_payload(self):
        panel = self.dialog()
        first = panel.qr_payload
        with patch.object(
            MobileApp, "alt_url", new_callable=PropertyMock
        ) as prop:
            prop.return_value = f"http://newbox.local:{self.service.port}"
            panel._refresh_code()
            second = panel.qr_payload
        self.assertNotEqual(first, second)
        self.assertIn("alt=http%3A%2F%2Fnewbox.local", second)

    def test_ip_change_rebuilds_payload_and_image(self):
        with patch(
            "stockloc.mobile.app.lan_ipv4_addresses", return_value=["10.0.0.5"]
        ):
            panel = self.dialog()
            first = panel.qr_payload
            first_image = panel._qr_image.copy()
            self.assertIn("10.0.0.5", first)

            with patch(
                "stockloc.mobile.app.lan_ipv4_addresses", return_value=["10.0.0.9"]
            ):
                panel._refresh_code()
                second = panel.qr_payload
                second_image = panel._qr_image

        self.assertNotEqual(first, second)
        self.assertIn("10.0.0.9", second)
        self.assertNotEqual(first_image, second_image)
        self.assertEqual(second_image, pair_qr_image(second))
        self.assertEqual(panel._qr_key[0], second)

    def test_refresh_rebuilds_payload_and_image(self):
        panel = self.dialog()
        old_payload = panel.qr_payload
        old_code = self.service.pairing_code()[0]
        old_image = panel._qr_image.copy()

        # 极小概率新码与旧码撞车：撞了就再换一次。
        for _ in range(5):
            panel.refresh_code_btn.click()
            if self.service.pairing_code()[0] != old_code:
                break

        code = self.service.pairing_code()[0]
        self.assertNotEqual(code, old_code)
        self.assertNotEqual(panel.qr_payload, old_payload)
        self.assertEqual(panel.qr_payload, self.expected_payload(code))
        self.assertIn(f"code={code}", panel.qr_payload)
        # 图片也跟着重建，而不是只改了文字。
        self.assertNotEqual(panel._qr_image, old_image)
        self.assertEqual(panel._qr_image, pair_qr_image(panel.qr_payload))

    def test_timer_tick_does_not_rebuild_when_nothing_changed(self):
        panel = self.dialog()
        image = panel._qr_image
        panel._refresh_code()  # 倒计时每秒都会调它
        self.assertIs(panel._qr_image, image)

    def test_save_png_writes_expected_size(self):
        panel = self.dialog()
        target = self.root / "pair_out"  # 故意不带后缀，应自动补 .png
        with patch(
            "stockloc.ui.mobile_dialog.QFileDialog.getSaveFileName",
            return_value=(str(target), "PNG 图片 (*.png)"),
        ):
            self.assertTrue(panel._save_qr())

        saved = self.root / "pair_out.png"
        self.assertTrue(saved.is_file())
        image = QImage(str(saved))
        self.assertFalse(image.isNull())
        self.assertEqual((image.width(), image.height()), (
            panel._qr_image.width(),
            panel._qr_image.height(),
        ))
        self.assertGreaterEqual(image.width(), QR_MIN_PIXELS)
        # 存下来的 PNG 静区也是 8 像素纯白，边框不能压到模块。
        for i in range(image.width()):
            for j in range(QR_QUIET_PX):
                self.assertEqual(image.pixel(i, j), 0xFFFFFFFF)
                self.assertEqual(image.pixel(j, i), 0xFFFFFFFF)
        self.assertEqual(image.pixel(QR_QUIET_PX, QR_QUIET_PX), 0xFF000000)

        # 取消保存：不写文件、不抛异常。
        with patch(
            "stockloc.ui.mobile_dialog.QFileDialog.getSaveFileName",
            return_value=("", ""),
        ):
            self.assertFalse(panel._save_qr())

    def test_saved_png_decodes_back_to_payload(self):
        try:
            import cv2
            import numpy as np
        except ImportError:  # pragma: no cover - 环境没装 opencv 时跳过
            self.skipTest("没有 opencv，跳过解码自测")

        panel = self.dialog()
        saved = self.root / "decoded.png"
        with patch(
            "stockloc.ui.mobile_dialog.QFileDialog.getSaveFileName",
            return_value=(str(saved), "PNG 图片 (*.png)"),
        ):
            self.assertTrue(panel._save_qr())

        data = np.fromfile(str(saved), dtype=np.uint8)
        pixels = cv2.imdecode(data, cv2.IMREAD_GRAYSCALE)
        # 载荷变长（多了 alt）后版本更高，老版 QRCodeDetector 偶尔解不出
        # 这种「完美像素对齐」的图；Aruco 版更稳，没有就退回旧检测器。
        detectors = []
        aruco = getattr(cv2, "QRCodeDetectorAruco", None)
        if aruco is not None:
            detectors.append(aruco())
        detectors.append(cv2.QRCodeDetector())
        text = ""
        for detector in detectors:
            text = detector.detectAndDecode(pixels)[0]
            if text:
                break
        self.assertEqual(text, panel.qr_payload)

    def test_missing_segno_degrades_to_text(self):
        panel = self.dialog()
        with patch.object(mobile_dialog, "_segno", None):
            panel._refresh_code()
            self.assertTrue(panel.qr_label.isHidden())
            self.assertFalse(panel.save_qr_btn.isEnabled())
            self.assertIn("未安装 segno，无法显示二维码", panel.qr_hint.text())
            # 文字与配对码照旧可用。
            code = self.service.pairing_code()[0]
            self.assertEqual(panel.code_label.text(), f"{code[:3]} {code[3:]}")
            self.assertFalse(panel._save_qr())

        # 恢复依赖后，下一次刷新就能把二维码画回来。
        panel._refresh_code()
        self.assertFalse(panel.qr_label.isHidden())
        self.assertTrue(panel.save_qr_btn.isEnabled())


class HttpsPanelQrTest(_PanelBase):
    tls = True

    def test_payload_uses_https_origin(self):
        panel = self.dialog()
        code = self.service.pairing_code()[0]
        self.assertTrue(self.service.primary_url.startswith("https://"))
        self.assertEqual(
            panel.qr_payload,
            pair_payload(
                self.service.primary_url, code, self.service.alt_url
            ),
        )
        self.assertIn("host=https%3A%2F%2F", panel.qr_payload)
        self.assertIn("alt=https%3A%2F%2F", panel.qr_payload)


if __name__ == "__main__":
    unittest.main()
