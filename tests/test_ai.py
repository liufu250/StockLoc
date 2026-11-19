try:  # 无头 + 禁弹窗（tests/support.py）：discover 与 py -m tests.xxx 两种跑法都覆盖
    import tests.support  # noqa: F401
except ImportError:
    import support  # noqa: F401

import tempfile
import unittest
from pathlib import Path

from PIL import Image

from stockloc.ai_client import (
    AIError,
    AISettings,
    _clean_bom_rows,
    _clean_cell,
    _clean_order_rows,
    _extract_json,
    _normalize_bom_child,
    _cell_pos,
    build_ai_html,
    format_ai_stream,
)
from stockloc.geometry import cell_quad, crop_cell, normalize_quad, quad_from_rect
from stockloc.store import Store


class GeometryTests(unittest.TestCase):
    def test_projective_cell_crop(self):
        image = Image.new("RGB", (120, 90), "#f00")
        quad = ((0.1, 0.1), (0.9, 0.12), (0.88, 0.9), (0.12, 0.88))
        cell = cell_quad(quad, 1, 2, 7, 8)
        self.assertEqual(len(cell), 4)
        crop = crop_cell(image, quad, 1, 2, 7, 8, size=64)
        self.assertEqual(crop.size, (64, 64))
        self.assertEqual(crop.getbbox(), (0, 0, 64, 64))

    def test_invalid_quad_rejected(self):
        self.assertIsNone(normalize_quad(((0.9, 0.1), (0.1, 0.1), (0.9, 0.9), (0.1, 0.9))))
        self.assertIsNotNone(normalize_quad(quad_from_rect((0.1, 0.1, 0.9, 0.9))))


class AIResultTests(unittest.TestCase):
    def test_extract_json_and_pn(self):
        data = _extract_json('```json\n{"cells":[{"row":0,"col":0}]}\n```')
        self.assertEqual(data["cells"][0]["row"], 0)
        data = _extract_json('说明文字\n{"corners":[[0,0],[1,0],[1,1],[0,1]],}\n结束')
        self.assertEqual(len(data["corners"]), 4)
        item = _clean_cell(
            {"raw": "0603 51Ω", "pn": "51Ω", "spec": "0603", "confidence": 0.9}
        )
        self.assertEqual(item["pn"], "51R")
        self.assertEqual(item["spec"], "0603")
        self.assertEqual(item["name"], "贴片电阻")

    def test_cell_position_and_json_error(self):
        self.assertEqual(_cell_pos("1-1", 7, 8), (0, 0))
        self.assertIsNone(_cell_pos("", 7, 8))
        with self.assertRaises(AIError) as ctx:
            _extract_json("not json")
        self.assertEqual(ctx.exception.raw, "not json")

    def test_configured(self):
        self.assertTrue(AISettings(True, "http://127.0.0.1/v1", "vl", "").configured)
        self.assertFalse(AISettings(True, "", "vl", "").configured)
        self.assertNotIn("secret", repr(AISettings(True, "x", "m", "secret")))


