"""立创商城元器件目录的大类 / 小类。

数据来源：2026-10-29 抓取 https://www.szlcsc.com/ 首页内嵌 catalog JSON
（字段 catalogId / catalogName / parentId，parentId=1 下为电子元器件大类）。
33 个大类、454 个小类，名称按页面原样保留（含空格/斜杠）。
不要按左侧导航组名或印象补分类；触摸芯片、NTC/PTC、光敏电阻实际在“传感器”，
压敏电阻在“TVS / 保险丝 / 板级保护”，DCDC/LDO 在“电源管理”。

小类是存进 `parts.name` 的类型（`Slot.name` 从它带出）；大类由小类反查，
只用于显示和分组，不改数据库结构。
"""

from __future__ import annotations

import re

from .chip_models import guess_minor

CATEGORY_GROUPS: list[tuple[str, list[str]]] = [
    (
        "电阻",
        [
            "排阻",
            "贴片电阻",
            "可调电阻 / 电位器",
            "电流采样电阻 / 分流器",
            "铝壳 / 瓷管电阻",
            "插件电阻",
        ],
    ),
    (
        "电容",
        [
            "贴片电容(MLCC)",
            "钽电容",
            "直插铝电解电容",
            "贴片型铝电解电容",
            "直插瓷片电容",
            "直插独石电容(MLCC)",
            "安规电容",
            "可调电容",
            "聚丙烯膜电容(CBB)",
            "固态电容",
            "超级电容器",
            "薄膜电容",
            "氧化铌电容",
            "排容",
            "螺栓型铝电解电容",
            "牛角型电解电容",
            "纸介质电容",
            "云母和PTFE电容",
            "硅电容",
            "锂离子电容",
            "固液混合铝电解电容器",
            "盘式电容",
        ],
    ),
    (
        "电感 / 线圈 / 变压器",
        [
            "贴片电感",
            "网口变压器",
            "功率电感",
            "电源变压器",
            "互感器",
            "预售阻容感",
            "脉冲变压器",
            "音频变压器",
            "可调电感器",
            "无线充电线圈",
            "电感变压器附件",
            "色环 / 插件电感",
            "一体成型电感",
        ],
    ),
    (
        "二极管",
        [
            "稳压二极管",
            "通用二极管",
            "快恢复 / 高效率二极管",
            "肖特基二极管",
            "整流桥",
            "开关二极管",
            "触发二极管",
            "雪崩二极管",
            "变容二极管",
            "超势垒整流器(SBR)",
            "PIN二极管",
        ],
    ),
    (
        "三极管 / MOS管 / 晶体管",
        [
            "三极管(BJT)",
            "场效应管(MOSFET)",
            "晶闸管(可控硅) / 模块",
            "达林顿管",
            "静电和浪涌保护(TVS / ESD)",
            "数字晶体管",
            "IGBT管 / 模块",
            "结型场效应管(JFET)",
            "预售晶体管",
            "半导体放电管(TSS)",
            "智能功率模块(IPM)",
            "达林顿晶体管阵列",
        ],
    ),
    (
        "振荡器 / 谐振器",
        [
            "有源晶振",
            "SAW谐振器(无源)",
            "陶瓷谐振器(无源)",
            "无源晶振",
            "预编程振荡器",
            "压控晶体振荡器(VCXO)",
            "温度补偿晶体振荡器(TCXO)",
            "恒温晶体振荡器(OCXO)",
            "SAW振荡器(有源)",
            "压控振荡器(VCO)",
            "数控振荡器(DCO)",
            "压控温补振荡器(VCTXO)",
            "热敏谐振器(无源)",
            "扩频振荡器",
        ],
    ),
    (
        "连接器",
        [
            "IC / 晶体管插座",
            "USB连接器",
            "弹簧式接线端子",
            "以太网连接器(RJ45 RJ11)",
            "纽扣与条形电池连接器",
            "FFC / FPC连接器",
            "DC电源连接器",
            "音频连接器(耳机)",
            "D-Sub / VGA连接器",
            "SIM卡连接器",
            "排针",
            "排母",
            "短路帽 / 跳线帽",
            "圆形(线缆)连接器",
            "光纤连接器",
            "FFC连接线(柔性扁平线缆)",
            "DVI连接器",
            "板对板与背板连接器",
            "IDC刺破式连接器(牛角 / 简牛)",
            "HDMI连接器",
            "连接器附件",
            "测试点 / 测试环",
            "胶壳(线对板 / 线对线)",
            "线对板针座",
            "胶壳端子",
            "插拔式接线端子",
            "RF射频同轴连接器",
            "栅栏式接线端子",
            "连接器外壳",
            "金手指连接器",
            "螺钉式接线端子",
            "光伏(太阳能板)连接器",
            "预售连接器",
            "SD卡 / 存储卡连接器",
            "汽车连接器",
            "Pogo Pin弹簧探针连接器",
            "布线快速连接式接线端子",
            "插针 / 插孔",
            "刀片 / 弹片接触电池连接器",
            "XLR(卡侬)连接器",
            "圆形DIN连接器",
            "光模块连接器",
            "PCI / PCIe连接器",
            "硬盘连接器(SAS / SATA / M.2)",
            "内存条连接器(DDR)",
            "DisplayPort(DP)连接器",
            "IEEE 1394 / 火线连接器",
            "AC电源连接器",
            "Micro-Match 连接器",
            "DIN41612连接器",
            "馈电 / 射频绝缘子",
            "莲花接口 / RCA连接器",
        ],
    ),
    (
        "电源管理",
        [
            "线性稳压器(LDO)",
            "AC-DC控制器和稳压器",
            "DC-DC电源芯片",
            "专业电源管理(PMIC)",
            "电压基准芯片",
            "电机驱动芯片",
            "电池管理",
            "监控和复位芯片",
            "功率电子开关",
            "以太网供电(PoE)控制器",
            "电流源 / 恒流源",
            "无线充放电芯片",
            "浪涌保护器",
            "LED保护",
            "电荷泵",
            "隔离式DC / DC转换器",
            "隔离式栅极驱动器",
            "变压器驱动器",
            "漏电保护芯片",
            "功率因数校正(PFC)控制器",
            "同步整流控制器",
            "快充协议芯片",
            "理想二极管 / ORing控制器",
            "电源时序控制",
        ],
    ),
    (
        "音频器件 / 振动马达",
        [
            "蜂鸣器",
            "扬声器 / 喇叭",
            "咪头 / 麦克风",
            "振动马达",
            "MEMS麦克风",
            "蜂鸣片",
        ],
    ),
    (
        "TVS / 保险丝 / 板级保护",
        [
            "温度保险丝(TCO)",
            "保险丝座(盒)",
            "压敏电阻",
            "汽车保险丝",
            "一次性保险丝",
            "自恢复保险丝",
            "气体放电管(GDT)",
            "玻璃放电管",
        ],
    ),
    (
        "按键 / 开关",
        [
            "船型开关",
            "按键开关",
            "行程开关",
            "轻触开关",
            "拨码开关",
            "多功能开关",
            "滑动开关",
            "旋转编码器",
            "锅仔片",
            "旋转开关",
            "开关配件 / 盖帽",
            "专用开关",
            "机械键盘轴",
            "直键开关",
            "钮子开关",
            "旋转编码开关",
            "拨轮开关",
            "多向开关",
            "操纵杆 / 导航开关",
        ],
    ),
    (
        "光电器件",
        [
            "光电二极管",
            "槽型光电开关(光电晶体管输出)",
            "发光二极管 / LED",
            "红外发射管",
            "光电附件",
            "IrDA红外收发模块",
            "光纤收发器",
            "红外遥控接收头(IRM)",
            "反射式光电开关",
            "COB光源",
            "紫外线LED(UVLED)",
            "光电晶体管",
            "激光二极管",
            "RGB LED",
            "RGB LED(内置IC)",
        ],
    ),
    (
        "单片机 / 微控制器",
        [
            "预售MCU",
            "数字信号处理器(DSP / DSC)",
            "单片机(MCU / MPU / SOC)",
            "可编程逻辑器件(CPLD / FPGA)",
        ],
    ),
    (
        "逻辑器件",
        [
            "转换器 / 电平移位器",
            "触发器",
            "信号开关 / 编解码器 / 多路复用器",
            "特殊逻辑IC",
            "移位寄存器",
            "计数器 / 分频器",
            "逻辑门",
            "缓冲器 / 驱动器 / 收发器",
            "锁存器",
            "单稳态多谐振荡器",
            "FIFO存储器",
            "反相器",
            "数字比较器",
            "奇偶生成器 / 校验器",
        ],
    ),
    (
        "时钟和定时",
        [
            "实时时钟(RTC)",
            "专用时钟 / 计时",
            "时钟缓冲器 / 驱动器 / 分配器",
            "时钟发生器 / 频率合成器 / PLL",
            "时钟消抖",
            "定时器 / 计时器",
            "时钟延迟",
            "时钟提取和数据恢复",
            "555定时器 / 计时器",
            "网络时钟同步(SyncE,IEEE 1588)",
            "时钟倍频器",
        ],
    ),
    (
        "存储器",
        [
            "NOR FLASH",
            "EEPROM",
            "静态随机存取存储器(SRAM)",
            "铁电存储器(FRAM)",
            "字库芯片",
            "非易失性存储器(ROM)",
            "DDR SDRAM",
            "同步动态随机存取内存(SDRAM)",
            "存储器控制器",
            "FPGA配置用存储器",
            "多芯片封装存储器",
            "NAND FLASH",
            "eMMC",
            "随机存取存储器(RAM)",
            "动态随机存取存储器(DRAM)",
            "UFS",
            "SSRAM(同步静态)",
            "PSRAM(伪静态)",
            "nvSRAM(掉电保持)",
            "iButton纽扣状存储器",
        ],
    ),
    (
        "传感器",
        [
            "NTC热敏电阻",
            "PTC热敏电阻",
            "光敏电阻",
            "温度传感器",
            "图像传感器",
            "姿态传感器 / 陀螺仪",
            "触摸芯片",
            "温湿度传感器",
            "环境光传感器",
            "温控开关",
            "气体传感器",
            "压力传感器",
            "传感器模块",
            "专用传感器",
            "光纤 / 激光传感器",
            "位置传感器",
            "超声波收发器",
            "力传感器与测压元件",
            "槽型光电开关(逻辑输出)",
            "液位传感器",
            "振动传感器",
            "人体感应传感器",
            "接近传感器",
            "心率传感器",
            "流量传感器",
            "差压传感器",
            "PM2.5传感器",
            "气体流量传感器",
            "VOC传感器",
            "电容传感IC",
        ],
    ),
    (
        "运算放大器 / 比较器",
        [
            "运算放大器",
            "比较器",
            "音频功率放大器",
            "仪表放大器",
            "精密运放",
            "FET输入运放",
            "差分运放",
            "特殊功能放大器",
            "线性 - 模拟乘法器 / 除法器",
            "采样 / 保持放大器",
            "视频放大器",
            "电流感应放大器",
            "可编程 / 可变增益放大器(PGA / VGA)",
        ],
    ),
    (
        "通信接口芯片",
        [
            "USB转换芯片",
            "RS232芯片",
            "RS-485 / RS-422芯片",
            "以太网收发器",
            "CAN收发器",
            "LVDS芯片",
            "模拟开关 / 多路复用器",
            "视频接口芯片",
            "电信接口IC",
            "其他接口",
            "信号缓冲器 / 中继器 / 分配器",
            "I / O扩展器",
            "LIN收发器",
            "串行器 / 解串器",
            "安全验证 / 加密芯片",
            "预售芯片",
            "模拟开关-特殊用途",
            "总线转UART",
            "PCI / PCIE接口",
            "音频接口芯片",
            "CAN控制器",
            "以太网控制器",
            "以太网交换机",
            "USB集线器",
        ],
    ),
    (
        "数码管驱动 / LED驱动",
        [
            "LED驱动",
            "LCD驱动",
            "照明驱动",
            "激光驱动",
            "数码管驱动",
            "VFD驱动",
            "OLED驱动",
        ],
    ),
    (
        "ADC / DAC / 数据转换",
        [
            "模数转换芯片ADC",
            "数模转换芯片DAC",
            "电能计量芯片",
            "数字电位器",
            "直接数字频率合成(DDS)",
            "触摸屏控制器",
            "RMS-DC转换器",
            "V / F和F / V转换芯片",
            "ADC / DAC-专用型",
            "模拟前端(AFE)",
        ],
    ),
    (
        "物联网 / 通信模块",
        [
            "WiFi模块",
            "卫星定位模块",
            "射频模块",
            "USB转换模块",
            "RFID模块",
            "2G / 3G / 4G / 5G模块",
            "LoRa模块",
            "ZigBee模块",
            "蓝牙模块",
            "CAN总线模块",
            "RS485总线模块",
            "RS232总线模块",
            "以太网模块",
        ],
    ),
    (
        "开发板 / 开发工具",
        [
            "书籍",
            "开发板",
            "仿真器 / 烧录器",
            "洞洞板 / 面包板",
            "树莓派",
            "创客教育套件",
        ],
    ),
    (
        "射频芯片 / 天线",
        [
            "无线收发芯片",
            "射频低噪声放大器",
            "天线",
            "射频开关",
            "射频卡芯片",
            "RF放大器",
            "RF混频器",
            "RF检波器",
            "RF衰减器",
            "RF耦合器",
            "双工器",
            "巴伦(balun)",
            "RF其它IC和模块",
            "RF调制器和解调器",
            "射频前端芯片",
            "射频功率放大器",
            "可调谐滤波器",
            "RF功分器 / 合路器",
            "射频连接线",
        ],
    ),
    (
        "磁珠 / 滤波器 / EMI优化",
        [
            "磁珠",
            "共模滤波器",
            "陶瓷滤波器",
            "RF滤波器",
            "声表面波滤波器(SAW)",
            "馈通电容滤波器",
            "EMI滤波器(RC,LC网络)",
            "钳位滤波器",
            "有源滤波器",
            "EMC滤波器",
            "晶体滤波器",
            "开关电容滤波器",
            "噪音抑制 / 磁性片",
        ],
    ),
    (
        "功能模块",
        [
            "其他模块",
            "音视频模块",
            "电机驱动模块",
        ],
    ),
    (
        "继电器",
        [
            "功率继电器",
            "继电器插座及配件",
            "信号继电器",
            "磁保持继电器",
            "汽车继电器",
            "簧片继电器",
            "高频 / RF继电器",
        ],
    ),
    (
        "信号隔离器件",
        [
            "数字隔离器",
            "隔离式放大器",
            "隔离式RS485 / 422收发器",
            "隔离式CAN收发器",
            "隔离式I2C",
            "隔离式ADC",
            "隔离DI / DO",
            "光耦仿真器(可替换光耦)",
            "隔离式USB芯片",
            "隔离式LVDS缓冲器",
            "隔离式比较器",
            "隔离式RS-232收发器",
            "隔离式SPI",
            "隔离式ADC(带电源)",
            "隔离式SPI(带电源)",
            "隔离式USB芯片(带电源)",
            "隔离式RS-232收发器(带电源)",
            "隔离式放大器(带电源)",
            "数字隔离器(带电源)",
            "隔离式RS485 / 422收发器(带电源)",
            "隔离式I2C(带电源)",
            "隔离式CAN收发器(带电源)",
            "隔离-固态继电器",
        ],
    ),
    (
        "光耦",
        [
            "晶体管输出光耦",
            "固态继电器(MOS输出)",
            "可控硅输出光耦",
            "逻辑输出光耦",
            "固态继电器(可控硅输出)",
            "栅极驱动光耦",
        ],
    ),
    (
        "显示屏",
        [
            "LED数码管",
            "LED点阵屏",
            "OLED显示屏",
            "LCD显示屏",
            "VFD显示屏",
            "墨水屏",
        ],
    ),
    (
        "碳化硅(SiC)器件",
        [
            "碳化硅二极管",
            "碳化硅场效应管(MOSFET)",
            "碳化硅结型场效应管(JFET)",
            "碳化硅晶闸管(可控硅)",
        ],
    ),
    (
        "氮化镓(GaN)器件",
        [
            "氮化镓晶体管(GaN HEMT)",
        ],
    ),
    (
        "端子",
        [
            "PCB焊接端子",
            "圆形端子",
            "窥口端子",
            "叉型端子",
            "钩型端子",
            "针型端子",
            "片型端子",
            "管型端子",
            "管型裸端头",
            "中间对接端子",
            "焊锡环端子",
            "插片插簧端子",
            "子弹形端子",
            "压线扣",
            "压线帽 / 闭端子",
            "免破线接线夹",
            "焊接插片端子",
            "方形铜端子",
        ],
    ),
]


