"""smtez 只读适配：读板子、位号归一化、飞达匹配。"""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from stockloc.smtez import (
    SmtezError,
    feeder_for,
    load_snapshot,
)


class SmtezSnapshotTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.data_file = self.root / ".data.json"
        self.data = {
            "setting": {
                "PcbHistoryPath": [
                    {"uuid": -1, "use": True, "name": "Board A", "lasttime": "-"},
                    {"uuid": -2, "use": False, "name": "Old Board", "lasttime": "2026-01-01"},
                ]
            },
            "boards": [
                {
                    "Boardid": "Board A",
                    "Side": "Top",
                    "uuid": -1,
                    "allparts": [
                        {
                            "Ref": "C1_1_1",
                            "Val": "100nF",
                            "Package": "C0603",
                            "Side": "Top",
                            "PosX": 1.0,
                            "PosY": 2.0,
                            "Rot": 0,
                            "status": "",
                            "enable": True,
                        },
                        {
                            "Ref": "C1_2_1",
                            "Val": "100nF",
                            "Package": "C0603",
                            "Side": "Top",
                            "PosX": 3.0,
                            "PosY": 4.0,
                            "Rot": 90,
                            "status": "done",
                            "enable": True,
                        },
                        {
                            "Ref": "RES",
                            "Val": "TS3425BA",
                            "Package": "SW-SMD_4P",
                            "Side": "Top",
                            "PosX": 5.0,
                            "PosY": 6.0,
                            "Rot": 0,
                        },
                        {
                            "Ref": "0V",
                            "Val": "测试点",
                            "Package": "测试点",
                            "Side": "Top",
                        },
                        {
                            "Ref": "C2",
                            "Val": "10uF",
                            "Package": "C0805",
                            "Side": "Bottom",
                            "PosX": 7.0,
                            "PosY": 8.0,
                            "Rot": 180,
                        },
                    ],
                    "allchildparts": [],
                }
            ],
            "feeders": [
                {
                    "id": "2",
                    "type": "loosepartsfeeder",
                    "part": "470Ω=R0603",
                    "enable": True,
                    "data": {
                        "usecount_0": 113,
                        "count_0": 0,
                        "pos": {"x": 10.0, "y": 20.0},
                    },
                },
                {
                    "id": "",
                    "type": "stripfeeder",
                    "part": "100nF=C1206",
                    "enable": False,
                    "data": {"usecount_0": 4, "count_0": 50},
                },
            ],
        }
        self.data_file.write_text(json.dumps(self.data), encoding="utf-8")

        projects = self.root / "pcbs"
        projects.mkdir()
        (projects / "-2.json").write_text(
            json.dumps(
                {
                    "boards": [
                        {
                            "Boardid": "Saved Board",
                            "Side": "Bottom",
                            "uuid": -2,
                            "allparts": [
                                {
                                    "Ref": "R1",
                                    "Val": "4K7",
                                    "Package": "R0603",
                                    "Side": "Bottom",
                                    "status": "done",
                                },
                                {
                                    "Ref": "C1_1_1",
                                    "Val": "1uF",
                                    "Package": "C0603",
                                    "Side": "Bottom",
                                },
                            ],
                        }
                    ]
                }
            ),
            encoding="utf-8",
        )

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def test_active_board_and_saved_project(self) -> None:
        snapshot = load_snapshot(path=self.data_file)
        self.assertEqual(len(snapshot.boards), 2)
        self.assertIsNotNone(snapshot.active)
        active = snapshot.active
        self.assertEqual(active.name, "Board A")
        self.assertTrue(active.active)
        self.assertEqual(active.side, "top")
        # C1 的两个拼板位置都保留，但 refs 只算一次；0V 是网络名，不算位号。
        self.assertEqual(len(active.parts), 4)
        self.assertEqual(active.refs, ("C1", "RES", "C2"))
        self.assertEqual(active.done_count, 1)
        self.assertIn("4 颗 / 3 个位号", active.summary())

        saved = snapshot.boards[1]
        self.assertTrue(saved.saved)
        self.assertFalse(saved.active)
        self.assertEqual(saved.name, "Saved Board")
        self.assertEqual(saved.refs, ("R1", "C1"))
        self.assertEqual(saved.done_count, 1)

    def test_to_machine_data_keeps_panel_labels(self) -> None:
        snapshot = load_snapshot(path=self.data_file)
        data = snapshot.active.to_machine_data()
        self.assertEqual(data.refs, ("C1", "RES", "C2"))
        self.assertEqual(len(data.placements), 4)
        self.assertEqual(data.placements[0].label, "C1_1_1")
        self.assertEqual(data.placements[0].ref, "C1")
        self.assertEqual(data.placements[3].side, "bottom")
        self.assertIn("smtez", data.summary())

    def test_feeders_and_matching(self) -> None:
        snapshot = load_snapshot(path=self.data_file)
        self.assertEqual(len(snapshot.feeders), 2)
        feeder = snapshot.feeders[0]
        self.assertEqual(feeder.slot, "2")
        self.assertEqual(feeder.value, "470Ω")
        self.assertEqual(feeder.footprint, "R0603")
        self.assertEqual(feeder.used, 113)
        self.assertTrue(feeder.enabled)
        self.assertFalse(snapshot.feeders[1].enabled)

        self.assertIs(feeder_for("470", "R0603", snapshot.feeders), feeder)
        # 值相同、封装不同：优先选封装也对得上的那条。
        match = feeder_for("100nF", "C1206", snapshot.feeders)
        self.assertIsNotNone(match)
        self.assertEqual(match.slot, "#2")
        # 封装差得远就不算同一颗料，免得在卡片上指错飞达。
        self.assertIsNone(feeder_for("100nF", "C0603", snapshot.feeders))
        self.assertIsNone(feeder_for("470", "R0805", snapshot.feeders))
        # 0Ω 不能被 470Ω 的“字符串包含”骗到同一条飞达。
        self.assertIsNone(feeder_for("0", "R0603", snapshot.feeders))

    def test_missing_file(self) -> None:
        missing = self.root / "nope" / ".data.json"
        with self.assertRaises(SmtezError):
            load_snapshot(path=missing)

    def test_bad_json(self) -> None:
        bad = self.root / "bad.json"
        bad.write_text("not json", encoding="utf-8")
        with self.assertRaises(SmtezError):
            load_snapshot(path=bad)

    def test_children_fallback(self) -> None:
        self.data["boards"][0]["allparts"] = []
        self.data["boards"][0]["allchildparts"] = [
            {
                "allparts": [
                    {"Ref": "U1", "Val": "MCU", "Package": "QFN-32", "Side": "Top"},
                ]
            }
        ]
        self.data_file.write_text(json.dumps(self.data), encoding="utf-8")
        snapshot = load_snapshot(path=self.data_file)
        self.assertEqual(snapshot.active.refs, ("U1",))


if __name__ == "__main__":
    unittest.main()