class ReorderTests(unittest.TestCase):
    def test_clean_reorder_moves_validates(self):
        from stockloc.ai_client import _clean_reorder_moves

        known = {"0,0", "0,1", "1,0"}
        data = {
            "moves": [
                {"id": "0,0", "row": 2, "col": 1, "photo": "10K 0805"},
                {"id": "0,1", "row": 2, "col": 1, "photo": "重复目标"},
                {"id": "0,1", "row": 2, "col": 2, "photo": "100nF"},
                {"id": "9,9", "row": 0, "col": 0, "photo": "未知 id"},
                {"id": "1,0", "row": 7, "col": 0, "photo": "越界"},
                {"id": "1,0", "row": 2, "col": 3},
            ]
        }
        moves = _clean_reorder_moves(data, known, 3, 4)
        self.assertEqual(
            [(m["id"], m["row"], m["col"]) for m in moves],
            [("0,0", 2, 1), ("0,1", 2, 2), ("1,0", 2, 3)],
        )
        self.assertEqual(moves[0]["photo"], "10K 0805")

    def test_reorder_photo_maps_entries(self):
        replies = [
            '{"moves":[{"id":"0,0","row":1,"col":1,"photo":"10K 0805"},'
            '{"id":"0,1","row":0,"col":1,"photo":"100nF 0805"}]}'
        ]
        prompts: list[str] = []

        from stockloc.ai_client import AIClient

        class Fake(AIClient):
            def _chat(self, text, image=None, max_tokens=1200, max_side=2048, on_chunk=None, on_reason=None, extra=None):
                prompts.append(text)
                return replies.pop(0)

        entries = [
            {"id": "0,0", "label": "1-1", "pn": "10K", "spec": "0805"},
            {"id": "0,1", "label": "1-2", "pn": "100nF", "spec": "0805"},
        ]
        client = Fake(AISettings(True, "http://127.0.0.1/v1", "vl", ""))
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "box.jpg"
            Image.new("RGB", (100, 120), "white").save(path)
            moves, raw = client.reorder_photo(path, 2, 3, entries)
        self.assertEqual(
            [(m["id"], m["row"], m["col"]) for m in moves],
            [("0,0", 1, 1), ("0,1", 0, 1)],
        )
        self.assertIn('"id":"0,0"', prompts[0])
        self.assertIn("1-2", prompts[0])
        self.assertEqual(len(prompts), 1)
        self.assertIn('"moves":', raw)

    def test_reorder_photo_survives_thinking_truncation(self):
        from stockloc.ai_client import AIClient

        calls: list[tuple] = []

        def fake_chat(self, text, image=None, max_tokens=1200, max_side=2048, on_chunk=None, on_reason=None, extra=None):
            calls.append((text, max_tokens, extra))
            if len(calls) == 1:
                raise AIError(
                    "AI 只返回了思考内容，没有正式输出；可能输出被 max_tokens 截断。",
                    "Let me map the photo grid…",
                )
            return '{"moves":[{"id":"0,0","row":1,"col":0,"photo":"10K"}]}'

        class Fake(AIClient):
            _chat = fake_chat

        entries = [{"id": "0,0", "label": "1-1", "pn": "10K", "spec": ""}]
        client = Fake(AISettings(True, "http://127.0.0.1/v1", "vl", ""))
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "box.jpg"
            Image.new("RGB", (100, 120), "white").save(path)
            moves, raw = client.reorder_photo(path, 2, 2, entries, thinking="low")
        self.assertEqual(moves[0]["id"], "0,0")
        self.assertEqual(len(calls), 2)
        self.assertGreaterEqual(calls[1][1], 30000)
        self.assertIsNone(calls[1][2])
        self.assertIn('"moves":', raw)

    def test_reorder_photo_retries_when_first_empty(self):
        replies = ["想不出来", '{"moves":[{"id":"0,0","row":1,"col":0}]}']
        prompts: list[str] = []

        from stockloc.ai_client import AIClient

        class Fake(AIClient):
            def _chat(self, text, image=None, max_tokens=1200, max_side=2048, on_chunk=None, on_reason=None, extra=None):
                prompts.append(text)
                return replies.pop(0)

        entries = [{"id": "0,0", "label": "1-1", "pn": "10K", "spec": ""}]
        client = Fake(AISettings(True, "http://127.0.0.1/v1", "vl", ""))
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "box.jpg"
            Image.new("RGB", (100, 120), "white").save(path)
            moves, raw = client.reorder_photo(path, 2, 2, entries, thinking="off")
        self.assertEqual(moves, [{"id": "0,0", "row": 1, "col": 0, "photo": ""}])
        self.assertEqual(len(prompts), 2)
        self.assertIn("第二次 AI 返回", raw)