MINOR_TO_MAJOR: dict[str, str] = {
    minor: major for major, minors in CATEGORY_GROUPS for minor in minors
}
NAME_PRESETS: list[str] = list(MINOR_TO_MAJOR)
OTHER_NAME = "其他"

# 只做空格/斜杠/括号/连字符等格式归一，用来匹配同一小类的不同写法。
_PUNCT_RE = re.compile(r"[\s/\\()（）\[\]【】\-_,，、;；:：·.。]+")


def _norm(text: str) -> str:
    return _PUNCT_RE.sub("", text or "").upper()


_LEAF_BY_NORM = {_norm(name): name for name in MINOR_TO_MAJOR}

# 连接器标签里常见的系列、针数和结构词。只在标签文字明确时使用；
# 不替代目录数据，也不把普通芯片/模块误判成连接器。
_WIRE_SERIES_RE = re.compile(
    r"(?:MX|XH|PH|ZH|GH|HY|SM|JST)\s*\d+(?:\.\d+)?|SH\s*1\.0",
    re.IGNORECASE,
)
_PIN_COUNT_RE = re.compile(r"(\d+)\s*(?:P(?:IN)?|针)", re.IGNORECASE)
_CONNECTOR_WORDS = (
    "连接器",
    "接插件",
    "母座",
    "公座",
    "排针",
    "排母",
    "胶壳",
    "端子",
    "针座",
    "插座",
    "母头",
    "公头",
    "母口",
    "公口",
)


