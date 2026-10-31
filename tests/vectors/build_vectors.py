"""生成 golden 合并向量 ``tests/vectors/merge_vectors.json``。

    py tests/vectors/build_vectors.py

规则来源：``docs/远程同步方案.md`` §4.8（墓碑 / box_gone）、§4.9（时钟偏差）、
§4.12（只允许一份合并实现）与 ``docs/同步方案.md`` §5（字段级 LWW、qty 折叠）。

唯一实现是 ``stockloc/replay.py``（``apply_ops`` / ``_blocked`` / ``fold_qty``）与
``stockloc/ops.py``。生成器不自己判断规则，只负责"给 op → 问实现要最终状态"，
所以 ``expected`` 必然等于当前实现的结果；将来 Dart 端跑同一份 JSON，dump 级
不等即视为规则漂移。

输出是稳定字节：``sort_keys=True``、``ensure_ascii=False``、LF 换行、不带时间戳。
"""

from __future__ import annotations

import json
import sys
import tempfile
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
if str(REPO) not in sys.path:  # 直接 py tests/vectors/build_vectors.py 时也能 import stockloc
    sys.path.insert(0, str(REPO))

try:  # 两种跑法：py tests/vectors/build_vectors.py / py -m tests.vectors.build_vectors
    from tests.vectors.mergekit import empty_snapshot, merged_state
except ImportError:  # pragma: no cover - 直接跑脚本时走这里
    from mergekit import empty_snapshot, merged_state

from stockloc.ops import MISSING

OUT = Path(__file__).resolve().parent / "merge_vectors.json"
TS = "2026-01-01T00:00:00Z"  # 墙钟不参与合并，固定值让输出逐字节稳定

# 设备 id（12 位 hex，与 ops.new_device_id 同形）。HLC 第三段就是它，
# 所以字典序靠后的设备在"同一毫秒"的平局里最后应用、最终胜出。
DEV_A = "aaaaaaaaaaaa"
DEV_B = "bbbbbbbbbbbb"
DEV_C = "cccccccccccc"
DEV_D = "dddddddddddd"  # 时钟落后很多的设备

BOX = "box-main"
BOX_SEED = "box-seed"


# ---------------- 造 op ----------------
def slot_key(uid: str = BOX, row: int = 0, col: int = 0) -> dict:
    return {"box": uid, "row": row, "col": col}


def box_payload(name="盒A", rows=1, cols=2, **over) -> dict:
    payload = {
        "name": name,
        "rows": rows,
        "cols": cols,
        "blocks": 1,
        "cell_w": 25.0,
        "cell_h": 22.0,
        "photo": None,
        "rect": "0,0,1,1",
        "note": "",
        "quad": "",
    }
    payload.update(over)
    return payload


def slot_payload(pn="10K", qty=100, note="", spec="", voltage="") -> dict:
    return {"pn": pn, "qty": qty, "note": note, "spec": spec, "voltage": voltage}


def part_payload(name="电阻", spec="0603", unit="个", voltage="50V", **over) -> dict:
    payload = {
        "name": name,
        "spec": spec,
        "unit": unit,
        "voltage": voltage,
        "note": "",
        "lcsc": "",
        "dielectric": "",
        "tolerance": "",
        "link": "",
    }
    payload.update(over)
    return payload


class Ops:
    """按设备自增 seq 收集线格式 op（§4.4）。"""

    def __init__(self) -> None:
        self.rows: list[dict] = []
        self._seq: dict[str, int] = {}

    def add(
        self,
        dev: str,
        ms: int,
        tbl: str,
        key: dict,
        *,
        counter: int = 0,
        field: str = "",
        kind: str = "set",
        old=MISSING,
        new=MISSING,
        delta=None,
        action: str = "测试",
        batch: str = "b1",
    ) -> dict:
        seq = self._seq.get(dev, 0) + 1
        self._seq[dev] = seq
        row = {
            "v": 1,
            "op_id": f"{dev}-{seq:08d}",
            "dev": dev,
            "seq": seq,
            "hlc": f"{ms:013d}-{counter:04d}-{dev}",
            "ts": TS,
            "batch": batch,
            "action": action,
            "tbl": tbl,
            "key": key,
            "field": field,
            "kind": kind,
            "old": "" if old is MISSING else old,
            "new": "" if new is MISSING else new,
        }
        if delta is not None:
            row["delta"] = delta
        self.rows.append(row)
        return row

    # 便利构造：行级 create / adopt
    def box(self, dev, ms, *, uid=BOX, kind="create", **over):
        return self.add(dev, ms, "boxes", {"uid": uid}, kind=kind,
                        new=box_payload(**over))

    def slot(self, dev, ms, *, uid=BOX, row=0, col=0, kind="create", **over):
        return self.add(dev, ms, "slots", slot_key(uid, row, col), kind=kind,
                        new=slot_payload(**over))

    def part(self, dev, ms, pn="10K", *, kind="create", **over):
        return self.add(dev, ms, "parts", {"pn": pn}, kind=kind,
                        new=part_payload(**over))

    def bom(self, dev, ms, parent="P", child="10K", qty=2, *, kind="create"):
        payload = {} if qty is None else {"qty": qty}
        return self.add(dev, ms, "bom", {"parent": parent, "child": child},
                        kind=kind, new=payload)

    def pending(self, dev, ms, pn="10K", qty=None, *, kind="create"):
        return self.add(dev, ms, "pending", {"pn": pn}, kind=kind,
                        new={"qty": qty})