class CompactPhotoTests(unittest.TestCase):
    def _client(self, reply):
        from stockloc.ai_client import AIClient

        class Fake(AIClient):
            def _chat(self, text, image=None, max_tokens=1200, max_side=2048, on_chunk=None, on_reason=None, extra=None):
                self.prompt = text
                self.max_tokens = max_tokens
                self.max_side = max_side
                self.extra = extra
                return reply

        return Fake(AISettings(True, "http://127.0.0.1/v1", "vl", ""))

    def test_compact_cells_respect_manual_quad(self):
        quad = ((0.1, 0.1), (0.9, 0.1), (0.9, 0.9), (0.1, 0.9))
        client = self._client(
            '{"confidence":0.9,"cells":['
            '[0,0,"10K 0603 1%","10K","","",0.9],'
            '[1,2,"0.1R 0805","0.1R","贴片电阻","",0.8]'
            "]}"
        )
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "box.jpg"
            Image.new("RGB", (100, 120), "white").save(path)
            found, confidence, cells, _raw = client.analyze_photo(path, 7, 8, quad=quad)
        self.assertEqual(found, quad)
        self.assertAlmostEqual(confidence, 0.9)
        self.assertEqual(cells[(0, 0)]["pn"], "10K")
        self.assertEqual(cells[(0, 0)]["spec"], "0603")
        self.assertEqual(cells[(0, 0)]["voltage"], "1%")
        self.assertEqual(cells[(1, 2)]["pn"], "0.1R")
        self.assertEqual(cells[(1, 2)]["name"], "贴片电阻")
        self.assertIn("不要返回 corners", client.prompt)
        self.assertNotIn('"corners":[[', client.prompt)
        self.assertIn("只返回读得出内容的格子", client.prompt)
        self.assertIn("cells 可以少于总格数", client.prompt)
        self.assertIn("每格 5 个值", client.prompt)
        self.assertEqual(client.max_side, 1440)
        self.assertEqual(client.max_tokens, 5680)
        self.assertEqual(client.extra, {"thinking": {"type": "disabled"}})

    def test_prompt_asks_corners_without_quad(self):
        client = self._client(
            '{"corners":[[0,0],[1,0],[1,1],[0,1]],"confidence":0.8,'
            '"cells":[[0,0,"51R","51R","","",0.9]]}'
        )
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "box.jpg"
            Image.new("RGB", (100, 120), "white").save(path)
            found, _confidence, cells, _raw = client.analyze_photo(path, 1, 1)
        self.assertIsNotNone(found)
        self.assertEqual(cells[(0, 0)]["pn"], "51R")
        self.assertIn('"corners":[[x,y]', client.prompt)
        self.assertEqual(client.max_side, 1280)
        self.assertEqual(client.max_tokens, 1280)
        self.assertEqual(client.extra, {"thinking": {"type": "disabled"}})

    def test_four_field_cells_are_parsed_locally(self):
        client = self._client(
            '{"confidence":0.9,"cells":['
            '[0,0,"10K 0603 1%","10K"],'
            '[1,2,"100nF 0805 50V","100nF"]'
            "]}"
        )
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "box.jpg"
            Image.new("RGB", (100, 120), "white").save(path)
            _found, _confidence, cells, _raw = client.analyze_photo(
                path, 7, 8, quad=((0, 0), (1, 0), (1, 1), (0, 1))
            )
        self.assertEqual(cells[(0, 0)]["pn"], "10K")
        self.assertEqual(cells[(0, 0)]["spec"], "0603")
        self.assertEqual(cells[(0, 0)]["voltage"], "1%")
        self.assertEqual(cells[(0, 0)]["confidence"], 0.8)
        self.assertEqual(cells[(1, 2)]["pn"], "100nF")
        self.assertEqual(cells[(1, 2)]["spec"], "0805")
        self.assertEqual(cells[(1, 2)]["voltage"], "50V")

    def test_five_field_name_overrides_local_type(self):
        client = self._client(
            '{"confidence":0.9,"cells":['
            '[0,0,"蓝白可调电阻 直插 10K","10K","直插可调电阻"],'
            '[1,0,"触摸芯片 TTP223","TTP223","触摸芯片"]'
            "]}"
        )
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "box.jpg"
            Image.new("RGB", (100, 120), "white").save(path)
            _found, _confidence, cells, _raw = client.analyze_photo(
                path, 7, 4, quad=((0, 0), (1, 0), (1, 1), (0, 1))
            )
        self.assertEqual(cells[(0, 0)]["name"], "可调电阻 / 电位器")
        self.assertEqual(cells[(1, 0)]["name"], "触摸芯片")

    def test_local_specific_type_beats_generic_ai_name(self):
        trimmer = _clean_cell(
            {"raw": "蓝白可调电阻 直插 10K", "pn": "10K", "name": "贴片电阻"}
        )
        touch = _clean_cell(
            {"raw": "触摸芯片 TTP223", "pn": "TTP223", "name": "芯片"}
        )
        bead = _clean_cell(
            {"raw": "磁珠 600R", "pn": "600R", "name": "贴片电阻"}
        )
        ntc = _clean_cell(
            {"raw": "NTC 10K", "pn": "10K", "name": "贴片电阻"}
        )
        cap = _clean_cell(
            {
                "raw": "直插电解电容 100uF",
                "pn": "100uF",
                "name": "贴片电容(MLCC)",
            }
        )
        self.assertEqual(trimmer["name"], "可调电阻 / 电位器")
        self.assertEqual(trimmer["spec"], "直插")
        self.assertEqual(touch["name"], "触摸芯片")
        self.assertEqual(bead["name"], "磁珠")
        self.assertEqual(ntc["name"], "NTC热敏电阻")
        self.assertEqual(cap["name"], "直插铝电解电容")

    def test_connector_ai_guess_is_corrected_by_label(self):
        cases = [
            ("MX1.25端子 6pin", "6pin", "USB连接器", "胶壳(线对板 / 线对线)"),
            ("MX1.25端子 1pin", "1pin", "压接端子", "胶壳端子"),
            ("MX1.25母座 4Pin", "4Pin", "FPC连接器", "胶壳(线对板 / 线对线)"),
            ("SH2.54 2Pin", "2Pin", "母座", "排母"),
            ("SH2.54 直插 2Pin", "2Pin", "", "连接器"),
            ("FPC 6pin 卧贴", "6pin", "USB连接器", "FFC / FPC连接器"),
            ("TypeC 16pin 母口立贴", "16pin", "USB连接器", "USB连接器"),
            ("2Pin", "2Pin", "USB连接器", "连接器"),
            ("USB转串口 CH340", "CH340", "USB连接器", "USB转换芯片"),
        ]
        for raw, pn, ai_name, expected in cases:
            with self.subTest(raw=raw):
                cell = _clean_cell({"raw": raw, "pn": pn, "name": ai_name})
                self.assertEqual(cell["name"], expected)

    def test_connector_pn_keeps_variant_details(self):
        cases = [
            ("TypeC 16pin 公口立贴", "16pin", "USB连接器", "TypeC 16Pin 公口 立贴"),
            ("TypeC 6pin 母口立贴", "6pin", "USB连接器", "TypeC 6Pin 母口 立贴"),
            ("Typec 每口立贴 6pin", "6pin", "USB连接器", "TypeC 6Pin 母口 立贴"),
            (
                "超短typec母座 长度5.1mm 6Pin",
                "6Pin",
                "USB连接器",
                "TypeC 6Pin 母口 超短 5.1mm",
            ),
            ("MX1.25端子 胶壳 3pin", "3pin", "胶壳", "MX1.25 3Pin 胶壳"),
            ("FPC 6pin 卧贴", "6pin", "USB连接器", "FPC 6Pin 卧贴"),
            ("SH2.54 直插 2Pin", "2Pin", "母座", "SH2.54 2Pin 直插"),
            ("C12345", "C12345", "USB连接器", "C12345"),
        ]
        for raw, pn, ai_name, expected in cases:
            with self.subTest(raw=raw):
                cell = _clean_cell({"raw": raw, "pn": pn, "name": ai_name})
                self.assertEqual(cell["pn"], expected)

    def test_chip_model_only_looks_up_type(self):
        from stockloc.ai_client import AIClient

        class Fake(AIClient):
            def __init__(self, settings):
                super().__init__(settings)
                self.lookup_prompt = ""

            def _chat(
                self,
                text,
                image=None,
                max_tokens=1200,
                max_side=2048,
                on_chunk=None,
                on_reason=None,
                extra=None,
            ):
                if image is None:
                    self.lookup_prompt = text
                    return '{"TTP223":"触摸芯片"}'
                return (
                    '{"confidence":0.9,"cells":'
                    '[[0,0,"TTP223","TTP223",""]]}'
                )

        client = Fake(AISettings(True, "http://127.0.0.1/v1", "vl", ""))
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "box.jpg"
            Image.new("RGB", (100, 120), "white").save(path)
            _found, _confidence, cells, _raw = client.analyze_photo(
                path, 1, 1, quad=((0, 0), (1, 0), (1, 1), (0, 1))
            )
        self.assertEqual(cells[(0, 0)]["name"], "触摸芯片")
        self.assertIn("TTP223", client.lookup_prompt)

    def test_thinking_levels(self):
        reply = '{"confidence":0.9,"cells":[[0,0,"51R","51R"]]}'
        quad = ((0, 0), (1, 0), (1, 1), (0, 1))
        for level, extra, budget in (
            ("off", {"thinking": {"type": "disabled"}}, 5680),
            ("low", {"reasoning_effort": "low"}, 16000),
            ("high", None, 30000),
        ):
            client = self._client(reply)
            with tempfile.TemporaryDirectory() as tmp:
                path = Path(tmp) / "box.jpg"
                Image.new("RGB", (100, 120), "white").save(path)
                client.analyze_photo(path, 7, 8, quad=quad, thinking=level)
            self.assertEqual(client.extra, extra)
            self.assertEqual(client.max_tokens, budget)

    def test_thinking_param_falls_back(self):
        from stockloc.ai_client import AIClient

        class Fake(AIClient):
            def __init__(self, settings):
                super().__init__(settings)
                self.calls = []
                self.budgets = []

            def _chat(
                self,
                text,
                image=None,
                max_tokens=1200,
                max_side=2048,
                on_chunk=None,
                on_reason=None,
                extra=None,
            ):
                self.calls.append(extra)
                self.budgets.append(max_tokens)
                if len(self.calls) == 1:
                    raise AIError("HTTP 400: thinking unsupported")
                return '{"confidence":0.9,"cells":[[0,0,"51R","51R"]]}'

        client = Fake(AISettings(True, "http://127.0.0.1/v1", "vl", ""))
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "box.jpg"
            Image.new("RGB", (100, 120), "white").save(path)
            _found, _confidence, cells, _raw = client.analyze_photo(
                path, 1, 1, quad=((0, 0), (1, 0), (1, 1), (0, 1))
            )
        self.assertEqual(cells[(0, 0)]["pn"], "51R")
        self.assertEqual(client.calls[0], {"thinking": {"type": "disabled"}})
        self.assertIsNone(client.calls[1])
        self.assertEqual(client.budgets[1], 30000)

    def test_truncated_reply_retries_with_short_no_thinking(self):
        from stockloc.ai_client import AIClient

        class Fake(AIClient):
            def __init__(self, settings):
                super().__init__(settings)
                self.calls = []

            def _chat(
                self,
                text,
                image=None,
                max_tokens=1200,
                max_side=2048,
                on_chunk=None,
                on_reason=None,
                extra=None,
            ):
                self.calls.append(
                    {
                        "text": text,
                        "image": image is not None,
                        "max_tokens": max_tokens,
                        "extra": extra,
                    }
                )
                if len(self.calls) == 1:
                    return (
                        '{"confidence":0.8,"cells":[[0,0,'
                        '"MX1.25端子 胶壳 6pin","6pin","USB连接器"'
                    )
                return (
                    '{"confidence":0.8,"cells":[[0,0,'
                    '"MX1.25端子 胶壳 6pin","6pin",""]]}'
                )

        client = Fake(AISettings(True, "http://127.0.0.1/v1", "vl", ""))
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "box.jpg"
            Image.new("RGB", (100, 120), "white").save(path)
            _found, _confidence, cells, _raw = client.analyze_photo(
                path, 7, 4, quad=((0, 0), (1, 0), (1, 1), (0, 1))
            )
        self.assertEqual(cells[(0, 0)]["name"], "胶壳(线对板 / 线对线)")
        self.assertEqual(len(client.calls), 2)
        self.assertTrue(client.calls[1]["image"])
        self.assertEqual(client.calls[1]["max_tokens"], 30000)
        self.assertEqual(
            client.calls[1]["extra"], {"thinking": {"type": "disabled"}}
        )
        self.assertIn("只返回 JSON 对象", client.calls[1]["text"])
        self.assertNotIn("上次输出无法解析", client.calls[1]["text"])

    def test_empty_first_cells_retries_once(self):
        from stockloc.ai_client import AIClient

        class Fake(AIClient):
            def __init__(self, settings):
                super().__init__(settings)
                self.calls = 0

            def _chat(
                self,
                text,
                image=None,
                max_tokens=1200,
                max_side=2048,
                on_chunk=None,
                on_reason=None,
                extra=None,
            ):
                self.calls += 1
                if self.calls == 1:
                    return '{"confidence":0.0,"cells":[]}'
                return '{"confidence":0.8,"cells":[[0,0,"51R","51R",""]]}'

        client = Fake(AISettings(True, "http://127.0.0.1/v1", "vl", ""))
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "box.jpg"
            Image.new("RGB", (100, 120), "white").save(path)
            _found, _confidence, cells, _raw = client.analyze_photo(
                path, 1, 1, quad=((0, 0), (1, 0), (1, 1), (0, 1))
            )
        self.assertEqual(client.calls, 2)
        self.assertEqual(cells[(0, 0)]["pn"], "51R")