def _connector_context(text: str) -> bool:
    upper = text.upper()
    if any(word in text for word in _CONNECTOR_WORDS):
        return True
    if _WIRE_SERIES_RE.search(upper):
        return True
    if ("FPC" in upper or "FFC" in upper) and (
        _PIN_COUNT_RE.search(upper) or "连接" in text or "排线" in text
    ):
        return True
    if ("TYPE-C" in upper or "TYPEC" in upper) and (
        _PIN_COUNT_RE.search(upper) or "母" in text or "公" in text or "座" in text
    ):
        return True
    if "USB" in upper and any(
        word in text for word in ("连接器", "母座", "公座", "母口", "公口", "插座")
    ):
        return True
    if "2.54" in text and _PIN_COUNT_RE.search(upper):
        return True
    if any(word in upper for word in ("RJ45", "RJ11", "HDMI", "SIM卡", "SD卡", "TF卡")):
        return True
    if any(word in text for word in ("DC座", "电源座", "耳机座", "3.5座")):
        return True
    return False


def connector_minor(*parts: str, gate: str | None = None) -> str:
    """从标签文字/型号判断连接器小类；判断不了返回空，不硬猜。

    只在出现连接器系列、针数或结构词时生效；``gate`` 用来指定判断上下文，
    默认使用全部文字。这样 AI 给的“母座/胶壳”可以补公母信息，但不会把
    “USB转串口芯片”误判成 USB 连接器。
    """
    text = " ".join(str(p).strip() for p in parts if str(p).strip())
    gate_text = gate if gate is not None else text
    if not text or not _connector_context(gate_text):
        return ""
    upper = text.upper()

    # 标签已经明确写出的结构。
    if "排母" in text:
        return "排母"
    if "排针" in text:
        return "排针"
    if "FPC" in upper or "FFC" in upper:
        if any(word in text for word in ("连接线", "排线", "软排线", "延长线")):
            return "FFC连接线(柔性扁平线缆)"
        return "FFC / FPC连接器"
    if "TYPE-C" in upper or "TYPEC" in upper:
        return "USB连接器"
    if "USB" in upper and any(
        word in text for word in ("连接器", "母座", "公座", "母口", "公口", "插座")
    ):
        return "USB连接器"
    if "RJ45" in upper or "RJ11" in upper:
        return "以太网连接器(RJ45 RJ11)"
    if "HDMI" in upper:
        return "HDMI连接器"
    if "SIM" in upper and ("卡" in text or "座" in text):
        return "SIM卡连接器"
    if ("SD" in upper or "TF" in upper or "MICROSD" in upper) and (
        "卡" in text or "座" in text
    ):
        return "SD卡 / 存储卡连接器"
    if "DC" in upper and any(word in text for word in ("电源座", "DC座", "电源接口")):
        return "DC电源连接器"
    if "耳机" in text or "3.5" in text:
        return "音频连接器(耳机)"
    if "牛角" in text or "IDC" in upper:
        return "IDC刺破式连接器(牛角 / 简牛)"
    if "胶壳端子" in text:
        return "胶壳端子"
    if "线对板" in text and "针座" in text:
        return "线对板针座"
    if "胶壳" in text:
        return "胶壳(线对板 / 线对线)"

    # 线对板/线对线系列：MX1.25、XH2.54、PH2.0、SH1.0…
    if _WIRE_SERIES_RE.search(upper):
        if "压接" in text or "冷压" in text:
            return "胶壳端子"
        if any(word in text for word in ("针座", "公座", "公头", "插针")):
            return "线对板针座"
        if any(word in text for word in ("母座", "母头", "胶壳")):
            return "胶壳(线对板 / 线对线)"
        if "端子" in text:
            pin = _PIN_COUNT_RE.search(upper)
            if pin and int(pin.group(1)) == 1:
                return "胶壳端子"
            return "胶壳(线对板 / 线对线)"
        return "连接器"

    # 2.54mm 排针/排母；SH2.54 这类标签按 2.54 间距处理。
    if "2.54" in text:
        if "母" in text or "座" in text:
            return "排母"
        if "公" in text or "针" in text:
            return "排针"
        return "连接器"

    # 只有泛称时保留原文，由 GENERIC_MAJORS 把大类归到连接器。
    return ""