def vector(name, description, ops, *, source="", semantics="documented",
           initial=None, batches=None) -> dict:
    """一条向量。``batches`` = ops 的分批切点（模拟多轮 pull），省略=一次性应用。"""
    row = {
        "name": name,
        "description": description,
        "source": source,
        "semantics": semantics,
        "initial": initial if initial is not None else empty_snapshot(),
        "ops": ops,
    }
    if batches:
        row["batches"] = batches
    return row


def seed_snapshot(uid: str = BOX_SEED, name: str = "主盒", pn: str = "10K",
                  qty=100, note: str = "初始备注") -> dict:
    """「快照里已有数据」的 initial：一个盒子 + 一个格位（不带任何 op/op_clock）。"""
    return {
        "boxes": {
            uid: {
                "name": name,
                "rows": 2,
                "cols": 2,
                "blocks": 1,
                "cell_w": 25.0,
                "cell_h": 22.0,
                "photo": None,
                "rect": "0,0,1,1",
                "note": "初始备注",
                "quad": "",
            }
        },
        "slots": {
            f"{uid}/0/0": {
                "pn": pn,
                "qty": qty,
                "note": note,
                "spec": "",
                "voltage": "",
            }
        },
        "parts": {},
        "bom": {},
        "pending": {},
    }


# ---------------- 场景 ----------------
def build_vectors() -> list[dict]:
    out: list[dict] = []

    # ---- 字段级 LWW ----

    o = Ops()
    o.box(DEV_A, 100)
    o.slot(DEV_A, 101)
    o.add(DEV_A, 200, "slots", slot_key(), field="note", new="A 备注")
    o.add(DEV_B, 200, "slots", slot_key(), field="spec", new="0603")
    out.append(vector(
        "lww_fields_independent",
        "同一格位的 note 与 spec 由两台设备在同一毫秒并发改写：字段级 op 各管一列，"
        "两条都保留（同步方案 §5.3「并发改不同字段两边都保留」）。",
        o.rows,
        source="同步方案.md §5.3 / replay._apply_slot 按 field 更新",
    ))

    o = Ops()
    o.box(DEV_A, 100)
    o.slot(DEV_A, 101)
    o.add(DEV_A, 300, "slots", slot_key(), field="note", new="新备注")
    o.add(DEV_B, 200, "slots", slot_key(), field="note", new="旧备注")
    out.append(vector(
        "lww_same_field_higher_hlc_wins",
        "同一格位同一字段冲突：HLC 大者胜（hlc 字符串更大 = 时间更晚）。"
        "文件里先把 300 的 op 列出来，最终仍是它生效，因为合并按 (hlc,device,seq) 排序。",
        o.rows,
        source="同步方案.md §5.2 / replay._blocked + _set_clock",
    ))

    o = Ops()
    o.box(DEV_A, 100)
    o.slot(DEV_A, 101)
    o.add(DEV_A, 200, "slots", slot_key(), field="note", new="来自 A")
    o.add(DEV_B, 200, "slots", slot_key(), field="note", new="来自 B")
    out.append(vector(
        "lww_same_hlc_device_id_wins",
        "两台设备同一毫秒写同一字段：ms/counter 相同，HLC 第三段是设备 id，"
        "字典序靠后的 bbbbbbbbbbbb 更大 → 按 (hlc,device,seq) 后应用 → B 胜。"
        "注意 hlc 字符串本身就含设备，_blocked 用严格 > 比较，所以平局由 hlc 全串决定。",
        o.rows,
        source="同步方案.md §5.2 / ops.hlc_tick 的第三段 / replay.apply_ops 排序",
    ))

    o = Ops()
    o.box(DEV_A, 100, name="盒A", note="")
    o.add(DEV_A, 200, "boxes", {"uid": BOX}, field="note", new="A 加的备注")
    o.add(DEV_B, 200, "boxes", {"uid": BOX}, field="name", new="B 改的名")
    out.append(vector(
        "lww_box_fields_independent",
        "盒子的 name 与 note 并发改写：盒子字段 op 同样按字段级 LWW，两条都保留。",
        o.rows,
        source="同步方案.md §5.3 / replay._apply_box 的字段分支",
    ))

    o = Ops()
    o.part(DEV_A, 100)
    o.add(DEV_A, 200, "parts", {"pn": "10K"}, field="name", new="电阻A")
    o.add(DEV_B, 200, "parts", {"pn": "10K"}, field="spec", new="0805")
    out.append(vector(
        "lww_parts_fields_independent",
        "料号档案的 name 与 spec 并发改写：parts 也是字段级 LWW，两条都保留。",
        o.rows,
        source="同步方案.md §5.3 / replay._apply_part",
    ))

    # ---- qty 折叠（同步方案 §5.3.1 / replay.fold_qty）-----

    o = Ops()
    o.box(DEV_A, 100)
    o.slot(DEV_A, 110, qty=100)
    o.add(DEV_A, 200, "slots", slot_key(), field="qty", kind="set",
          old=100, new=80)
    o.add(DEV_A, 300, "slots", slot_key(), field="qty", kind="delta",
          old=80, new=70, delta=-10)
    out.append(vector(
        "qty_set_then_delta",
        "盘点（set 80）之后焊接扣减（delta -10）：折叠 = 80 - 10 = 70，"
        "set 是新的折叠基座，其后的 delta 叠加。",
        o.rows,
        source="同步方案.md §5.3.1 / replay.fold_qty",
    ))

    o = Ops()
    o.box(DEV_A, 100)
    o.slot(DEV_A, 110, qty=100)
    o.add(DEV_B, 200, "slots", slot_key(), field="qty", kind="delta",
          old=100, new=80, delta=-20)
    o.add(DEV_C, 300, "slots", slot_key(), field="qty", kind="set",
          old=80, new=50)
    out.append(vector(
        "qty_delta_then_set",
        "先扣减（delta -20）后盘点（set 50）：set 覆盖此前所有折叠结果，最终 50。",
        o.rows,
        source="同步方案.md §5.3.1 / replay.fold_qty",
    ))

    o = Ops()
    o.box(DEV_A, 100)
    o.slot(DEV_A, 110, qty=100)
    o.add(DEV_A, 200, "slots", slot_key(), field="qty", kind="delta",
          old=100, new=97, delta=-3)
    o.add(DEV_C, 210, "slots", slot_key(), field="qty", kind="delta",
          old=97, new=93, delta=-4)
    o.add(DEV_A, 300, "slots", slot_key(), field="qty", kind="delta",
          old=93, new=103, delta=10)
    out.append(vector(
        "qty_multiple_deltas",
        "三笔扣减（两台设备）叠加：100 - 3 - 4 + 10 = 103。delta 全部生效，互不覆盖。",
        o.rows,
        source="同步方案.md §5.3 / replay.fold_qty",
    ))

    # 同一组 5 条 op，6 种到达顺序。fold_qty 只按 op 的 (hlc,device,seq) 求值，
    # 所以结果都是 59；其中几条还拆成两批（模拟多轮 pull）。create 也可以落在后面的批：
    # 只要那批里还有 set/delta 触发重算，fold_qty 就会把库里所有 qty op 重新折叠一遍。
    def permutation(arrivals: str, batches=None, index: int = 1) -> dict:
        steps = {
            "c": lambda o: o.slot(DEV_A, 110, qty=100),
            "d1": lambda o: o.add(DEV_A, 200, "slots", slot_key(), field="qty",
                                  kind="delta", old=100, new=95, delta=-5),
            "s": lambda o: o.add(DEV_A, 300, "slots", slot_key(), field="qty",
                                 kind="set", old=95, new=60),
            "d2": lambda o: o.add(DEV_A, 400, "slots", slot_key(), field="qty",
                                  kind="delta", old=60, new=58, delta=-2),
            "d3": lambda o: o.add(DEV_A, 500, "slots", slot_key(), field="qty",
                                  kind="delta", old=58, new=59, delta=1),
        }
        o = Ops()
        box_op = o.box(DEV_A, 90)
        made = {tag: steps[tag](o) for tag in arrivals.split()}
        order = [box_op] + [made[tag] for tag in arrivals.split()]
        return vector(
            f"qty_permutation_{index:02d}",
            "同一组 qty op（create 100 → delta -5 → set 60 → delta -2 → delta +1）"
            f"按第 {index} 种到达顺序送进来，折叠结果必须仍是 59："
            "fold_qty 只看 (hlc,device,seq)，与到达顺序无关。",
            order,
            source="同步方案.md §5.3.1 / 远程同步方案.md §4.3（sv 游标的前提）",
            batches=batches,
        )

    out.append(permutation("c d1 s d2 d3", None, 1))
    out.append(permutation("d3 d2 s d1 c", [3], 2))
    out.append(permutation("s c d3 d1 d2", [2], 3))
    out.append(permutation("d2 c d1 d3 s", None, 4))
    out.append(permutation("c s d1 d2 d3", [2], 5))
    out.append(permutation("d1 d3 s d2 c", [3], 6))

    o = Ops()
    o.box(DEV_A, 100)
    o.slot(DEV_A, 110, pn="10K", qty=None)
    o.add(DEV_B, 300, "slots", slot_key(), field="qty", kind="delta",
          old=None, new=-2, delta=-2)
    out.append(vector(
        "qty_delta_on_unknown_qty",
        "数量未知（NULL）时来了一笔 -2 扣减：当前实现把 NULL 当 0 起算，得到 -2，"
        "而不是保持 NULL 或报错。文档只规定 qty 三态（未知/0/数值），没写"
        "「未知 + delta」的语义，这里按现状固化。",
        o.rows,
        semantics="as_implemented",
        source="手机API契约.md §1.5（qty 三态）/ replay.fold_qty 的 0.0 起算",
    ))

    o = Ops()
    o.box(DEV_A, 100)
    o.slot(DEV_A, 110, qty=100)
    o.add(DEV_B, 200, "slots", slot_key(), field="qty", kind="set",
          old=100, new=None)
    out.append(vector(
        "qty_set_null_clears",
        "盘点时把数量记成「未知」：set 的 new 是 null，折叠结果就是 NULL。"
        "这是 qty 三态里的「未知」，不能被写成 0。",
        o.rows,
        source="同步方案.md §5.3.1 / 手机API契约.md §1.5",
    ))

    # ---- 删除墓碑 ----

    o = Ops()
    o.box(DEV_A, 100)
    o.slot(DEV_A, 110, note="旧")
    o.add(DEV_A, 300, "slots", slot_key(), kind="del",
          old=slot_payload(note="旧"))
    o.add(DEV_B, 200, "slots", slot_key(), field="note", new="迟到的旧改动")
    out.append(vector(
        "tomb_slot_old_set_no_revive",
        "先收到「建格 + 删格」，之后才收到另一台设备 100ms 前写的 note："
        "墓碑（op_clock 的 '*'）比它晚，_blocked 直接丢弃，格位不复活。",
        o.rows,
        initial=None,
        source="远程同步方案.md §4.8 / 同步方案.md §5.5 / replay._blocked",
        batches=[3],
    ))

    o = Ops()
    o.box(DEV_A, 100)
    o.slot(DEV_A, 110, pn="10K", qty=100)
    o.add(DEV_A, 300, "slots", slot_key(), kind="del",
          old=slot_payload(pn="10K", qty=100))
    o.slot(DEV_B, 400, pn="22R", qty=7)
    out.append(vector(
        "tomb_slot_recreate_after_tomb",
        "删格之后用户真的重录了同一格位：新 create 的 hlc 大于墓碑，允许重建，"
        "数量从新 create 的 7 起算。",
        o.rows,
        source="远程同步方案.md §4.8「大于 → 允许重建」",
        batches=[3],
    ))

    o = Ops()
    o.box(DEV_A, 100)
    o.slot(DEV_A, 110, pn="10K", qty=100)
    o.add(DEV_A, 300, "slots", slot_key(), kind="del",
          old=slot_payload(pn="10K", qty=100))
    o.add(DEV_B, 300, "slots", slot_key(), field="note", new="同毫秒重录")
    out.append(vector(
        "tomb_same_ms_other_device_revives",
        "删除与重录落在同一毫秒、不同设备：hlc 第三段让 B 的 op 全串更大，"
        "视为「比墓碑新」，于是重建出一个只有 note 的格位（pn 为空、数量未知）。"
        "重建后 pn='' 的格位在 UI 上仍是空格（oplog._norm_slot 的语义）。",
        o.rows,
        source="远程同步方案.md §4.8 / replay._apply_slot 的 _ensure_slot",
        batches=[3],
    ))

    o = Ops()
    o.box(DEV_A, 100, name="盒A")
    o.slot(DEV_A, 110, pn="10K", qty=100)
    o.add(DEV_A, 300, "boxes", {"uid": BOX}, kind="del")
    o.box(DEV_A, 95, uid="box-keep", name="另一个盒")
    o.slot(DEV_A, 96, uid="box-keep", pn="22R", qty=8)
    out.append(vector(
        "tomb_box_removes_slots",
        "删盒：boxes 的 del op 删行，slots 靠外键级联一起消失（PRAGMA foreign_keys=ON）。"
        "另一个盒子（box-keep）和它的格位不受影响——删除是按 uid 精确命中的。",
        o.rows,
        source="远程同步方案.md §4.8 / store.SCHEMA 的 ON DELETE CASCADE",
    ))

    o = Ops()
    o.box(DEV_A, 100, name="盒A")
    o.slot(DEV_A, 110, pn="10K", qty=100)
    o.add(DEV_A, 300, "boxes", {"uid": BOX}, kind="del")
    o.add(DEV_B, 400, "slots", slot_key(), field="note", new="盒子没了还改格")
    o.slot(DEV_C, 410, pn="22R", qty=5)
    o.box(DEV_A, 500, uid="box-keep", name="另一个盒")
    o.slot(DEV_A, 510, uid="box-keep", pn="22R", qty=8)
    out.append(vector(
        "tomb_box_gone_slot_ops",
        "盒子已删后到达的格位 op（哪怕 hlc 更新）一律丢弃，理由 box_gone："
        "不能让幽灵格位回来，也不能重建一个属于已删盒子的格位。"
        "同一批里发往 box-keep 的格位照常落库，说明丢弃是按目标 uid 判定的。",
        o.rows,
        source="远程同步方案.md §4.8「目标是已删盒子 → reason=box_gone」/ replay._apply_slot 开头",
        batches=[3],
    ))

    o = Ops()
    o.box(DEV_A, 100, name="盒A")
    o.add(DEV_A, 300, "boxes", {"uid": BOX}, kind="del")
    o.box(DEV_B, 200, name="旧名字")
    o.box(DEV_B, 400, uid="box-keep", name="另一个盒")
    out.append(vector(
        "tomb_box_old_create_ignored",
        "删盒之后才收到更早的 create（离线补传/乱序）：盒子墓碑 hlc 更大，"
        "create 被挡住，盒子不会复活；同一批里别的盒子照常创建。",
        o.rows,
        source="远程同步方案.md §4.8 / replay._apply_box 的 _blocked",
        batches=[2],
    ))

    o = Ops()
    o.box(DEV_A, 100, name="盒A", rows=1, cols=2)
    o.slot(DEV_A, 110, pn="10K", qty=100)
    o.add(DEV_A, 300, "boxes", {"uid": BOX}, kind="del")
    o.box(DEV_B, 400, name="重录盒", rows=1, cols=1)
    out.append(vector(
        "tomb_box_recreate_same_uid",
        "删盒后重新创建一个同 uid 的盒子：新 create 的 hlc 大于墓碑 → 重建成功；"
        "旧格位已经被级联删掉，不会跟着回来。",
        o.rows,
        source="远程同步方案.md §4.8 / replay._apply_box",
        batches=[3],
    ))

    o = Ops()
    o.part(DEV_A, 90, pn="22R", name="另一个料")
    o.part(DEV_A, 100)
    o.add(DEV_A, 200, "parts", {"pn": "10K"}, kind="del")
    o.add(DEV_B, 150, "parts", {"pn": "10K"}, field="note", new="迟到的旧备注")
    out.append(vector(
        "tomb_part_old_set_ignored",
        "料号删除之后收到更早的字段 op：parts 墓碑挡住，档案不复活；"
        "同时创建/保留的 22R 不受影响。",
        o.rows,
        source="远程同步方案.md §4.8 / replay._apply_part 的 _blocked",
        batches=[2],
    ))

    o = Ops()
    o.part(DEV_A, 100, name="旧名")
    o.add(DEV_A, 200, "parts", {"pn": "10K"}, kind="del")
    o.part(DEV_B, 300, name="新名", spec="0805")
    out.append(vector(
        "tomb_part_recreate",
        "料号删除后重新建档：新 create 的 hlc 大于墓碑 → 用新档案整行覆盖。",
        o.rows,
        source="远程同步方案.md §4.8 / replay._apply_part",
        batches=[2],
    ))

    # ---- box_gone / 未匹配 ----

    o = Ops()
    # 先放几行真的存在的数据：未匹配的字段 op 只能"不动"，不能顺手建行
    o.box(DEV_A, 80)
    o.add(DEV_A, 81, "slots", slot_key(), kind="create", new=slot_payload())
    o.part(DEV_A, 82)
    o.bom(DEV_A, 83, qty=2)
    o.pending(DEV_A, 84, qty=None)
    o.add(DEV_A, 200, "boxes", {"uid": "box-unknown"}, field="name", new="幽灵盒")
    o.add(DEV_A, 201, "slots", slot_key("box-unknown"), field="note", new="幽灵格")
    o.add(DEV_A, 202, "parts", {"pn": "9K9"}, field="note", new="幽灵料号")
    o.add(DEV_A, 203, "pending", {"pn": "9K9"}, field="qty", new=5)
    o.add(DEV_A, 204, "bom", {"parent": "P", "child": "9K9"}, field="qty", new=5)
    out.append(vector(
        "unmatched_field_ops_do_not_create_rows",
        "字段级 op 只更新已存在的行，不会顺手建行：盒 uid 不存在、料号/待入库/BOM "
        "不存在时全部是空操作（实现里 UPDATE 影响 0 行），已存在的那几行原样保留。"
        "文档只对格位写了 box_gone，其它三张表的这种行为按现状固化。",
        o.rows,
        semantics="as_implemented",
        source="replay._apply_box / _apply_part / _apply_bom / _apply_pending 的字段分支",
    ))

    # ---- adopt ----

    o = Ops()
    o.box(DEV_A, 100, kind="adopt", name="迁移盒", rows=2, cols=2)
    o.add(DEV_A, 110, "slots", slot_key(), kind="adopt",
          new=slot_payload(pn="10K", qty=12))
    o.add(DEV_B, 105, "slots", slot_key(), field="note", new="早于 adopt 的旧备注")
    o.add(DEV_B, 200, "slots", slot_key(), field="note", new="新备注")
    out.append(vector(
        "adopt_box_and_slot",
        "整库接入（adopt）用一条行级 op 写整行，并把 '*' 时钟设成它的 hlc："
        "更早的字段 op（105）被 adopt 挡住，更晚的（200）照常生效。",
        o.rows,
        source="远程同步方案.md §4.6（bootstrap）/ oplog._adopt_existing",
        batches=[2],
    ))

    o = Ops()
    o.box(DEV_A, 100, name="旧盒", rows=2, cols=2)
    o.slot(DEV_A, 110, pn="10K", qty=100)
    o.box(DEV_A, 200, name="新盒", rows=1, cols=1)
    o.add(DEV_A, 210, "slots", slot_key(), kind="adopt",
          new=slot_payload(pn="22R", qty=5))
    out.append(vector(
        "adopt_overwrites_create",
        "同一 uid/同一格位先 create 后 adopt（迁移重入、重复接入）：行级 op 以 op 为准"
        "整行覆盖，最终是 adopt 的 payload。",
        o.rows,
        source="远程同步方案.md §4.6 / replay._apply_box 的「迁移重入/重复 adopt」注释",
    ))

    # ---- undo 产生的 op ----

    o = Ops()
    o.box(DEV_A, 100)
    o.slot(DEV_A, 110, qty=100)
    o.add(DEV_A, 200, "slots", slot_key(), field="qty", kind="set",
          old=100, new=80, action="编辑格位")
    # store.undo_stock_batches → _write_slot(before) → 一条新的 set qty op
    o.add(DEV_B, 300, "slots", slot_key(), field="qty", kind="set",
          old=80, new=100, action="撤销「编辑格位」")
    out.append(vector(
        "undo_qty_restores_previous",
        "撤销不是删历史，而是再写一条 set：80 撤回到 100，新 op 的 hlc 更大，"
        "折叠后就是 100。",
        o.rows,
        source="store.undo_stock_batches → _write_slot(…, '撤销') / oplog._record_slot_changes",
    ))

    o = Ops()
    o.box(DEV_A, 100)
    o.slot(DEV_A, 110, pn="10K", qty=100, note="备注", spec="0603", voltage="50V")
    o.add(DEV_A, 200, "slots", slot_key(), kind="del",
          old=slot_payload(pn="10K", qty=100, note="备注", spec="0603", voltage="50V"))
    # 撤销删除：按 SLOT_FIELDS 顺序逐字段 set，同一毫秒、counter 递增
    for counter, (field, value) in enumerate(
        [("pn", "10K"), ("qty", 100), ("note", "备注"), ("spec", "0603"), ("voltage", "50V")]
    ):
        o.add(DEV_B, 300, "slots", slot_key(), counter=counter, field=field,
              old=None, new=value, action="撤销「清空格位」")
    out.append(vector(
        "undo_delete_restores_row",
        "撤销删除：墓碑之后逐字段 set（同一毫秒、counter 0..4），"
        "重建出与删除前一样的格位；qty 走折叠，从 del 边界之后重新起算成 100。",
        o.rows,
        source="store.undo_stock_batches / oplog._write_slot 的逐字段 op",
        batches=[3],
    ))

    # ---- 时钟偏差 ----

    o = Ops()
    o.add(DEV_D, 2, "slots", slot_key(BOX_SEED), field="spec", new="慢设备的规格")
    o.add(DEV_A, 2000, "slots", slot_key(BOX_SEED), field="note", new="快设备的备注")
    out.append(vector(
        "clock_skew_slow_device_keeps_own_field",
        "初始快照里已有这一格（快照行不带 op_clock），D 的时钟落后一大截"
        "（hlc=2，1970 年）：它改的 spec 与 A 改的 note 是不同字段，两条都留下来。"
        "时钟偏差不参与合并决策，只告警（§4.9）。",
        o.rows,
        initial=seed_snapshot(),
        source="远程同步方案.md §4.9 / 附录 C 失败模式 2",
    ))

    o = Ops()
    o.box(DEV_A, 1000)
    o.slot(DEV_A, 1001)
    o.add(DEV_D, 2, "slots", slot_key(), field="spec", new="慢设备早先改的规格")
    out.append(vector(
        "clock_skew_op_older_than_row_create_blocked",
        "行级 create 也会写 '*' 时钟，等于声明「这一行从此刻起有效」；所以比 create 更旧的"
        "字段 op 会被丢掉（哪怕该字段还是空的）：D 的 spec（hlc=2）在盒子/格位建好之后到达，"
        "仍被 create 的 '*' 挡住，spec 保持空。§4.8 只把 '*' 当墓碑写，没写 create 也有同样的"
        "地板作用，这里按现状固化——这正是 §4.9「偏差 >24h 拒绝生成新 op」的理由。",
        o.rows,
        semantics="as_implemented",
        source="replay._blocked 的 field='*' 分支 / replay._apply_slot 的 create 写入 _set_clock('*')",
        batches=[2],
    ))

    o = Ops()
    o.box(DEV_A, 1000)
    o.slot(DEV_A, 1000, qty=100)
    o.add(DEV_D, 1002, "slots", slot_key(), field="qty", kind="delta",
          old=100, new=95, delta=-5)
    o.add(DEV_A, 2000, "slots", slot_key(), field="qty", kind="delta",
          old=95, new=94, delta=-1)
    out.append(vector(
        "clock_skew_slow_device_delta_counts",
        "落后设备的 -5 扣减只要晚于 create 边界就进折叠：100 - 5 - 1 = 94。"
        "拉取游标必须用 sv 而不是全局 HLC，否则这笔旧 HLC 的 op 根本到不了这里。",
        o.rows,
        source="远程同步方案.md §4.3 / §4.9 / replay.fold_qty",
    ))

    # ---- 其它表 ----

    o = Ops()
    o.part(DEV_A, 100)
    o.bom(DEV_A, 110, qty=2)
    o.pending(DEV_A, 120, qty=None)
    o.add(DEV_B, 200, "parts", {"pn": "10K"}, field="note", new="档案备注")
    o.add(DEV_A, 200, "bom", {"parent": "P", "child": "10K"}, field="qty", new=5)
    o.add(DEV_B, 200, "pending", {"pn": "10K"}, field="qty", new=42)
    out.append(vector(
        "parts_bom_pending_fields",
        "parts / bom / pending 三张表的字段级 op：待入库先建行时数量未知（NULL），"
        "随后 set qty 42 生效；BOM 的 qty 从 2 改成 5。",
        o.rows,
        source="同步方案.md §5.2 / replay._apply_part / _apply_bom / _apply_pending",
    ))

    o = Ops()
    o.add(DEV_A, 100, "bom", {"parent": "P", "child": "10K"}, kind="create", new={})
    o.add(DEV_A, 110, "pending", {"pn": "10K"}, kind="create", new={})
    out.append(vector(
        "row_create_missing_payload_fields",
        "行级 create 的 payload 缺字段时的默认值：BOM 的 qty 缺失补 1.0，"
        "待入库的 qty 缺失保持 NULL（不是 0）。后者是 qty 三态，前者只是实现的兜底。",
        o.rows,
        semantics="as_implemented",
        source="replay._apply_bom / _apply_pending",
    ))

    # ---- 初始快照（不是 op 的历史数据）----

    seed = seed_snapshot()
    o = Ops()
    o.add(DEV_A, 200, "slots", slot_key(BOX_SEED), field="note", new="A 改的备注")
    o.add(DEV_B, 200, "slots", slot_key(BOX_SEED), field="spec", new="0603")
    out.append(vector(
        "initial_snapshot_lww_fields",
        "初始快照里已有盒子和格位（数量 100），两条字段 op 并发改写 note/spec："
        "快照本身不动，只有被 op 命中的列变化，qty 保持 100（没有 qty op 就不重算）。",
        o.rows,
        initial=seed,
        source="远程同步方案.md §4.6（bootstrap 快照）= dump 的 5 张表形态",
    ))

    o = Ops()
    o.add(DEV_B, 200, "slots", slot_key(BOX_SEED), field="qty", kind="delta",
          old=100, new=80, delta=-20)
    out.append(vector(
        "initial_snapshot_qty_delta_no_base",
        "危险：快照里这一格数量是 100，但快照行不是 op，fold_qty 找不到 create/adopt/set "
        "作为折叠基座，于是从 NULL(0) 起算，-20 直接写进格位，快照里的 100 被抹掉。"
        "文档只规定「qty 由 op 折叠」，没规定「快照行能否当基座」，这里按现状固化。"
        "Dart 端照抄才有意义；若改成以快照行为基座，Python 侧必须一起改（并重生成向量）。",
        o.rows,
        initial=seed,
        semantics="as_implemented",
        source="replay.fold_qty 只读 ops 表 / replay._recalc_qty",
    ))

    o = Ops()
    o.box(DEV_A, 100)
    o.slot(DEV_A, 110, qty=100)
    o.add(DEV_A, 120, "slots", slot_key(), field="qty", kind="delta",
          old=100, new=95, delta=-5)
    o.slot(DEV_B, 300, qty=100)
    out.append(vector(
        "qty_create_arrives_after_delta",
        "危险：两台设备离线时各建了同一格位（都带数量 100 的 create），A 还顺手扣了 5。"
        "先到 A 的一批（create+delta → 95），下一轮到 B 的 create：replay._apply_slot 的 "
        "create 分支整行覆盖，数量被写回 payload 的 100，A 的 -5 暂时看不见，"
        "要等下一条 qty op 触发重算才会重新折叠回 95。"
        "文档假设「一个格位只有一条 create」，没写重复 create 的合并语义，按现状固化。",
        o.rows,
        semantics="as_implemented",
        source="replay.apply_ops 的 touched 集合 / replay._apply_slot 的 create 分支",
        batches=[3],
    ))

    return out