class BOMCleanTests(unittest.TestCase):
    def test_package_is_kept_and_rows_merge(self):
        data = {
            "rows": [
                {"parent": "P", "child": "10K", "spec": "0603", "qty": 2},
                {"parent": "P", "child": "10K-0603", "qty": 3},
                {"parent": "P", "child": "100nF", "spec": "0805", "qty": "2 只"},
            ],
            "skipped": ["合计行"],
        }
        rows, skipped = _clean_bom_rows(data, "P")
        self.assertEqual(
            rows,
            [
                ("P", "10K-0603", 5.0, "贴片电阻", "0603", "", "", "", "", "", ""),
                ("P", "100nF-0805", 2.0, "MLCC", "0805", "", "", "", "", "", ""),
            ],
        )
        self.assertEqual(skipped, ["合计行"])

    def test_default_parent_and_bad_quantity(self):
        data = {
            "rows": [
                {"child": "51R", "qty": 1},
                {"parent": "P", "child": "R29", "qty": "R1,R2"},
            ]
        }
        rows, skipped = _clean_bom_rows(data, "P")
        self.assertEqual(
            rows, [("P", "51R", 1.0, "贴片电阻", "", "", "", "", "", "", "")]
        )
        self.assertTrue(any("数量" in s for s in skipped))

    def test_metadata_fields_and_merge(self):
        data = {
            "rows": [
                {
                    "parent": "P",
                    "child": "1.2R",
                    "spec": "1206",
                    "qty": 1,
                    "name": "贴片电阻",
                    "voltage": "50V",
                    "dielectric": "C0G",
                    "tolerance": "±1%",
                    "lcsc": "C25804",
                    "link": "https://item.taobao.com/item.htm?id=1",
                    "note": "不贴",
                },
                {
                    "parent": "P",
                    "child": "1.2R-1206",
                    "qty": 2,
                    "note": "替代",
                },
            ]
        }
        rows, _skipped = _clean_bom_rows(data, "P")
        self.assertEqual(
            rows,
            [
                (
                    "P",
                    "1.2R-1206",
                    3.0,
                    "贴片电阻",
                    "1206",
                    "50V",
                    "C0G",
                    "±1%",
                    "C25804",
                    "https://item.taobao.com/item.htm?id=1",
                    "不贴；替代",
                )
            ],
        )

    def test_non_rc_part_number_is_not_split(self):
        self.assertEqual(_normalize_bom_child("ABC-0603"), "ABC-0603")
        self.assertEqual(_normalize_bom_child("51Ω", "0603"), "51R-0603")
        self.assertEqual(_normalize_bom_child("100nF", "0805"), "100nF-0805")
        self.assertEqual(_normalize_bom_child("0.1uF", "0603"), "100nF-0603")
        self.assertEqual(_normalize_bom_child("1000pF-0805"), "1nF-0805")