def connector_leaf_supported(name: str, *parts: str) -> bool:
    """AI 给的具体连接器小类是否有标签文字依据；没有就退回「连接器」。"""
    text = " ".join(str(p).strip() for p in parts if str(p).strip())
    upper = text.upper()
    if name == "USB连接器":
        return any(word in upper for word in ("USB", "TYPE-C", "TYPEC"))
    if name in ("FFC / FPC连接器", "FFC连接线(柔性扁平线缆)"):
        return "FPC" in upper or "FFC" in upper
    if name in ("排针", "排母"):
        if name in text:
            return True
        if "2.54" not in text:
            return False
        return "母" in text if name == "排母" else ("公" in text or "针" in text)
    if name == "胶壳(线对板 / 线对线)":
        return bool(_WIRE_SERIES_RE.search(upper)) or any(
            word in text for word in ("胶壳", "线对板", "线对线", "母座", "母头")
        )
    if name == "胶壳端子":
        return bool(_WIRE_SERIES_RE.search(upper)) or any(
            word in text for word in ("压接", "冷压", "胶壳端子")
        )
    if name == "线对板针座":
        return bool(_WIRE_SERIES_RE.search(upper)) or any(
            word in text for word in ("针座", "公座", "公头", "线对板")
        )
    return True


def connector_part_name(raw: str, pn: str = "") -> str:
    """生成能区分连接器变体的料号/显示名；只替换纯针数或“系列+针数”的泛称。

    例：TypeC 16pin 公口立贴 -> TypeC 16Pin 公口 立贴
        超短typec母座 长度5.1mm 6Pin -> TypeC 6Pin 母口 超短 5.1mm
    """
    text = (raw or "").strip()
    existing = (pn or "").strip()
    if not text or not _connector_context(text):
        return existing
    generic = not existing or bool(
        re.fullmatch(r"\d+\s*(?:P(?:IN)?|针)", existing, re.IGNORECASE)
        or re.fullmatch(
            r"(?:TYPE-?C|USB|FPC|FFC|MX|XH|PH|SH|ZH|GH|HY|SM|JST)"
            r"[\s\-]*\d+(?:\.\d+)?(?:\s*(?:P(?:IN)?|针))?",
            existing,
            re.IGNORECASE,
        )
    )
    if not generic:
        return existing

    upper = text.upper()
    chunks: list[str] = []
    series = ""
    match = _WIRE_SERIES_RE.search(upper)
    if match:
        series = re.sub(r"\s+", "", match.group(0)).upper()
    elif "TYPE-C" in upper or "TYPEC" in upper:
        series = "TypeC"
    elif "USB" in upper:
        series = "USB"
    elif "FPC" in upper:
        series = "FPC"
    elif "FFC" in upper:
        series = "FFC"
    elif "SH2.54" in upper:
        series = "SH2.54"
    elif "2.54" in text:
        series = "2.54"
    if series:
        chunks.append(series)

    pin = _PIN_COUNT_RE.search(upper)
    if pin:
        chunks.append(f"{pin.group(1)}Pin")

    if any(word in text for word in ("公口", "公座", "公头")):
        chunks.append("公口")
    elif any(word in text for word in ("母口", "母座", "母头", "每口")):
        chunks.append("母口")

    for word in ("立贴", "卧贴", "直插", "插件", "贴片", "沉板"):
        if word in text:
            chunks.append(word)
            break

    special = "超短" if "超短" in text else ""
    length = re.search(r"(?:长度|长)\s*[:：]?\s*([\d.]+)\s*mm", text, re.IGNORECASE)
    if length is None:
        length = re.search(r"([\d.]+)\s*mm", text, re.IGNORECASE)
    if length:
        special = (special + f" {length.group(1)}mm").strip()
    if special:
        chunks.append(special)

    for word in ("胶壳端子", "胶壳", "压接端子", "排母", "排针", "针座", "线对板"):
        if word in text and word not in chunks:
            chunks.append(word)
            break

    return " ".join(chunks) or existing


