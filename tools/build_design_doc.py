"""生成《库位管家 StockLoc · 项目说明》Word 文档。

两部分：问题描述 / 技术方案与落地计划。每部分控制在 2000 字以内，
脚本末尾统计并断言。语气按自用工程笔记写，不做方案书腔。
"""

from __future__ import annotations

import re
from pathlib import Path

from docx import Document
from docx.enum.table import WD_TABLE_ALIGNMENT
from docx.enum.text import WD_ALIGN_PARAGRAPH, WD_LINE_SPACING
from docx.oxml import OxmlElement
from docx.oxml.ns import qn
from docx.shared import Cm, Pt, RGBColor

OUT = Path(__file__).resolve().parents[1] / "docs" / "库位管家-StockLoc-项目说明.docx"

HEAD_FONT = "微软雅黑"
BODY_FONT = "宋体"
CODE_FONT = "Consolas"
INK = RGBColor(0x1B, 0x23, 0x31)
BLUE = RGBColor(0x2F, 0x6F, 0xED)
GREY = RGBColor(0x5A, 0x66, 0x7A)

doc = Document()

# ------------------------------------------------------------------ 字数统计
CUR = {"part": None}
COUNT: dict[str, list[str]] = {}


def begin(part: str) -> None:
    CUR["part"] = part
    COUNT[part] = []


def note(text: str) -> None:
    if CUR["part"]:
        COUNT[CUR["part"]].append(text)


def chars(part: str) -> int:
    return len(re.sub(r"\s", "", "".join(COUNT[part])))


def set_font(run, name: str, size: float | None = None, bold: bool | None = None,
             color: RGBColor | None = None) -> None:
    run.font.name = name
    rpr = run._element.get_or_add_rPr()
    rfonts = rpr.find(qn("w:rFonts"))
    if rfonts is None:
        rfonts = rpr.makeelement(qn("w:rFonts"), {})
        rpr.append(rfonts)
    rfonts.set(qn("w:eastAsia"), name)
    rfonts.set(qn("w:ascii"), name)
    rfonts.set(qn("w:hAnsi"), name)
    if size is not None:
        run.font.size = Pt(size)
    if bold is not None:
        run.font.bold = bold
    if color is not None:
        run.font.color.rgb = color


def style_font(style, name: str, size: float, bold: bool = False,
               color: RGBColor | None = None) -> None:
    style.font.name = name
    style.font.size = Pt(size)
    style.font.bold = bold
    if color is not None:
        style.font.color.rgb = color
    rpr = style.element.get_or_add_rPr()
    rfonts = rpr.find(qn("w:rFonts"))
    if rfonts is None:
        rfonts = rpr.makeelement(qn("w:rFonts"), {})
        rpr.append(rfonts)
    rfonts.set(qn("w:eastAsia"), name)
    rfonts.set(qn("w:ascii"), name)
    rfonts.set(qn("w:hAnsi"), name)


def shade(cell, hexcolor: str) -> None:
    tcPr = cell._tc.get_or_add_tcPr()
    shd = OxmlElement("w:shd")
    shd.set(qn("w:val"), "clear")
    shd.set(qn("w:color"), "auto")
    shd.set(qn("w:fill"), hexcolor)
    tcPr.append(shd)


# ------------------------------------------------------------------ 版式
sec = doc.sections[0]
sec.page_height = Cm(29.7)
sec.page_width = Cm(21.0)
sec.top_margin = Cm(2.2)
sec.bottom_margin = Cm(2.2)
sec.left_margin = Cm(2.4)
sec.right_margin = Cm(2.2)

normal = doc.styles["Normal"]
style_font(normal, BODY_FONT, 10.5, color=INK)
normal.paragraph_format.line_spacing_rule = WD_LINE_SPACING.MULTIPLE
normal.paragraph_format.line_spacing = 1.35
normal.paragraph_format.space_after = Pt(4)

names = [s.name for s in doc.styles]
for name, size, before, color in (
    ("Heading 1", 16, 18, BLUE),
    ("Heading 2", 12.5, 12, INK),
):
    if name in names:
        st = doc.styles[name]
        style_font(st, HEAD_FONT, size, bold=True, color=color)
        st.paragraph_format.space_before = Pt(before)
        st.paragraph_format.space_after = Pt(6)


def h(text: str, level: int = 1):
    par = doc.add_heading(text, level=level)
    par.paragraph_format.keep_with_next = True
    for r in par.runs:
        set_font(r, HEAD_FONT, 16 if level == 1 else 12.5, bold=True,
                 color=BLUE if level == 1 else INK)
    note(text)
    return par


