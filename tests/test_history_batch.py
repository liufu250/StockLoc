try:  # 无头 + 禁弹窗（tests/support.py）：discover 与 py -m tests.xxx 两种跑法都覆盖
    import tests.support  # noqa: F401
except ImportError:
    import support  # noqa: F401

import unittest

from stockloc.history_batch import batch_refs, group_history, summarize


def row(
    ts,
    *,
    batch_id=None,
    batch="",
    board="PCB1",
    action="焊接",
    label="R1",
    old_qty=10,
    new_qty=9,
    **extra,
):
    data = {
        "ts": ts,
        "batch": batch,
        "box": board,
        "action": action,
        "label": label,
        "old_qty": old_qty,
        "new_qty": new_qty,
    }
    if batch_id is not None:
        data["batch_id"] = batch_id
    data.update(extra)
    return data


class HistoryBatchTest(unittest.TestCase):
    def test_twelve_deductions_become_one_batch(self):
        rows = [
            row(
                f"2026-11-05 14:20:{i:02d}",
                batch_id="b1",
                label=f"R{i + 1}",
                old_qty=10,
                new_qty=9,
            )
            for i in range(12)
        ]
        batches = group_history(rows)
        self.assertEqual(len(batches), 1)
        self.assertEqual(batches[0].count, 12)
        self.assertEqual(batches[0].net_delta, -12)
        self.assertEqual(len(batches[0].items), 12)

    def test_six_second_gap_stays_apart(self):
        rows = [
            row("2026-11-05 14:20:00", label="R1"),
            row("2026-11-05 14:20:06", label="R2"),
        ]
        batches = group_history(rows)
        self.assertEqual(len(batches), 2)
        self.assertEqual([batch.count for batch in batches], [1, 1])

    def test_legacy_rows_without_batch_id_use_time_window(self):
        rows = [
            row("2026-11-05 14:20:00", label="R1"),
            row("2026-11-05 14:20:02", label="R2"),
            row("2026-11-05 14:20:04", label="R3"),
            row("2026-11-05 14:20:20", label="R4"),
        ]
        batches = group_history(rows)
        self.assertEqual([batch.count for batch in batches], [1, 3])
        self.assertEqual(batches[0].started_at, "2026-11-05 14:20:20")
        self.assertEqual(batches[1].started_at, "2026-11-05 14:20:00")

    def test_net_delta_sums_positive_and_negative(self):
        rows = [
            row("2026-11-05 14:20:00", batch_id="b1", label="R1", old_qty=10, new_qty=15),
            row("2026-11-05 14:20:01", batch_id="b1", label="R2", old_qty=10, new_qty=8),
            row("2026-11-05 14:20:02", batch_id="b1", label="R3", old_qty=None, new_qty=4),
            row("2026-11-05 14:20:03", batch_id="b1", label="R4", old_qty=3, new_qty=None),
        ]
        batches = group_history(rows)
        self.assertEqual(len(batches), 1)
        self.assertEqual(batches[0].net_delta, 4)
        self.assertEqual(summarize(batches[0]).split(" · ")[-1], "+4 个")

    def test_batch_refs_find_by_designator(self):
        rows = [
            row("2026-11-05 14:20:00", batch_id="b1", label="R1"),
            row("2026-11-05 14:20:01", batch_id="b1", label="R2"),
            row("2026-11-05 14:20:02", batch_id="b1", label="C3"),
        ]
        batches = group_history(rows)
        refs = batch_refs(batches[0])
        self.assertEqual(refs, ["R1", "R2", "C3"])
        self.assertTrue(any("R2" in ref for ref in refs))

    def test_summarize_matches_example_shape(self):
        rows = [
            row(
                f"2026-11-05 14:20:{i:02d}",
                batch_id="b1",
                label=f"R{i + 1}",
                old_qty=10,
                new_qty=10 - delta,
            )
            for i, delta in enumerate([3] * 3 + [2] * 9)
        ]
        batches = group_history(rows)
        self.assertEqual(
            summarize(batches[0]),
            "PCB1 · 一次焊接 12 处 · 2026-11-05 14:20 · −27 个",
        )


if __name__ == "__main__":
    unittest.main()
