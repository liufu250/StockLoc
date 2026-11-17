"""型号 → 立创小类（纯逻辑，不依赖 Qt / 网络）。

BOM 里的芯片往往只写型号（HT7533-3V、W25Q64JVSSIQ），光看名字猜不出来。
这里用「确定的型号系列」做识别：每个规则都锚定在字符串开头，只认公开资料里
明确的系列，认不出就返回空串，交给调用方保留原值或让人工改。

规则顺序 = 优先级：
1. 型号规则（同一个前缀可能既是运放又是开关，先写更具体的）；
2. LCSC 返回的英文类目（`minor_from_category`），用于联网补全时更权威的来源。

维护提示：新增规则前先确认小类名在 `stockloc.categories.MINOR_TO_MAJOR` 里
存在，并且你的判断有依据（立创类目 / 数据手册），不要把「型号像什么」当成
「型号是什么」。
"""

from __future__ import annotations

import re

# 型号末尾的立创编号：HT7533-3V_C5296738 → HT7533-3V
_LCSC_SUFFIX = re.compile(r"[-_ ]?C\d{4,}$", re.IGNORECASE)
_CJK = re.compile(r"[\u4e00-\u9fff]")

# (正则, 小类)。全部 uppercase 后匹配，因此正则里不用写 (?i)。
_MODEL_RULES: tuple[tuple[str, str], ...] = (
    # ---------------- 电源管理 ----------------
    (
        r"^(?:HT7[135]\d{2}|AMS1117|LM1117|LM317|LM337|MIC29\d{2}|MIC5\d{2}\d{2}|"
        r"XC62\d{2}|TLV7\d{3}|SPX\d{4}|ME62\d{2}|RT9013|RT9080|SGM20\d{2}|"
        r"AP2112|AP2127|LP2985|LP5907|TPS7\d{3}|TPS7A\d{2,4})",
        "线性稳压器(LDO)",
    ),
    (
        r"^(?:LM2596|LM2576|LM2577|LM2585|MC34063|MC33063|MP15\d{2}|MP23\d{2}|"
        r"MP24\d{2}|MP28\d{2}|TPS5\d{3}|TPS6\d{3}|XL60\d{2}|XL15\d{2}|SY8\d{3}|"
        r"MT36\d{2}|FP6291|FP6298|SX1308)",
        "DC-DC电源芯片",
    ),
    (
        r"^(?:TP4056|TP4054|TP4057|TP5100|TP5103|IP5306|IP5305|IP2312|"
        r"BQ2\d{4}|BQ24\d{3}|MCP7383\d|CN3\d{3}|LTC4054|CS8501)",
        "电池管理",
    ),
    (
        r"^(?:TL431|TL432|LM4040|LM336|LM385|REF3\d{3}|AZ431|MAX60\d{3})",
        "电压基准芯片",
    ),
    (
        r"^(?:ULN2003|ULN2803|L298N|L293D|DRV88\d{2}|DRV8\d{3}|TB6612|A4988|"
        r"TMC22\d{2}|L9110|AT8236|RZ7889)",
        "电机驱动芯片",
    ),
    (r"^(?:CH224|CH221|IP2721|IP2726|FUSB302|HUSB238|CH233)", "快充协议芯片"),
    (
        r"^(?:SY6280|SY6288|TPS2553|TPS229\d{2}|AP2265\d|MT9700|RT9742)",
        "功率电子开关",
    ),
    # ---------------- 通信 / 接口 ----------------
    (r"^(?:CH334|CH335|CH397|GL850|GL852)", "USB集线器"),
    (
        r"^(?:CH340|CH341|CH343|CH9102|CH9101|CP2102|CP2104|CP2101|FT232|"
        r"FT231|FT2232|PL2303|CH217)",
        "USB转换芯片",
    ),
    (r"^(?:MAX232|MAX3232|MAX3243|SP232|SP3232|ST232|HIN232)", "RS232芯片"),
    (
        r"^(?:MAX48\d|MAX13487|MAX13085|SP3485|SP485|SP3072|TD[35]01|ADM2483|"
        r"SN65HVD[34]8)",
        "RS-485 / RS-422芯片",
    ),
    (r"^(?:ISO1050|CA-IS3050|ADM3053)", "隔离式CAN收发器"),
    (
        r"^(?:TJA10\d{2}|TJA11\d{2}|MCP25[0-9]{2}|SN65HVD2\d{2}|SIT10\d{2}|"
        r"ATA65\d{3})",
        "CAN收发器",
    ),
    (r"^(?:W5500|W5100|W5200|W5300|CH395|CH392|ENC28J60)", "以太网控制器"),
    (
        r"^(?:LAN8720|LAN8710|DP83848|RTL8201|KSZ8081|KSZ8041|YT8512|IP101)",
        "以太网收发器",
    ),
    (r"^(?:ISO77\d{2}|ISO73\d{2}|ADuM\d{4}|CA-IS3\d{3})", "数字隔离器"),
    # ---------------- 数据转换 ----------------
    (
        r"^(?:MCP4725|MCP4728|MCP47\d{2}|MCP48\d{2}|DAC8\d{3}|AD56\d{2}|"
        r"TLC56\d{2}|GP8\d{3})",
        "数模转换芯片DAC",
    ),
    (
        r"^(?:ADS1\d{3}|ADS8\d{3}|MCP3[0-9]{3}|HX711|CS1237|CS1238|AD7\d{3}|"
        r"AD1\d{3})",
        "模数转换芯片ADC",
    ),
    # ---------------- 处理器 / 存储 ----------------
    (
        r"^(?:STM32|STM8|GD32|AT32|APM32|MM32|CH32|HC32|N32|PY32|ESP32|"
        r"ESP8266|ATMEGA|ATTINY|AT89|PIC1\d|PIC3\d|NRF5\d|N76E|STC8|STC12|"
        r"STC15|STC32|MSP430|RP2040|LPC1\d|LPC2\d|LPC4\d|R7FA|HC89|AC69|"
        r"SN32F)",
        "单片机(MCU / MPU / SOC)",
    ),
    (
        r"^(?:EP4CE|EP3C|EP2C|XC7A|XC6SLX|XC3S|GW1N|GW2A|AG1280|LCMXO)",
        "可编程逻辑器件(CPLD / FPGA)",
    ),
    (
        r"^(?:W25Q|W25X|W25R|GD25|MX25|SST25|EN25|BY25|ZB25|IS25|XM25|P25Q)",
        "NOR FLASH",
    ),
    (r"^(?:K9[FG]|MT29|W29N|GD5F|MX35|S34ML|TC58)", "NAND FLASH"),
    (
        r"^(?:AT24C|24[CK]\d|CAT24|FM24|BL24C|M24C|GT24C|P24C)",
        "EEPROM",
    ),
    (
        r"^(?:W9825|W9864|IS4[25]|MT48|HY57|EM63|NT5)",
        "同步动态随机存取内存(SDRAM)",
    ),
    (r"^(?:IS6[12]|LY62|AS6C|CY62|R1LV)", "静态随机存取存储器(SRAM)"),
    (r"^(?:LY68|IPS64|ESP-PSRAM)", "PSRAM(伪静态)"),
    # ---------------- 模拟 ----------------
    (
        r"^(?:LM358|LM324|LM2904|LM2902|LM321|LMV321|LMV358|TL07[124]|TL08[124]|"
        r"TL06[124]|NE5532|NE5534|OPA\d{3,4}|OP07|AD8\d{3}|MCP60\d{2}|"
        r"MCP64\d{2}|SGM8\d{3}|COS\d{3})",
        "运算放大器",
    ),
    (
        r"^(?:LM393|LM339|LM311|LM2903|LM2901|LMV331|LMV393|TLV3201|TLV3501|"
        r"TL331|MAX9\d{3})",
        "比较器",
    ),
    (
        r"^(?:PAM8\d{3}|LM386|TDA2\d{3}|TDA7\d{3}|TDA8\d{3}|MAX98\d{2}|"
        r"TPA\d{3,4}|NS4\d{3}|AW8\d{3}|HT82\d{3}|FM8\d{3})",
        "音频功率放大器",
    ),
    (r"^(?:INA1\d{3}|INA2\d{2}|ACS7\d{2})", "电流感应放大器"),
    (r"^(?:NE555|SE555|LM555|NA555|TLC555|ICM7555)", "555定时器 / 计时器"),
    (r"^(?:SDNT\d|NTCG\d|MF52|MF58|CMFB\d)", "NTC热敏电阻"),
    # ---------------- 分立器件 ----------------
    (r"^(?:ASDM\d|AON\d{4}|AOD\d{4}|AOS\d{4}|AO\d{4}|IRF\d{4}|IRL\d{4}|"
     r"IRFP\d{3}|IRLZ\d{3}|FQP\d|FQN\d|NCE\d{2}|CJ23\d{2}|CJ34\d{2}|"
     r"DMG\d{4}|DMP\d{4}|DMN\d{4}|SI23\d{2}|SI44\d{2}|SI48\d{2}|BSS\d{3}|"
     r"BSP\d{3}|PMV\d{3}|TPC\d{4}|2N70\d{2}|2N60\d{2})",
     "场效应管(MOSFET)"),
    (
        r"^(?:MMBT\d{3}|S8050|S8550|S901[2-8]|SS8050|SS8550|C1815|A1015|"
        r"BC54\d|BC55\d|BC33\d|BC32\d|2SC\d{4}|2SA\d{4}|TIP\d{3}|D882|"
        r"B772|C945|A733|2N39\d{2}|2N55\d{2})",
        "三极管(BJT)",
    ),
    (r"^(?:IKW\d|IKP\d|FGA\d|FGL\d|FGH\d|IRG4|IRG7|GT\d{2}N\d)", "IGBT管 / 模块"),
    (
        r"^(?:SRV05|SRV\d{2}|PESD|ESD\d|SM712|RCLAMP|TPD\d|SP05\d|USBLC6|"
        r"NUP\d|SMF\d|SMAJ|SMBJ|SMCJ|P6KE|PRTR5V)",
        "静电和浪涌保护(TVS / ESD)",
    ),
    (
        r"^(?:BZT52|MMSZ|1N47\d{2}|1N52\d{2}|SML47\d{2}|ZMM\d|LMSZ|AZ23)",
        "稳压二极管",
    ),
    (
        r"^(?:SS\d{2,3}|1N58\d{2}|BAT\d{2,3}|MBR\d{3}|RB\d{3}|PMEG|SL\d{2})",
        "肖特基二极管",
    ),
    (
        r"^(?:1N4148|1N400[1-7]|1N540[1-8]|LL4148|BAV\d{2}|DAN\d|MMBD)",
        "通用二极管",
    ),
    # ---------------- 光电器件 ----------------
    (r"^(?:WS28\d{2}|SK68\d{2}|APA10\d|XL-2020RGB|XL-5050RGB)", "RGB LED(内置IC)"),
    (r"^(?:XL-\d{4}|LTST|KT-|HL-\d)", "发光二极管 / LED"),
    # ---------------- 无源器件 ----------------
    # 频率值（24MHz、32.768KHZ）是无源晶振的常见写法；必须带 HZ 才算，
    # 否则 16M 会和 16MΩ 电阻混淆。GHz 多半是天线/射频，不在这里认。
    (r"^\d+(?:\.\d+)?\s*[KM]?HZ$", "无源晶振"),
    (r"^(?:\d+(?:\.\d+)?)\s*[PNUMµ]?H$", "贴片电感"),
    (r"^(?:LQH|CDRH|SWPA|SRN|CYA|MWSA)\d", "功率电感"),
    (r"^(?:BLM\d|GZ\d|MMZ\d|PB\d|MPZ\d|HCB\d)", "磁珠"),
    # ---------------- 连接器 / 开关 ----------------
    (r"^(?:TYPE-?C|TYPEC)", "USB连接器"),
    (r"^(?:DC-?\d{3}|DC005|DC002)", "DC电源连接器"),
    (r"^(?:RJ45|RJ11|HR911105)", "以太网连接器(RJ45 RJ11)"),
    (r"^(?:TF-?\d|MICRO ?SD|SD-?\d)", "SD卡 / 存储卡连接器"),
    (r"^\d+(?:\.\d+)?T-\d+P", "胶壳(线对板 / 线对线)"),
    # SHOU HAN 3×3×2 轻触开关的型号（立创实测：TS3320A = Tactile Switches）
    (r"^TS3320A", "轻触开关"),
)