def p(text: str, *, indent: bool = True, size: float = 10.5,
      color: RGBColor | None = None, before: float = 0, after: float = 4):
    par = doc.add_paragraph()
    par.paragraph_format.space_before = Pt(before)
    par.paragraph_format.space_after = Pt(after)
    if indent:
        par.paragraph_format.first_line_indent = Pt(size * 2)
    r = par.add_run(text)
    set_font(r, BODY_FONT, size, color=color or INK)
    note(text)
    return par


def code(text: str):
    par = doc.add_paragraph()
    par.paragraph_format.left_indent = Cm(0.85)
    par.paragraph_format.space_before = Pt(2)
    par.paragraph_format.space_after = Pt(4)
    par.paragraph_format.line_spacing = 1.1
    r = par.add_run(text)
    set_font(r, CODE_FONT, 9, color=RGBColor(0x2A, 0x33, 0x44))
    note(text)
    return par


def sub(text: str):
    par = doc.add_paragraph()
    par.paragraph_format.space_before = Pt(5)
    par.paragraph_format.space_after = Pt(1)
    par.paragraph_format.keep_with_next = True
    r = par.add_run(text)
    set_font(r, HEAD_FONT, 10.5, bold=True, color=INK)
    note(text)
    return par


def bullet(text: str, lead: str | None = None):
    par = doc.add_paragraph(style="List Bullet")
    par.paragraph_format.space_after = Pt(2)
    par.paragraph_format.line_spacing = 1.3
    if lead:
        r0 = par.add_run(lead)
        set_font(r0, BODY_FONT, 10.5, bold=True)
        note(lead)
    r = par.add_run(text)
    set_font(r, BODY_FONT, 10.5)
    note(text)
    return par


def table(headers: list[str], rows: list[list[str]], widths: list[float],
          caption: str | None = None, size: float = 9.0):
    if caption:
        par = doc.add_paragraph()
        par.paragraph_format.space_before = Pt(6)
        par.paragraph_format.space_after = Pt(2)
        r = par.add_run(caption)
        set_font(r, HEAD_FONT, size, bold=True, color=GREY)
    t = doc.add_table(rows=1, cols=len(headers))
    t.style = "Table Grid"
    t.alignment = WD_TABLE_ALIGNMENT.CENTER
    t.autofit = False
    for i, text in enumerate(headers):
        cell = t.rows[0].cells[i]
        cell.text = ""
        shade(cell, "EEF2FB")
        par = cell.paragraphs[0]
        par.paragraph_format.space_after = Pt(0)
        par.paragraph_format.line_spacing = 1.1
        r = par.add_run(text)
        set_font(r, HEAD_FONT, size, bold=True)
        note(text)
    for row in rows:
        cells = t.add_row().cells
        for i, text in enumerate(row):
            cells[i].text = ""
            par = cells[i].paragraphs[0]
            par.paragraph_format.space_after = Pt(0)
            par.paragraph_format.line_spacing = 1.15
            r = par.add_run(text)
            set_font(r, BODY_FONT, size)
            note(text)
    for row in t.rows:
        trPr = row._tr.get_or_add_trPr()
        trPr.append(OxmlElement("w:cantSplit"))
        for i, w in enumerate(widths):
            row.cells[i].width = Cm(w)
    for i, w in enumerate(widths):
        t.columns[i].width = Cm(w)
    tblPr = t._tbl.tblPr
    tblW = OxmlElement("w:tblW")
    tblW.set(qn("w:type"), "dxa")
    tblW.set(qn("w:w"), str(int(sum(widths) / 2.54 * 1440)))
    tblPr.append(tblW)
    gap = doc.add_paragraph()
    gap.paragraph_format.space_before = Pt(0)
    gap.paragraph_format.space_after = Pt(0)
    gap.paragraph_format.line_spacing = Pt(5)
    return t


# ------------------------------------------------------------------ 封面
def line(text: str, size: float, bold: bool = False, color: RGBColor = INK,
         before: float = 0, after: float = 0):
    par = doc.add_paragraph()
    par.alignment = WD_ALIGN_PARAGRAPH.CENTER
    par.paragraph_format.space_before = Pt(before)
    par.paragraph_format.space_after = Pt(after)
    r = par.add_run(text)
    set_font(r, HEAD_FONT, size, bold=bold, color=color)


line("库位管家 StockLoc", 30, bold=True, color=BLUE, before=100, after=8)
line("元件库位与 BOM 分析", 16, bold=True, after=26)
line("项目说明", 13, color=GREY, after=4)
line("问题描述　技术方案与落地计划", 10.5, color=GREY, after=130)
line("二〇二六年十一月", 10.5, color=GREY, after=8)
line("桌面端 v0.1.0　手机端 v1.1.17", 9.5, color=GREY, after=2)
line("Windows 10 / 11　macOS　Android", 9.5, color=GREY)