# 旧名称 / 常见简称 -> 立创实际小类。
# 只写能确定归属的；分不清的（如“电解电容”“晶振”“继电器”“连接器”）
# 保留自定义，不硬猜。
ALIASES: dict[str, str] = {
    "MLCC": "贴片电容(MLCC)",
    "贴片电容": "贴片电容(MLCC)",
    "独石电容": "直插独石电容(MLCC)",
    "直插独石": "直插独石电容(MLCC)",
    "CBB": "聚丙烯膜电容(CBB)",
    "超级电容": "超级电容器",
    "电位器": "可调电阻 / 电位器",
    "可调电阻": "可调电阻 / 电位器",
    "直插可调电阻": "可调电阻 / 电位器",
    "电流采样电阻": "电流采样电阻 / 分流器",
    "分流器": "电流采样电阻 / 分流器",
    "铝壳电阻": "铝壳 / 瓷管电阻",
    "瓷管电阻": "铝壳 / 瓷管电阻",
    "色环电感": "色环 / 插件电感",
    "插件电感": "色环 / 插件电感",
    "直插电感": "色环 / 插件电感",
    "NTC": "NTC热敏电阻",
    "PTC": "PTC热敏电阻",
    "压敏电阻": "压敏电阻",
    "光敏电阻": "光敏电阻",
    "贴片电感": "贴片电感",
    "功率电感": "功率电感",
    "磁珠": "磁珠",
    "DCDC": "DC-DC电源芯片",
    "DC-DC": "DC-DC电源芯片",
    "LDO": "线性稳压器(LDO)",
    "MCU": "单片机(MCU / MPU / SOC)",
    "单片机": "单片机(MCU / MPU / SOC)",
    "DSP": "数字信号处理器(DSP / DSC)",
    "FPGA": "可编程逻辑器件(CPLD / FPGA)",
    "CPLD": "可编程逻辑器件(CPLD / FPGA)",
    "运放": "运算放大器",
    "比较器": "比较器",
    "触摸芯片": "触摸芯片",
    "USB转串口": "USB转换芯片",
    "转串口": "USB转换芯片",
    "CH340": "USB转换芯片",
    "接口芯片": "其他接口",
    "模块": "其他模块",
    "MOS": "场效应管(MOSFET)",
    "NMOS": "场效应管(MOSFET)",
    "PMOS": "场效应管(MOSFET)",
    "MOSFET": "场效应管(MOSFET)",
    "三极管": "三极管(BJT)",
    "BJT": "三极管(BJT)",
    "IGBT": "IGBT管 / 模块",
    "可控硅": "晶闸管(可控硅) / 模块",
    "晶闸管": "晶闸管(可控硅) / 模块",
    "二极管": "通用二极管",
    "肖特基二极管": "肖特基二极管",
    "快恢复二极管": "快恢复 / 高效率二极管",
    "稳压二极管": "稳压二极管",
    "TVS": "静电和浪涌保护(TVS / ESD)",
    "TVS管": "静电和浪涌保护(TVS / ESD)",
    "ESD": "静电和浪涌保护(TVS / ESD)",
    "整流桥": "整流桥",
    "LED": "发光二极管 / LED",
    "发光二极管": "发光二极管 / LED",
    "红外发射二极管": "红外发射管",
    "红外发射管": "红外发射管",
    "红外接收二极管": "光电二极管",
    "红外接收头": "红外遥控接收头(IRM)",
    "红外遥控接收头": "红外遥控接收头(IRM)",
    "光敏二极管": "光电二极管",
    "光电二极管": "光电二极管",
    "保险丝": "一次性保险丝",
    "自恢复保险丝": "自恢复保险丝",
    "按键": "按键开关",
    "麦克风": "咪头 / 麦克风",
    "咪头": "咪头 / 麦克风",
    "扬声器": "扬声器 / 喇叭",
    "喇叭": "扬声器 / 喇叭",
    "开发板": "开发板",
    "蜂鸣器": "蜂鸣器",
    "天线": "天线",
    "EEPROM": "EEPROM",
    "数字隔离器": "数字隔离器",
    "电压基准": "电压基准芯片",
    "电压基准芯片": "电压基准芯片",
    "其他": "其他",
}
_ALIAS_BY_NORM = {_norm(key): value for key, value in ALIASES.items()}