class BOMClientTests(unittest.TestCase):
    def test_parse_bom_builds_rows(self):
        from stockloc.ai_client import AIClient

        class Fake(AIClient):
            def _chat(self, text, image=None, max_tokens=1200, max_side=2048, on_chunk=None, on_reason=None, extra=None):
                assert "默认父件：P" in text
                assert "{text}" not in text
                return (
                    '{"rows":[{"child":"10K","spec":"0603","qty":2},'
                    '{"child":"100nF-0805","qty":1,"name":"MLCC",'
                    '"voltage":"50V","dielectric":"X7R","tolerance":"±10%",'
                    '"lcsc":"C1525"}],"skipped":["合计"]}'
                )

        rows, raw, skipped = Fake(
            AISettings(True, "http://127.0.0.1/v1", "vl", "")
        ).parse_bom("杂乱的 BOM", "P")
        self.assertEqual(
            rows,
            [
                ("P", "10K-0603", 2.0, "贴片电阻", "0603", "", "", "", "", "", ""),
                (
                    "P",
                    "100nF-0805",
                    1.0,
                    "MLCC",
                    "0805",
                    "50V",
                    "X7R",
                    "±10%",
                    "C1525",
                    "",
                    "",
                ),
            ],
        )
        self.assertEqual(skipped, ["合计"])
        self.assertIn('"rows"', raw)

    def test_match_bom_returns_inventory_picks(self):
        from stockloc.ai_client import AIClient

        class Fake(AIClient):
            def _chat(self, text, image=None, max_tokens=1200, max_side=2048, on_chunk=None, on_reason=None, extra=None):
                assert "10K-0603" in text
                assert "库存清单" in text
                assert "10K" in text
                return (
                    '{"matches":[{"child":"10K-0603","stock_pn":"10K",'
                    '"reason":"同值同封装"},{"child":"X","stock_pn":""}]}'
                )

        matches, raw = Fake(
            AISettings(True, "http://127.0.0.1/v1", "vl", "")
        ).match_bom(
            [
                {
                    "child": "10K-0603",
                    "name": "贴片电阻",
                    "package": "0603",
                    "qty": 6,
                }
            ],
            "料号 | 名称 | 封装\n- 10K | 贴片电阻 | 0603",
        )
        self.assertEqual(
            matches,
            [
                {
                    "child": "10K-0603",
                    "stock_pn": "10K",
                    "reason": "同值同封装",
                }
            ],
        )
        self.assertIn('"matches"', raw)