doc.add_page_break()

# ================================================================== 一
begin("问题描述")
h("问题描述")

p("我做小批量打样，也修板子。抽屉里三十多个元件盒，装贴片阻容和常用芯片。料买回来是整盘整袋，"
  "拆开用一点，剩下的塞进格子，然后就忘了。")

sub("找不到")
p("想焊一块板先把料凑齐，平均一小时。脑子里的索引是“电阻在那个蓝盒子”，不是“R-0603-10K 在第几格”，"
  "盒子一多连蓝盒子都不确定。")

sub("建不起档")
p("试过 Excel，一格一行，56 格抄四十分钟，抄完还得拍照对位置。抄一盒能干，抄十盒就放弃了。")

sub("库存不准")
p("焊的时候从格子里抠，抠完没人记。下次要用发现没了，或者以为没了其实还有半盘。盘一次两小时，"
  "一个月能坚持一次。")

sub("买料和归位脱节")
p("下单在一处，收货在另一处，上架在第三处。买回来先堆桌上，堆一个月，最后按“有空格就塞”处理掉。")

sub("缺料算不清")
p("BOM 导出来是 Excel，得跟库存手工对。料号写法不统一，4.7K、4K7、4700 是同一个东西；"
  "封装有时写有时不写，0603 和 0805 差一个字都不能混。")

sub("焊接和共用都没账")
p("一块板八十到三百个位号，边焊边在纸上划，焊完对不上账。教学和共享工位更明显，谁拿的、还剩多少全靠自觉。")

p("还有一项容易被忽略的成本：错料。焊错 10K 和 100K，板子能亮但功能不对，查起来半天。")

p("现有工具都不合用。Excel 记得住数量，记不住照片和位置；通用库存软件要先建料号再挂仓位，"
  "元件却是按盒买按盒摆的，顺序反了。")

p("所以范围划得很窄，做和不做都写在表里。")

table(["做", "不做"],
      [["个人或三五人的工作室，几百到几千个格位", "采购审批、财务对账这类 ERP 的活"],
       ["一年几块到几十块板的小批量", "多人协作与权限体系"],
       ["沿用现有盒子，不做改造", "给每盘料、每一个格子贴二维码"]],
      [7.4, 7.4],
      caption="表 1　范围边界",
      size=8.0)

# ================================================================== 二
doc.add_page_break()
begin("技术方案与落地计划")
h("技术方案与落地计划")

p("桌面端是 Python 3.12 加 PySide6 6.11 的单进程程序，约三万七千行；手机端 Flutter，约两万六千行。"
  "数据在本机 SQLite，一个文件，备份就是复制 data 目录。两端两条通路：同局域网 HTTPS 直连，"
  "跨网走 WebDAV 同步操作日志。识图和同步都可选。")

sub("数据模型以盒子为第一实体")
p("第一张表是 boxes：行列数、单格实际尺寸（默认 25×22 mm）、分区、一张实拍照片。"
  "slots 是格子，parts 是挂在格子上的属性。这么定是因为建库路径最短：新建盒子、拍照、"
  "逐格核对、勾选写入，56 格十分钟。反过来先建档案再挂位置，一盒要点两百下。")

sub("写入只有一个入口")
p("界面层没有裸 SQL，所有写走 Store，每次写同时追加一条 op 带混合逻辑时钟。这结构本来只为留变动记录，"
  "后来发现顺带把同步解决了：多设备传的就是这些 op，重放即得状态，同字段按 HLC 取大；"
  "HLC 是毫秒、计数器、设备拼成的字符串，比较就是字符串比较。")

sub("识图链路")
p("照片先进纠正：OpenCV 找四角、透视拉直、裁到盒子、按行列转正；找不到边就直接往下走。切格后每格留实图。"
  "读值交给视觉模型，按格返回行列号、原始文字、料号、名称；封装、耐压、介质、精度不进提示词，"
  "本地用规则从原始文字里解，省 token 也免得模型瞎编。名称按立创 33 个大类、454 个小类归一。"
  "最后停在确认页，逐格核对完才写库。")
p("读不出来有三级退路，任一级失败都往下掉：视觉模型、本地 OCR（Windows 系统 OCR，macOS Vision）、"
  "手动对格。数量读不到就记“未知”，不填 0 也不填 1。")

sub("成本")
p("整图只让模型返回有字的格子，每格五个值；长边按格数压到 1280 或 1440 px；输出预算 1.2k 加 80 乘格数，"
  "上限 8k。实测 28 格一盒 956 输入 token、350 到 500 输出，一分钱出头。")

