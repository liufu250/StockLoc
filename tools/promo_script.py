"""宣传片脚本：分镜、旁白、截图。

一个分镜 = 一段旁白 + 一张（或几张）截图。旁白按句合成，
每句同时当字幕用，所以句子别太长。

截图一律整窗等比显示：只按卡片高度缩放，宽度自然延伸，绝不裁边、
绝不拉伸，保证看到的就是软件真实的样子。
"""

from __future__ import annotations

from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SHOTS = ROOT / "docs" / "宣传页" / "shots"
PHONE = ROOT / "mobile_app" / "test" / "promo"
BUILD = ROOT / "docs" / "宣传页" / "video"

VOICE = "zh-CN-XiaoyiNeural"
RATE = "+8%"
PITCH = "+0Hz"

# 小米 MiMo TTS（provider=http 时用）：声音 + 风格提示词
MIMO_MODEL = "mimo-v2.5-tts"
MIMO_VOICE = "茉莉"
MIMO_STYLE = (
    "一段产品宣传片的旁白，女声，普通话标准，吐字清楚。"
    "像在给同事介绍自己天天用的工具，语气自信、松弛，不要播音腔，"
    "也不要夸张的抑扬顿挫。语速比日常说话稍快一点，句末自然落下。"
)

# 实拍片段：逐帧 jpg，按 fps 播放，放完停在最后一帧
FILM_DIR = SHOTS / "film" / "label"
FILM_FPS = 30
FILM_AUDIO = BUILD / "voice" / "film_source.wav"  # 原片音轨（低于门限会自动静音）
FILM_GATE_DB = -60.0  # 只有彻底没声音才跳过，哪怕很轻也要用原声

# 每句之间的停顿、整段前后的留白（秒）
LEAD = 0.55
TAIL = 1.00
OVERLAP = 0.45

