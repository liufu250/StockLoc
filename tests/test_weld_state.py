try:  # 无头 + 禁弹窗（tests/support.py）：discover 与 py -m tests.xxx 两种跑法都覆盖
    import tests.support  # noqa: F401
except ImportError:
    import support  # noqa: F401

import json
import tempfile
import unittest
from pathlib import Path

from stockloc.weld_state import WeldState, board_key, state_path


def sample() -> dict:
    return {
        "saved_at": "2026-10-30T16:00:00",
        "title": "InteractiveBOM_PCB1_2026-10-30",
        "picked": {"R1,R2|10K 电阻|0603": [2, 0, 1]},
        "solder": [
            {
                "token": "R1,R2|10K 电阻|0603",
                "box": 2,
                "row": 0,
                "col": 1,
                "before": -1.5,
                "used": 3.0,
            },
            {
                "token": "C1|100nF 电容|0603",
                "box": 3,
                "row": 1,
                "col": 0,
                "before": None,
                "used": 2.0,
            },
        ],
        "welded": ["C1|100nF 电容|0603"],
    }


class BoardKeyTest(unittest.TestCase):
    def test_same_rows_give_same_key_whatever_the_order(self):
        first = board_key(["R1,R2|10K|0603", "C1|100nF|0603"])
        second = board_key(["C1|100nF|0603", "R1,R2|10K|0603"])
        self.assertEqual(first, second)
        self.assertEqual(len(first), 16)

    def test_different_rows_give_different_key(self):
        self.assertNotEqual(board_key(["R1|10K|0603"]), board_key(["R1|10K|0805"]))


class WeldStateTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.path = Path(self.tmp.name) / "weld_state.json"
        self.state = WeldState(self.path)

    def tearDown(self):
        self.tmp.cleanup()

    def test_state_file_lives_next_to_the_database(self):
        self.assertEqual(state_path("C:/data/stock.db"), Path("C:/data/weld_state.json"))

    def test_round_trip_keeps_chinese_negative_and_null(self):
        self.assertTrue(self.state.set_board("board-a", sample()))
        self.assertTrue(self.path.is_file())
        # 不留临时文件
        self.assertEqual(
            [p.name for p in self.path.parent.iterdir()], ["weld_state.json"]
        )

        again = WeldState(self.path)
        self.assertFalse(again.corrupt)
        got = again.record("board-a")
        self.assertEqual(got["title"], sample()["title"])
        self.assertEqual(got["picked"], {"R1,R2|10K 电阻|0603": [2, 0, 1]})
        self.assertEqual(got["welded"], ["C1|100nF 电容|0603"])
        by_token = {item["token"]: item for item in got["solder"]}
        self.assertEqual(by_token["R1,R2|10K 电阻|0603"]["before"], -1.5)
        self.assertEqual(by_token["R1,R2|10K 电阻|0603"]["used"], 3.0)
        self.assertIsNone(by_token["C1|100nF 电容|0603"]["before"])
        # 文件里是 UTF-8 原文，不是 \u 转义
        self.assertIn("10K 电阻", self.path.read_text(encoding="utf-8"))

    def test_boards_are_independent(self):
        other = sample()
        other["solder"][0]["token"] = "U1|CH340|SOP8"
        other["solder"][0]["box"] = 5
        self.assertTrue(self.state.set_board("board-a", sample()))
        self.assertTrue(self.state.set_board("board-b", other))

        again = WeldState(self.path)
        self.assertEqual(set(again.boards), {"board-a", "board-b"})
        self.assertEqual(again.record("board-b")["solder"][0]["box"], 5)
        self.assertNotIn("U1|CH340|SOP8", again.record("board-a")["picked"])

    def test_drop_only_touches_this_board(self):
        other = sample()
        other["solder"][0]["token"] = "U1|CH340|SOP8"
        self.state.set_board("board-a", sample())
        self.state.set_board("board-b", other)

        self.assertTrue(self.state.drop("board-a"))
        again = WeldState(self.path)
        self.assertEqual(set(again.boards), {"board-b"})
        self.assertEqual(again.record("board-a"), {})

    def test_empty_record_removes_the_board(self):
        self.state.set_board("board-a", sample())
        self.assertTrue(
            self.state.set_board("board-a", {"picked": {}, "solder": [], "welded": []})
        )
        self.assertEqual(WeldState(self.path).record("board-a"), {})

    def test_broken_json_is_ignored(self):
        self.path.write_text("{ 半截", encoding="utf-8")
        state = WeldState(self.path)
        self.assertTrue(state.corrupt)
        self.assertEqual(state.boards, {})
        # 还能照常写回去
        self.assertTrue(state.set_board("board-a", sample()))
        self.assertFalse(WeldState(self.path).corrupt)

    def test_wrong_shape_is_ignored(self):
        self.path.write_text(json.dumps(["不是对象"]), encoding="utf-8")
        state = WeldState(self.path)
        self.assertTrue(state.corrupt)
        self.assertEqual(state.boards, {})

    def test_bad_entries_are_dropped_quietly(self):
        self.path.write_text(
            json.dumps(
                {
                    "version": 1,
                    "boards": {
                        "board-a": {
                            "picked": {"坏": "不是坐标", "好": [1, 2, 3]},
                            "solder": [
                                {"token": "", "box": 1, "row": 0, "col": 0},
                                "垃圾",
                                {"token": "R1", "box": 1, "row": 0, "col": 0,
                                 "before": 1, "used": 2},
                                {"token": "R1", "box": 9, "row": 9, "col": 9,
                                 "before": 1, "used": 2},
                            ],
                            "welded": ["C1", 5],
                        },
                        "board-b": "垃圾",
                    },
                },
                ensure_ascii=False,
            ),
            encoding="utf-8",
        )
        state = WeldState(self.path)
        self.assertFalse(state.corrupt)
        self.assertEqual(set(state.boards), {"board-a"})
        got = state.record("board-a")
        self.assertEqual(got["picked"], {"好": [1, 2, 3]})
        self.assertEqual(len(got["solder"]), 1)  # 同一行只留第一个
        self.assertEqual(got["solder"][0]["box"], 1)
        self.assertEqual(got["welded"], ["C1"])


if __name__ == "__main__":
    unittest.main()