class TextThinkingTests(unittest.TestCase):
    def _client(self, level: str, fail_first: bool = False):
        from stockloc.ai_client import AIClient

        class Fake(AIClient):
            def __init__(self, settings):
                super().__init__(settings)
                self.extras = []

            def _chat(self, text, image=None, max_tokens=1200, max_side=2048, on_chunk=None, on_reason=None, extra=None):
                self.extras.append(extra)
                if fail_first and len(self.extras) == 1:
                    raise AIError("HTTP 400: unknown field thinking")
                return "ok"

        return Fake(
            AISettings(
                True,
                "http://127.0.0.1/v1",
                "vl",
                "",
                thinking=level,
            )
        )

    def test_text_chat_sends_configured_level(self):
        client = self._client("low")
        self.assertEqual(client._text_chat("x", max_tokens=100), "ok")
        self.assertEqual(client.extras, [{"reasoning_effort": "low"}])

    def test_text_chat_high_sends_no_extra(self):
        client = self._client("high")
        self.assertEqual(client._text_chat("x", max_tokens=100), "ok")
        self.assertEqual(client.extras, [None])

    def test_text_chat_falls_back_when_param_unsupported(self):
        client = self._client("off", fail_first=True)
        self.assertEqual(client._text_chat("x", max_tokens=100), "ok")
        self.assertEqual(
            client.extras,
            [{"thinking": {"type": "disabled"}}, None],
        )

    def test_parse_bom_uses_configured_thinking(self):
        from stockloc.ai_client import AIClient

        class Fake(AIClient):
            def __init__(self, settings):
                super().__init__(settings)
                self.extras = []

            def _chat(self, text, image=None, max_tokens=1200, max_side=2048, on_chunk=None, on_reason=None, extra=None):
                self.extras.append(extra)
                return '{"rows":[{"child":"10K-0603","qty":1}]}'

        client = Fake(
            AISettings(
                True, "http://127.0.0.1/v1", "vl", "", thinking="low"
            )
        )
        rows, _raw, _skipped = client.parse_bom("P,10K-0603,1", "P")
        self.assertEqual(rows[0][1], "10K-0603")
        self.assertEqual(client.extras, [{"reasoning_effort": "low"}])