sub("焊接辅助不重写别人的界面")
p("用嘉立创导出的 InteractiveBOM HTML，运行时往 BOM 表注入一列“元件位置”，每两秒检查页面在不在、"
  "重渲染就补回来；3D 高亮走引擎自己的 setModelChecked。匹配分两类：阻容按数值归一后对 value 加封装，"
  "4.7K 对得上 4K7，0603 不顶 0805；芯片和连接器按型号数字对。对不上显示灰色“—”，不猜。"
  "扣库存只认面板勾选框，单向驱动“已焊接”；反过来监听会重复触发，扣两次。")

sub("标签按 20×15 mm 打")
p("203 dpi 下 160×120 点。先画在 4 倍画布再按面积平均降采样成灰度，小字号能看清全靠这一步。"
  "汉印这台的位图协议跟 TSPL 不一样，逐字节对过：每 10 行一条变体 GS v 0，前面 260 个 0x00 加 GS setp 01，"
  "末尾 12 0C，位图 1 是黑。BLE 三档（20 字节每片、按 MTU 分片、快速 4KB），吞吐全看对端缓冲。")

sub("同步传日志不传库")
p("段文件按设备分目录，每段五百条 op、256 KB 封顶，压实成 .jsonl.gz 但不删行，墓碑保留。"
  "新设备拉全量段文件就能还原，删掉的东西不会过两天又回来。")

sub("手机端不是遥控器")
p("自带 sqflite 和发件箱，连不上电脑照样查、改数量、拍照；拍照直接打 AI 不经过电脑，电脑不开也能建档。"
  "同局域网扫码配对，自动填地址和六位码，之后走 Bearer，写操作带 X-StockLoc-Write 头。"
  "手机端没有透视纠正，斜拍明显掉识别率，界面上直接写了。")

sub("验证方式")
p("桌面 43 个测试模块全部无头跑，测试进程里把 MessageBox 和 exec 换成不阻塞返回值；"
  "手机端 46 个 Dart 测试文件。识图、重排、焊接匹配都抽成纯函数，不接界面单独跑。")

sub("落地：从能跑变成敢给人用")
p("功能齐了，入库、库位图、BOM 分析、焊接辅助、标签打印、手机端都在跑，但只用在我自己的库上，规模几百格。"
  "计划重点不是加功能，是把它交给别人也不出事。单人业余每周十小时，四个阶段合计约两个月；"
  "瓶颈不是写代码，是真实数据录入和反馈，压不动。")

table(["阶段", "周期", "做什么", "验收"],
      [["一　全量迁移", "两周", "把自己所有盒子录进去，目标一千格以上，看搜索响应和切格识别率",
                "随机抽二十格，实物和库对得上"],
       ["二　稳定性与边界", "三周", "机型与固件适配清单；BLE 断点续传；识图长尾样本做回归集；"
                                  "断电、误删的恢复路径",
        "连续两周不用手动改库"],
       ["三　打包分发", "一周", "单文件 exe 加启动引导；签名 APK；一页纸上手说明",
        "干净机器从零装到打出第一张标签"],
       ["四　小范围试用", "一个月", "找三到五个场景不同的人用，收集卡在哪一步然后放弃",
        "按卡点排序改一轮，再发一版"]],
      [3.2, 2.0, 6.6, 4.0],
      caption="表 2　四个阶段")

p("长期可选项：条码扫格子（前提是不用改造盒子）、多库并存、只读 Web 看板、按封装推荐布局。"
  "都不进当前计划，免得主线被拉长。")

sub("主要风险")
bullet("对策是找不到就跳过，保留手动填位置；最坏少一列信息，不影响焊接主流程。", "立创页面改版，注入列失效。")
bullet("接口层和提示词隔离，本地 OCR 保底。涨价影响成本，不影响可用性。", "AI 接口变动或涨价。")
bullet("数据库为准，标签只做当场识别，褪色就重打。", "热敏标签褪色。")
bullet("关键逻辑有测试覆盖，外部依赖能少则少，文档写清楚为什么这么选。", "单人维护。")

doc.save(OUT)

for part, n in ((k, chars(k)) for k in COUNT):
    print(f"{part}: {n} 字")
    assert n <= 2000, f"{part} 超过 2000 字：{n}"

chk = Document(OUT)
joined = "\n".join(par.text for par in chk.paragraphs)
for key in ("问题描述", "技术方案与落地计划", "主要风险"):
    assert key in joined, key
print("saved", OUT)
print("paragraphs", len(chk.paragraphs), "tables", len(chk.tables))