# ---------------- 落盘 ----------------
CONVENTIONS = [
    "ops 是线格式（远程同步方案 §4.4）：old/new 里 \"\" 表示「不存在」(MISSING)，其它按 JSON 原值。",
    "夹具限制：因为 \"\" 已经被 MISSING 占用，向量里表达不了「把字段写成空字符串」（真线格式里那是 JSON 字符串 \"\"）；现有向量不需要这种用例。",
    "op 按 (hlc, device, seq) 排序后应用；批与批之间按 batches 切点顺序应用（省略=一次应用）。",
    "hlc = 13 位毫秒-4 位 counter-12 位设备 id，字典序即先后；设备 id 参与平局判定。",
    "key 用 ops.encode_key 规范化（键排序、无空格），slots 的键是 {box: uid, row, col}。",
    "expected 是 replay.dump 的形态：boxes 按 uid、slots 按 'uid/row/col'、bom 按 'parent\\x1fchild' 做键；6 位小数。",
    "semantics=as_implemented 表示文档没有明确语义、向量按当前实现固化；两端要改必须一起改并重生成。",
]


def canonical_initial(snapshot: dict, path: Path) -> dict:
    """把 initial 装进空库再 dump：数字/默认值归一化，顺带证明快照可装载。"""
    state, applied = merged_state(snapshot, [], path)
    if applied:
        raise SystemExit(f"initial 装载阶段不该应用任何 op：{path}")
    return state