class OrderCleanTests(unittest.TestCase):
    def test_variants_are_not_merged(self):
        data = {
            "rows": [
                {
                    "pn": "1.2R",
                    "package": "1206",
                    "qty": 100,
                    "name": "贴片电阻",
                    "tolerance": "1%",
                    "lcsc": "C25804",
                },
                {
                    "pn": "100nF",
                    "package": "0805",
                    "qty": 50,
                    "voltage": "50V",
                    "dielectric": "C0G",
                    "tolerance": "±5%",
                    "lcsc": "C1525",
                },
                {
                    "pn": "100nF-0805",
                    "qty": 200,
                    "voltage": "50V",
                    "dielectric": "X7R",
                    "tolerance": "±10%",
                    "link": "https://item.taobao.com/item.htm?id=1",
                },
            ],
            "skipped": ["运费"],
        }
        rows, skipped = _clean_order_rows(data)
        self.assertEqual(
            rows,
            [
                ("1.2R-1206", "贴片电阻", "1206", 100.0, "", "", "1%", "C25804", "", ""),
                (
                    "100nF-0805",
                    "MLCC",
                    "0805",
                    50.0,
                    "50V",
                    "C0G",
                    "±5%",
                    "C1525",
                    "",
                    "",
                ),
                (
                    "100nF-0805",
                    "MLCC",
                    "0805",
                    200.0,
                    "50V",
                    "X7R",
                    "±10%",
                    "",
                    "https://item.taobao.com/item.htm?id=1",
                    "",
                ),
            ],
        )
        self.assertEqual(skipped, ["运费"])


class OrderClientTests(unittest.TestCase):
    def test_parse_order(self):
        from stockloc.ai_client import AIClient

        class Fake(AIClient):
            def _chat(self, text, image=None, max_tokens=1200, max_side=2048, on_chunk=None, on_reason=None, extra=None):
                assert "订单原文" in text
                assert "{text}" not in text
                return (
                    '{"rows":[{"pn":"1.2R","package":"1206","qty":10,'
                    '"tolerance":"1%","lcsc":"C25804",'
                    '"link":"https://item.taobao.com/x"}],"skipped":[]}'
                )

        rows, raw, skipped = Fake(
            AISettings(True, "http://127.0.0.1/v1", "vl", "")
        ).parse_order("订单")
        self.assertEqual(
            rows,
            [
                (
                    "1.2R-1206",
                    "贴片电阻",
                    "1206",
                    10.0,
                    "",
                    "",
                    "1%",
                    "C25804",
                    "https://item.taobao.com/x",
                    "",
                )
            ],
        )
        self.assertEqual(skipped, [])
        self.assertIn('"rows"', raw)


class StoreQuadTests(unittest.TestCase):
    def test_roundtrip_and_migration(self):
        with tempfile.TemporaryDirectory() as tmp:
            store = Store(Path(tmp) / "stock.db")
            box_id = store.add_box("测试", 7, 8, "", 2)
            quad = ((0.1, 0.2), (0.9, 0.15), (0.85, 0.9), (0.15, 0.85))
            store.set_box_quad(box_id, quad)
            box = store.box(box_id)
            self.assertEqual(box.quad_values(), quad)
            store.set_box_quad(box_id, None)
            self.assertIsNone(store.box(box_id).quad_values())
            store.conn.close()

    def test_pending_parts(self):
        with tempfile.TemporaryDirectory() as tmp:
            store = Store(Path(tmp) / "stock.db")
            self.assertEqual(store.pending_parts(), set())
            self.assertEqual(store.pending_qtys(), {})
            store.set_pending("10K-0603", True)
            self.assertEqual(store.pending_parts(), {"10K-0603"})
            self.assertEqual(store.pending_qtys(), {})
            store.set_pending("10K-0603", True, 100)
            self.assertEqual(store.pending_qtys(), {"10K-0603": 100})
            store.set_pending("10K-0603", True)
            self.assertEqual(store.pending_qtys(), {"10K-0603": 100})
            store.set_pending_qty("10K-0603", None)
            self.assertEqual(store.pending_qtys(), {})
            store.set_pending_qty("10K-0603", 5)
            self.assertEqual(store.pending_qtys(), {"10K-0603": 5})
            store.set_pending("10K-0603", False)
            self.assertEqual(store.pending_parts(), set())
            self.assertEqual(store.pending_qtys(), {})
            store.conn.close()

    def test_part_metadata(self):
        with tempfile.TemporaryDirectory() as tmp:
            store = Store(Path(tmp) / "stock.db")
            store.upsert_part(
                "1.2R",
                "贴片电阻",
                "1206",
                "个",
                "50V",
                "不贴",
                "C25804",
                "C0G",
                "±1%",
                "https://item.taobao.com/item.htm?id=1",
            )
            part = store.part("1.2R")
            self.assertEqual(part["name"], "贴片电阻")
            self.assertEqual(part["spec"], "1206")
            self.assertEqual(part["voltage"], "50V")
            self.assertEqual(part["note"], "不贴")
            self.assertEqual(part["lcsc"], "C25804")
            self.assertEqual(part["dielectric"], "C0G")
            self.assertEqual(part["tolerance"], "±1%")
            self.assertEqual(part["link"], "https://item.taobao.com/item.htm?id=1")
            box_id = store.add_box("测试", 7, 8, "", 1)
            store.set_slot(box_id, 0, 0, "1.2R", 1)
            self.assertEqual(store.slots(box_id)[(0, 0)].lcsc, "C25804")
            self.assertEqual(store.search("1.2R")[0].lcsc, "C25804")
            self.assertEqual(store.locations("1.2R")[0].lcsc, "C25804")
            store.save_part_meta("1.2R", "贴片电阻", "1206", "50V")
            part = store.part("1.2R")
            self.assertEqual(part["unit"], "个")
            self.assertEqual(part["note"], "")
            self.assertEqual(part["lcsc"], "")
            self.assertEqual(part["dielectric"], "")
            self.assertEqual(part["tolerance"], "")
            self.assertEqual(part["link"], "")
            store.conn.close()