# 旧泛称能确定大类的，保留原名作为自定义小类，但归到正确大类；
# 不硬塞一个具体小类（例如“连接器”不猜成 USB 连接器）。
GENERIC_MAJORS: dict[str, str] = {
    "电阻": "电阻",
    "电容": "电容",
    "电感": "电感 / 线圈 / 变压器",
    "二极管": "二极管",
    "三极管": "三极管 / MOS管 / 晶体管",
    "连接器": "连接器",
    "接插件": "连接器",
    "母座": "连接器",
    "公座": "连接器",
    "插座": "连接器",
    "针座": "连接器",
    "母头": "连接器",
    "公头": "连接器",
    "母口": "连接器",
    "公口": "连接器",
    "压接端子": "连接器",
    "端子": "端子",
    "开关": "按键 / 开关",
    "按键": "按键 / 开关",
    "继电器": "继电器",
    "光耦": "光耦",
    "存储器": "存储器",
    "存储芯片": "存储器",
    "传感器": "传感器",
    "热敏电阻": "传感器",
    "晶振": "振荡器 / 谐振器",
    "滤波器": "磁珠 / 滤波器 / EMI优化",
    "变压器": "电感 / 线圈 / 变压器",
    "电解电容": "电容",
    "射频芯片": "射频芯片 / 天线",
    "显示模块": "显示屏",
    "ADC/DAC": "ADC / DAC / 数据转换",
    "模块": "功能模块",
    "接口芯片": "通信接口芯片",
    "其他": "其他",
}


