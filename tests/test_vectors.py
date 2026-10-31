"""golden 合并向量：Python 侧的参照实现（Dart 端照这个流程做）。

跑法::

    py -m unittest tests.test_vectors
    py -m tests.test_vectors
    py -m unittest discover -s tests

每条向量 = ``initial``（快照的 5 张表）+ 一串线格式 ``op`` → ``expected``（最终的
5 张表 dump）。这里**不重复实现任何合并规则**，只调用 ``stockloc.replay.apply_ops``：
如果这份测试和 Dart 端都通过同一批 JSON，两端对合并规则的理解就一致。

Dart 端要做的三件事与这里一一对应：

1. ``load_snapshot``：把 ``initial`` 插进空库（boxes.uid / slots(box_uid,row,col) /
   parts.pn / bom(parent,child) / pending.pn）；
2. ``split_batches`` + ``apply_ops``：按 ``batches`` 切点分批合并，批内按
   ``(hlc, device, seq)`` 排序；
3. ``dump``：把 5 张表规范化后逐字段比较（浮点 6 位小数、``null`` 与 ``""`` 严格区分）。

另外两条性质也在这里断言：同一批 op 重复应用结果不变（幂等），单批向量把 op 倒序
送进来结果也不变（到达顺序无关）。
"""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

try:  # py -m unittest / py -m tests.test_vectors
    from tests.vectors.mergekit import (
        apply_batches,
        load_snapshot,
        split_batches,
    )
except ImportError:  # pragma: no cover - 直接 py tests/test_vectors.py 时走这里
    from vectors.mergekit import apply_batches, load_snapshot, split_batches

from stockloc.replay import diff, dump
from stockloc.store import Store

VECTORS_PATH = Path(__file__).resolve().parent / "vectors" / "merge_vectors.json"
TABLES = ("boxes", "slots", "parts", "bom", "pending")
REQUIRED = {"name", "description", "source", "semantics", "initial", "ops", "expected"}


class MergeVectorTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.document = json.loads(VECTORS_PATH.read_text(encoding="utf-8"))
        cls.tmp = tempfile.TemporaryDirectory(prefix="stockloc-merge-vectors-")

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    def path(self, name: str) -> Path:
        return Path(self.tmp.name) / f"{name}.db"

    def _merge(self, vector: dict, path: Path):
        """装载 initial + 分批合并，返回 (store, 装载后的 dump, 合并后的 dump, 应用条数)。"""
        store = Store(path)
        load_snapshot(store, vector["initial"])
        loaded = dump(store)
        batches = split_batches(vector["ops"], vector.get("batches"))
        applied = apply_batches(store, batches)
        return store, loaded, dump(store), applied

    # ---------------- 夹具自检 ----------------
    def test_fixture_is_well_formed(self):
        document = self.document
        self.assertEqual(document["format"], 1)
        self.assertEqual(document["vector_count"], len(document["vectors"]))
        self.assertGreaterEqual(len(document["vectors"]), 30)

        names = [vector["name"] for vector in document["vectors"]]
        self.assertEqual(len(names), len(set(names)), "向量名必须唯一")
        for vector in document["vectors"]:
            with self.subTest(vector=vector["name"]):
                self.assertTrue(REQUIRED <= set(vector), vector["name"])
                self.assertIn(vector["semantics"], {"documented", "as_implemented"})
                self.assertTrue(vector["description"].strip())
                self.assertEqual(set(vector["initial"]), set(TABLES))
                self.assertEqual(set(vector["expected"]), set(TABLES))
                self.assertTrue(vector["ops"])
                splits = vector.get("batches") or []
                self.assertEqual(splits, sorted(set(splits)))
                self.assertTrue(all(0 < s < len(vector["ops"]) for s in splits))
                # 线格式的最小字段集：少了这些 replay 就装不进去
                for op in vector["ops"]:
                    self.assertTrue(
                        {"op_id", "dev", "seq", "hlc", "tbl", "key", "field", "kind"}
                        <= set(op),
                        op["op_id"],
                    )

    # ---------------- 主门禁 ----------------
    def test_vectors_match_expected(self):
        for vector in self.document["vectors"]:
            with self.subTest(vector=vector["name"]):
                store, loaded, state, applied = self._merge(
                    vector, self.path(f"{vector['name']}-a")
                )
                try:
                    # initial 装载回来必须一模一样（Dart 端也要能一对一写进 5 张表）
                    problems = diff(loaded, vector["initial"])
                    self.assertEqual(
                        problems, [],
                        f"{vector['name']}：initial 装载后有偏差\n  "
                        + "\n  ".join(problems),
                    )
                    problems = diff(state, vector["expected"])
                    self.assertEqual(
                        problems, [],
                        f"{vector['name']} 合并结果与 expected 不一致：\n  "
                        + "\n  ".join(problems),
                    )
                    self.assertEqual(applied, len(vector["ops"]), "有 op 没被录入")

                    # 幂等：同一批 op 再来一遍，一条都不新增、状态不变
                    again = apply_batches(
                        store, split_batches(vector["ops"], vector.get("batches"))
                    )
                    self.assertEqual(again, 0, "重复应用不应产生新 op")
                    self.assertEqual(diff(dump(store), state), [], "重复应用改变了状态")
                finally:
                    store.conn.close()

    def test_single_batch_vectors_ignore_arrival_order(self):
        """没有 batches 的向量：把 op 倒序送进来，结果必须一样（折叠与 LWW 都不看到达序）。"""
        for vector in self.document["vectors"]:
            if vector.get("batches"):
                continue
            with self.subTest(vector=vector["name"]):
                reversed_ops = dict(vector, ops=list(reversed(vector["ops"])))
                store, _, state, _ = self._merge(
                    reversed_ops, self.path(f"{vector['name']}-rev")
                )
                try:
                    problems = diff(state, vector["expected"])
                finally:
                    store.conn.close()
                self.assertEqual(
                    problems, [],
                    f"{vector['name']}：倒序到达后状态不同\n  " + "\n  ".join(problems),
                )


if __name__ == "__main__":
    unittest.main()