SCENES = [
    {
        "id": "intro",
        "kind": "title",
        "lines": [
            "元件越买越多，盒子越堆越高。",
            "库位管家，让每一格都能被搜到。",
        ],
    },
    {
        "id": "stock_in",
        "kind": "shot",
        "chapter": "购买订单入库",
        "image": "ai_order.png",
        "lines": [
            "点开「购买订单入库」，把淘宝或其他平台的订单导进去。",
            "AI 自动识别元件信息和数量。",
            "确认之后放进待入库。",
        ],
        "shots": [{"image": "pending.png", "sent": 2}],
        "pointer": [
            {"sent": 0, "to": (0.500, 0.190)},  # 粘贴订单的文本框
            {"sent": 1, "to": (0.099, 0.314)},  # 「AI 解析」
            {"sent": 2, "to": (0.250, 0.256)},  # 待入库里刚到的那一批
        ],
    },
    {
        "id": "inventory",
        "kind": "shot",
        "chapter": "库存查询",
        "image": "inventory.png",
        "lines": [
            "输入料号、名称、封装，或者盒号，结果立刻出来。",
            "双击一条元件，直接跳到库位图。",
        ],
        "pointer": [
            {"sent": 0, "to": (0.329, 0.081)},  # 搜索框
            {"sent": 1, "to": (0.080, 0.194)},  # 高亮的那一条
        ],
    },
    {
        "id": "map",
        "kind": "shot",
        "chapter": "库位图",
        "image": "map.png",
        "lines": [
            "这里放着库存里所有元件的信息。",
            "双击单个格子，可以改名字、数量、封装，拖动就能换位置。",
            "待入库的元件也能在这里快捷填进去，顺手打个标签。",
        ],
        "pointer": [
            {"sent": 0, "to": (0.309, 0.197)},  # 第一格
            {"sent": 1, "to": (0.505, 0.380)},  # 选中的格子，拖动换位置
        ],
    },
    {
        "id": "label",
        "kind": "shot",
        "chapter": "标签打印",
        "image": "map.png",
        "inset": {"image": "label_panel.png", "at": 0.7, "size": (380, 490)},
        "lines": [
            "标签自动排版，很长的元件名不用手动调，还做了抗锯齿，印出来清楚。",
            "标签纸大小可以自己改。",
        ],
        "pointer": [
            {"sent": 0, "to": (0.760, 0.470)},  # 标签预览
            {"sent": 1, "to": (0.720, 0.170)},  # 尺寸输入框
        ],
    },
    {
        "id": "film",
        "kind": "film",
        "chapter": "标签打印 · 实拍",
        "film": True,
        "lines": [
            "蓝牙、USB 标签打印机连上就能用，料号、封装、数量都在上面。",
        ],
    },
    {
        "id": "ocr",
        "kind": "shot",
        "chapter": "拍照识图",
        "image": "ocr_review.png",
        "lines": [
            "盒子不小心打乱了，或者里面本来就有料，又不想一格一格录。",
            "拍一张照片，AI 会逐格读出料号、封装和耐压。",
            "核对页按格位编号排好，能改，也能批量填。",
            "打乱了也不怕，拍照重排能把每条数据对回原来的格位。",
        ],
        "shots": [{"image": "map.png", "sent": 3}],
        "pointer": [
            {"sent": 1, "to": (0.050, 0.125)},  # 第一格实图
            {"sent": 2, "to": (0.815, 0.968)},  # 「写入勾选格位」
            {"sent": 3, "to": (0.822, 0.074)},  # 「AI 重排」
        ],
    },
    {
        "id": "bom",
        "kind": "shot",
        "chapter": "备料",
        "image": "bom.png",
        "lines": [
            "做板子之前，先在「备料」页把 BOM 导进来，填上板子数量，运行分析。",
            "有库位的料排在前面，缺的排在后面。",
            "齐套率、缺料数、待采购，一眼就能看到。",
            "数量不齐的会标出缺多少，导出交给采购很方便。",
        ],
        "shots": [{"image": "purchase.png", "sent": 3}],
        "pointer": [
            {"sent": 0, "to": (0.113, 0.217)},  # 「运行分析」
            {"sent": 2, "to": (0.862, 0.083)},  # 「采购单…」
            {"sent": 3, "to": (0.206, 0.959)},  # 「导出 CSV」
        ],
    },
    {
        "id": "weld",
        "kind": "shot",
        "chapter": "焊接辅助",
        "image": "weld.png",
        "lines": [
            "导入一份焊接辅助页面。",
            "运行分析贴片元件，按顶层、底层、直插分组。",
            "再按贴装顺序排好，同一个型号不用找两次料。",
            "勾掉焊好的位号，库存跟着自动扣减。",
            "贴片机以后也会接进来，就是那台机器还没舍得买。",
        ],
        "pointer": [
            {"sent": 1, "to": (0.150, 0.175)},  # 顶层 / 直插 分组标签
            {"sent": 2, "to": (0.120, 0.330)},  # 位号行
            {"sent": 3, "to": (0.100, 0.820)},  # 详情里这条料在哪个格子
        ],
    },
    {
        "id": "log",
        "kind": "shot",
        "chapter": "变动记录",
        "image": "log.png",
        "lines": [
            "每一次入库、扣料、改格位，都记在变动记录里。",
            "出错了，选中那一次，一键撤销。",
            "相邻的操作会合并成一次，不会刷屏。",
        ],
        "pointer": [
            {"sent": 0, "to": (0.300, 0.258)},  # 一条记录
            {"sent": 1, "to": (0.101, 0.299)},  # 选中它再撤销
        ],
    },
    {
        "id": "outro",
        "kind": "phone",
        "chapter": "手机端",
        "image": "phone_home.png",
        "shots": [
            {"image": "phone_pending.png", "sent": 1},
            {"image": "phone_weld.png", "sent": 2},
        ],
        "lines": [
            "手机端也能拍照入库，连回电脑自动同步。",
            "数据可以存在本地，也可以存在云端。",
            "焊接辅助，手机上也能用。",
        ],
        "pointer": [
            {"sent": 0, "to": (0.500, 0.940)},  # 底部标签栏
            {"sent": 2, "to": (0.700, 0.940)},  # 焊接页
        ],
    },
]


def scene_text(scene: dict) -> str:
    return "".join(scene["lines"])


def total_lines() -> list[str]:
    out: list[str] = []
    for scene in SCENES:
        out.extend(scene["lines"])
    return out