class FormatStreamTests(unittest.TestCase):
    def test_partial_cells_rendered_as_table(self):
        text = '先分析一下…… {"confidence":0.9,"cells":[[0,0,"10K 0603","10K",""],[1,2,"SY8301ABC","SY8301ABC","DC-DC电源芯片"],[2,3,"模糊"'
        view = format_ai_stream(text)
        self.assertIn("已识别 2 格：", view)
        self.assertIn("格位 1-1 ｜ 10K", view)
        self.assertIn("格位 2-3 ｜ SY8301ABC ｜ DC-DC电源芯片", view)
        self.assertNotIn("分析", view)

    def test_dict_cells_and_empty_pn(self):
        text = '{"cells":[{"row":0,"col":1,"raw":"ROT-235","pn":"","name":""}]}'
        view = format_ai_stream(text)
        self.assertIn("格位 1-2 ｜ ROT-235", view)

    def test_bom_rows_rendered(self):
        text = '```json\n{"rows":[{"parent":"P1","child":"10K-0603","qty":6,"name":"贴片电阻","package":"0603"}],"skipped":["合计行"]}'
        view = format_ai_stream(text)
        self.assertIn("已解析 1 行：", view)
        self.assertIn("P1 ｜ 10K-0603 ｜ ×6 ｜ 贴片电阻 ｜ 0603", view)

    def test_prose_only_returns_none(self):
        self.assertIsNone(format_ai_stream("Wait, SH2.54 直插… 还没输出 JSON"))

    def test_moves_rendered(self):
        text = '{"moves":[{"id":"0,0","row":1,"col":2,"photo":"10K 0603"},{"id":"1,1","row":0,"col":0,"photo":""}]}'
        view = format_ai_stream(text)
        self.assertIn("已对上 2 格：", view)
        self.assertIn("格位 1-1 → 2-3 ｜ 10K 0603", view)
        self.assertIn("格位 2-2 → 1-1", view)

    def test_other_json_mapping(self):
        self.assertEqual(
            format_ai_stream('{"SY8301ABC":"DC-DC电源芯片"}'),
            "SY8301ABC ｜ DC-DC电源芯片",
        )

class BuildHtmlTests(unittest.TestCase):
    def test_thinking_block_and_result(self):
        html = build_ai_html(
            "Wait, SH2.54 <b>直插</b>…\n第二行", '{"cells":[[0,0,"10K","10K",""]]}'
        )
        self.assertIn("思考过程", html)
        self.assertIn("&lt;b&gt;直插&lt;/b&gt;", html)
        self.assertIn("识别结果", html)
        self.assertIn("格位 1-1", html)
        self.assertNotIn("<b>直插</b>", html)

    def test_thinking_only(self):
        self.assertIn("思考完成，正在输出结果…", build_ai_html("还在想", ""))

    def test_empty_shows_waiting(self):
        self.assertIn("正在接收 AI 结果…", build_ai_html("", ""))

    def test_rows_title(self):
        html = build_ai_html("", '{"rows":[{"child":"10K-0603","qty":6,"name":"贴片电阻"}]}')
        self.assertIn("解析结果", html)
        self.assertIn("10K-0603", html)


if __name__ == "__main__":
    unittest.main()