def canonical_minor(name: str) -> str:
    """把旧名称/识别结果归到立创实际小类；认不出就保留原值，不硬猜。"""
    text = (name or "").strip()
    if not text:
        return ""
    if text in MINOR_TO_MAJOR:
        return text
    if text in ALIASES:
        return ALIASES[text]

    norm = _norm(text)
    if norm in _LEAF_BY_NORM:
        return _LEAF_BY_NORM[norm]
    if norm in _ALIAS_BY_NORM:
        return _ALIAS_BY_NORM[norm]

    # 型号（HT7533、W25Q64、TS3320A…）按公开系列的固定规则认，认不出就继续往下走。
    # 这里只认锚定前缀，不猜“看起来像什么”；中文名交给下面的关键词。
    model_minor = guess_minor(text)
    if model_minor:
        return model_minor

    connector = connector_minor(text)
    if connector:
        return connector

    upper = text.upper()

    # 下面是能从文字里明确判断的常见写法；通用的“电解电容/晶振/继电器/
    # 连接器/开关/光耦/存储器/传感器”等不在这里硬猜。
    if "可调电阻" in text or "电位器" in text:
        return "可调电阻 / 电位器"
    if "触摸" in text and ("芯片" in text or "IC" in upper):
        return "触摸芯片"
    if "自恢复" in text or "PPTC" in upper:
        return "自恢复保险丝"
    if "PTC" in upper and "保险" in text:
        return "自恢复保险丝"
    if "PTC" in upper:
        return "PTC热敏电阻"
    if "NTC" in upper:
        return "NTC热敏电阻"
    if "压敏" in text:
        return "压敏电阻"
    if "光敏" in text and "二极管" in text:
        return "光电二极管"
    if "光敏电阻" in text:
        return "光敏电阻"
    if "直插" in text and "独石" in text:
        return "直插独石电容(MLCC)"
    if "直插" in text and ("铝电解" in text or "电解电容" in text):
        return "直插铝电解电容"
    if "牛角" in text:
        return "牛角型电解电容"
    if "螺栓" in text:
        return "螺栓型铝电解电容"
    if "钽" in text:
        return "钽电容"
    if "安规" in text:
        return "安规电容"
    if "CBB" in upper or "聚丙烯" in text:
        return "聚丙烯膜电容(CBB)"
    if "薄膜" in text:
        return "薄膜电容"
    if "插件电容" in text or "直插瓷片" in text:
        return "直插瓷片电容"
    if "MLCC" in upper or "贴片电容" in text:
        return "贴片电容(MLCC)"
    if "电流采样" in text or "分流器" in text:
        return "电流采样电阻 / 分流器"
    if "排阻" in text:
        return "排阻"
    if "铝壳" in text or "瓷管" in text:
        return "铝壳 / 瓷管电阻"
    if "插件电阻" in text or "直插电阻" in text:
        return "插件电阻"
    if "色环" in text or "插件电感" in text or "直插电感" in text:
        return "色环 / 插件电感"
    if "功率电感" in text:
        return "功率电感"
    if "一体成型" in text:
        return "一体成型电感"
    if "磁珠" in text:
        return "磁珠"
    if "LDO" in upper or "线性稳压" in text:
        return "线性稳压器(LDO)"
    if "DCDC" in upper or "DC-DC" in upper or "降压" in text:
        return "DC-DC电源芯片"
    if "电压基准" in text or "基准源" in text:
        return "电压基准芯片"
    if "MCU" in upper or "单片机" in text:
        return "单片机(MCU / MPU / SOC)"
    if "FPGA" in upper or "CPLD" in upper:
        return "可编程逻辑器件(CPLD / FPGA)"
    if "DSP" in upper:
        return "数字信号处理器(DSP / DSC)"
    if "运放" in text or "运算放大" in text:
        return "运算放大器"
    if "比较器" in text:
        return "比较器"
    if "USB" in upper and "转" in text:
        return "USB转换芯片"
    if "TVS" in upper or "ESD" in upper:
        return "静电和浪涌保护(TVS / ESD)"
    if "肖特基" in text:
        return "肖特基二极管"
    if "快恢复" in text:
        return "快恢复 / 高效率二极管"
    if "稳压二极管" in text or "齐纳" in text:
        return "稳压二极管"
    if "整流桥" in text:
        return "整流桥"
    if "红外发射" in text:
        return "红外发射管"
    if "红外接收" in text:
        return "红外遥控接收头(IRM)" if "头" in text or "IRM" in upper else "光电二极管"
    if "LED" in upper or "发光" in text:
        return "发光二极管 / LED"
    if "三极管" in text or "BJT" in upper:
        return "三极管(BJT)"
    if "MOS" in upper:
        return "场效应管(MOSFET)"
    if "IGBT" in upper:
        return "IGBT管 / 模块"
    if "可控硅" in text or "晶闸管" in text or "TRIAC" in upper:
        return "晶闸管(可控硅) / 模块"
    if "按键" in text:
        return "按键开关"
    if "麦克风" in text or "咪头" in text:
        return "咪头 / 麦克风"
    if "扬声器" in text or "喇叭" in text:
        return "扬声器 / 喇叭"
    if "保险" in text:
        return "一次性保险丝"
    if "蜂鸣" in text:
        return "蜂鸣器"
    if "开发板" in text:
        return "开发板"
    if "天线" in text:
        return "天线"
    if "数字隔离" in text:
        return "数字隔离器"
    if "ADC" in upper and "DAC" not in upper:
        return "模数转换芯片ADC"
    if "DAC" in upper and "ADC" not in upper:
        return "数模转换芯片DAC"
    return text


def major_for(name: str) -> str:
    minor = canonical_minor(name)
    if minor in MINOR_TO_MAJOR:
        return MINOR_TO_MAJOR[minor]
    return GENERIC_MAJORS.get(minor, "其他")


def split_category(name: str) -> tuple[str, str]:
    """返回 (大类, 小类)。"""
    minor = canonical_minor(name)
    return (
        MINOR_TO_MAJOR.get(minor)
        or GENERIC_MAJORS.get(minor)
        or "其他"
    ), minor


def category_text(name: str) -> str:
    major, minor = split_category(name)
    if not minor or minor == major:
        return major
    return f"{major} › {minor}"