def normalize_model(model: str) -> str:
    """型号归一化：去掉立创编号、首尾符号、转大写。"""
    text = (model or "").strip()
    text = _LCSC_SUFFIX.sub("", text)
    return text.strip(" -_").upper()


def guess_minor(model: str) -> str:
    """按型号规则猜小类；没有把握（含中文名、无匹配）返回空串。"""
    text = normalize_model(model)
    if not text or _CJK.search(text):
        return ""
    for pattern, minor in _MODEL_RULES:
        if re.match(pattern, text):
            return minor
    return ""


def same_model(left: str, right: str) -> bool:
    """判断两个型号是不是同一颗料（允许一方是另一方的完整前缀）。"""
    a, b = normalize_model(left), normalize_model(right)
    if not a or not b:
        return False
    return a == b or a.startswith(b) or b.startswith(a)


# ---------------- 立创英文类目 → 小类 ----------------
# 关键词按顺序匹配，先写更具体的（"crystal oscillator" 要在 "crystal" 前面）。
_CATEGORY_RULES: tuple[tuple[tuple[str, ...], str], ...] = (
    (("led driver", "led drivers"), "LED驱动"),
    (("crystal oscillator", "crystal oscillators", "oscillators"), "有源晶振"),
    (("crystal", "crystals", "resonators"), "无源晶振"),
    (("resettable fuse", "pptc"), "自恢复保险丝"),
    (("fuse", "fuses"), "一次性保险丝"),
    (("varistor", "mov"), "压敏电阻"),
    (("power inductor", "power inductors"), "功率电感"),
    (("ferrite bead", "beads"), "磁珠"),
    (("common mode", "emi filter", "emc filter"), "共模滤波器"),
    (("chip inductor", "inductor", "inductors"), "贴片电感"),
    (("rgb led", "rgb leds"), "RGB LED(内置IC)"),
    (("light emitting", "led", "leds"), "发光二极管 / LED"),
    (("schottky",), "肖特基二极管"),
    (("zener",), "稳压二极管"),
    (("bridge rectifier", "bridge rectifiers"), "整流桥"),
    (("rectifier", "rectifiers", "diodes - general", "small signal diode"),
     "通用二极管"),
    (("tvs", "esd", "transient voltage", "surge protection"),
     "静电和浪涌保护(TVS / ESD)"),
    (("mosfet", "mosfets", "field effect"), "场效应管(MOSFET)"),
    (("igbt",), "IGBT管 / 模块"),
    (("bipolar", "bjt", "transistors"), "三极管(BJT)"),
    (("audio amplifier", "audio power amplifier", "audio amplifiers"),
     "音频功率放大器"),
    (("current sense", "current shunt"), "电流感应放大器"),
    (("operational amplifier", "op amp", "op-amp", "amplifiers - instrumentation"),
     "运算放大器"),
    (("comparator", "comparators"), "比较器"),
    (("linear low drop", "ldo regulator", "ldo regulators",
      "voltage regulators - linear"), "线性稳压器(LDO)"),
    (("dc-dc", "dc to dc", "switching regulator", "boost converter",
      "buck converter"), "DC-DC电源芯片"),
    (("battery management", "battery charger", "battery protection"),
     "电池管理"),
    (("voltage reference",), "电压基准芯片"),
    (("motor driver", "motor drivers"), "电机驱动芯片"),
    (("usb hub", "usb hubs"), "USB集线器"),
    (("usb convert", "usb interface", "usb to uart", "usb transceiver"),
     "USB转换芯片"),
    (("rs-232", "rs232"), "RS232芯片"),
    (("rs-485", "rs-422", "rs485", "rs422"), "RS-485 / RS-422芯片"),
    (("isolated can",), "隔离式CAN收发器"),
    (("can transceiver", "can interface", "can controller"), "CAN收发器"),
    (("ethernet transceiver", "ethernet phy"), "以太网收发器"),
    (("ethernet controller", "ethernet ics"), "以太网控制器"),
    (("digital isolator", "digital isolators"), "数字隔离器"),
    (("analog to digital", "a/d converter", "adcs"), "模数转换芯片ADC"),
    (("digital to analog", "d/a converter", "dacs"), "数模转换芯片DAC"),
    (("microcontroller", "microcontrollers", "mcu", "mpu"),
     "单片机(MCU / MPU / SOC)"),
    (("fpga", "cpld"), "可编程逻辑器件(CPLD / FPGA)"),
    (("nor flash",), "NOR FLASH"),
    (("nand flash",), "NAND FLASH"),
    (("eeprom",), "EEPROM"),
    (("psram",), "PSRAM(伪静态)"),
    (("sdram", "ddr"), "同步动态随机存取内存(SDRAM)"),
    (("sram",), "静态随机存取存储器(SRAM)"),
    (("ntc",), "NTC热敏电阻"),
    (("ptc thermistor",), "PTC热敏电阻"),
    (("photoresistor", "ldr"), "光敏电阻"),
    (("temperature sensor", "temperature sensors"), "温度传感器"),
    (("tactile", "tactile switch", "tactile switches"), "轻触开关"),
    (("dip switch", "dip switches"), "拨码开关"),
    (("slide switch", "slide switches"), "滑动开关"),
    (("push button", "pushbutton", "push buttons"), "按键开关"),
    (("antenna", "antennas"), "天线"),
    (("wifi module", "wi-fi module"), "WiFi模块"),
    (("bluetooth module",), "蓝牙模块"),
    (("lora",), "LoRa模块"),
    (("zigbee",), "ZigBee模块"),
    (("gsm", "4g", "5g module", "nb-iot"), "2G / 3G / 4G / 5G模块"),
    (("optocoupler", "photocoupler", "optocouplers"), "晶体管输出光耦"),
    (("oled",), "OLED显示屏"),
    (("lcd display", "lcd module", "lcd displays"), "LCD显示屏"),
    (("buzzer", "buzzers"), "蜂鸣器"),
    (("microphone", "microphones"), "咪头 / 麦克风"),
    (("speaker", "speakers"), "扬声器 / 喇叭"),
    (("usb connector", "usb connectors"), "USB连接器"),
    (("female header",), "排母"),
    (("pin header", "headers", "male header"), "排针"),
    (("wire to board", "housing"), "胶壳(线对板 / 线对线)"),
    (("rj45", "rj11"), "以太网连接器(RJ45 RJ11)"),
    (("dc power connector", "dc jack"), "DC电源连接器"),
    (("ffc", "fpc"), "FFC / FPC连接器"),
    (("terminal block", "screw terminal"), "螺钉式接线端子"),
    (("sd card", "micro sd", "memory card"), "SD卡 / 存储卡连接器"),
    (("trimmer", "potentiometer"), "可调电阻 / 电位器"),
    (("mlcc", "ceramic capacitor", "ceramic capacitors"), "贴片电容(MLCC)"),
    (("chip resistor - surface mount", "surface mount resistor"), "贴片电阻"),
    (("touch chip", "touch controller"), "触摸芯片"),
)


def minor_from_category(*texts: str) -> str:
    """把立创的英文类目（componentTypeEn / firstSortName / describe）归到小类。

    认不出返回空串；调用方不要拿它去覆盖用户已经填好的名称。
    """
    text = " ".join(t for t in texts if t).lower()
    if not text:
        return ""
    for words, minor in _CATEGORY_RULES:
        for word in words:
            if word in text:
                return minor
    return ""