def materialize(index: int, spec: dict, root: Path) -> dict:
    name = spec["name"]
    initial = canonical_initial(spec["initial"], root / f"{index:02d}-init.db")

    ops = spec["ops"]
    if not ops:
        raise SystemExit(f"{name}：ops 不能为空")
    op_ids = [op["op_id"] for op in ops]
    if len(set(op_ids)) != len(op_ids):
        raise SystemExit(f"{name}：op_id 重复")

    splits = list(spec.get("batches") or [])
    if splits != sorted(set(splits)) or any(not 0 < s < len(ops) for s in splits):
        raise SystemExit(f"{name}：batches 切点必须是递增的 (0, {len(ops)}) 内整数")
    expected, applied = merged_state(
        spec["initial"], ops, root / f"{index:02d}-run.db", splits
    )
    if applied != len(ops):
        raise SystemExit(f"{name}：只录入了 {applied}/{len(ops)} 条 op（op_id 或 (device,seq) 撞了）")

    # initial 用归一化后的形态，保证「装载 initial 再合并」得到同一个 expected。
    expected_norm, _ = merged_state(
        initial, ops, root / f"{index:02d}-run2.db", splits
    )
    if expected_norm != expected:  # pragma: no cover - 归一化应该幂等
        raise SystemExit(f"{name}：initial 归一化改变了结果")

    row = dict(spec)
    row["initial"] = initial
    row["expected"] = expected
    return row


def main() -> int:
    specs = build_vectors()
    with tempfile.TemporaryDirectory(prefix="stockloc-vectors-") as tmp:
        root = Path(tmp)
        vectors = [materialize(i, spec, root) for i, spec in enumerate(specs)]

    document = {
        "format": 1,
        "generated_by": "tests/vectors/build_vectors.py",
        "source": "stockloc/replay.py (apply_ops / _blocked / fold_qty) + stockloc/ops.py",
        "conventions": CONVENTIONS,
        "vector_count": len(vectors),
        "vectors": vectors,
    }
    text = json.dumps(document, ensure_ascii=False, sort_keys=True, indent=2) + "\n"
    with open(OUT, "w", encoding="utf-8", newline="\n") as fh:
        fh.write(text)

    as_implemented = [v["name"] for v in vectors if v["semantics"] == "as_implemented"]
    print(f"写入 {OUT}")
    print(f"向量 {len(vectors)} 条，其中 as_implemented {len(as_implemented)} 条：")
    for name in as_implemented:
        print(f"  - {name}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
