/// 立创常见分类 → 标签右下角短角标。
///
/// 逐条照搬桌面端 `stockloc/ui/label.py` 的 `JLC_TAGS` / `CATEGORY_RULES` /
/// `jlc_category`，规则顺序不能改：先细分（肖特基、TVS…），再落到大类（二极管、电容…）。
library;

/// 分类名 → 角标短名。
const Map<String, String> jlcTags = {
  '电阻': '贴片电阻',
  '插件电阻': '电阻',
  '热敏电阻': 'NTC',
  'PTC热敏电阻': 'PTC',
  '光敏电阻': '光敏',
  '压敏电阻': 'MOV',
  '电位器': 'POT',
  '电容': 'MLCC',
  '铝电解电容': 'ECAP',
  '钽电容': 'TANT',
  '薄膜电容': 'FILM',
  '电感': 'IND',
  '磁珠': 'BEAD',
  '变压器': 'XFMR',
  '晶振': 'XTAL',
  '滤波器': 'FILTER',
  '二极管': 'DIO',
  '肖特基二极管': '肖特基',
  '快恢复二极管': 'FRD',
  '稳压二极管': 'ZENER',
  'TVS': 'TVS',
  '整流桥': 'BRIDGE',
  '红外二极管': '红外',
  '光电器件': 'LED',
  '三极管': 'BJT',
  'MOS': 'MOS',
  'IGBT': 'IGBT',
  '可控硅': 'SCR',
  '光耦': 'OPTO',
  '隔离器件': 'ISO',
  '单片机': 'MCU',
  '集成电路': 'IC',
  'DC-DC': 'DCDC',
  'LDO': 'LDO',
  '运放': 'OPAMP',
  '比较器': 'COMP',
  'ADC/DAC': 'ADC',
  '电压基准': 'VREF',
  '存储器': 'MEM',
  '逻辑芯片': 'LOGIC',
  '接口芯片': 'INTF',
  '驱动芯片': 'DRV',
  '射频芯片': 'RF',
  '触摸芯片': 'TOUCH',
  '连接器': 'CONN',
  '开关': 'SW',
  '继电器': 'RELAY',
  '保险丝': 'FUSE',
  '自恢复保险丝': 'PTC',
  '传感器': 'SENSOR',
  '电池': 'BAT',
  '蜂鸣器': 'BUZZER',
  '麦克风': 'MIC',
  '扬声器': 'SPK',
  '电机': 'MOTOR',
  '天线': 'ANT',
  '线材': 'CABLE',
  '结构件': 'MECH',
  '模块': 'MODULE',
};

/// 越靠前越具体；先匹配细分类型，再落到「二极管 / 电容 / 芯片」等大类。
const List<(String, List<String>)> categoryRules = [
  ('单片机', ['MCU', '单片机', 'STM32', 'ESP32', 'GD32', 'RP2040', 'ATMEGA', 'PIC16', 'PIC18']),
  ('LDO', ['LDO', '低压差', '线性稳压']),
  (
    'DC-DC',
    [
      'DCDC', 'DC-DC', 'DC/DC', 'BUCK', 'BOOST', '开关电源', '降压电源', '升压电源',
      '降压芯片', '升压芯片', '降压模块', '升压模块', '降压转换', '升压转换',
    ],
  ),
  ('运放', ['运放', '运算放大', 'OPAMP', 'OP-AMP', '电流检测放大', '仪表放大']),
  ('比较器', ['比较器', 'COMPARATOR']),
  ('ADC/DAC', ['ADC', 'DAC', '模数转换', '数模转换', '数据转换']),
  ('电压基准', ['电压基准', '基准电压', 'VREF']),
  ('存储器', ['存储器', '存储芯片', '存储', 'EEPROM', 'FLASH', 'SRAM', 'DRAM', 'NAND']),
  ('逻辑芯片', ['逻辑芯片', '逻辑电路', '逻辑', '门电路', '74HC', '74LS', '74AHC', 'CD40']),
  (
    '接口芯片',
    [
      '接口芯片', '转串口', '收发器', '电平转换', 'RS485', 'RS232', 'RS422',
      'CAN收发', 'CAN控制', 'USB转', 'I2C', 'SPI', 'UART',
    ],
  ),
  ('驱动芯片', ['驱动芯片', '驱动器', '栅极驱动', '电机驱动', 'LED驱动', 'MOS驱动']),
  (
    '射频芯片',
    ['射频', '无线', '蓝牙', 'WIFI', 'LORA', 'ZIGBEE', 'GPS', 'GNSS', '4G', '5G', 'NFC'],
  ),
  ('光耦', ['光耦', 'OPTOCOUPLER']),
  ('隔离器件', ['隔离器', '数字隔离', '隔离式']),
  ('自恢复保险丝', ['自恢复', 'PPTC']),
  ('PTC热敏电阻', ['PTC']),
  ('热敏电阻', ['热敏', 'NTC']),
  ('压敏电阻', ['压敏', 'MOV']),
  ('电位器', ['电位器', '可调电阻']),
  ('插件电阻', ['插件电阻', '直插电阻', '色环电阻']),
  ('光敏电阻', ['光敏电阻']),
  ('电阻', ['电阻', 'RESISTOR']),
  ('铝电解电容', ['铝电解', '电解电容', 'ECAP']),
  ('钽电容', ['钽电容', 'TANT']),
  ('薄膜电容', ['薄膜', 'FILM']),
  ('电容', ['MLCC', '陶瓷电容', '贴片电容', '电容', 'CAPACITOR']),
  ('磁珠', ['磁珠', 'FERRITE', 'BEAD']),
  ('电感', ['电感', '线圈']),
  ('变压器', ['变压器', 'TRANSFORMER', 'XFMR']),
  ('晶振', ['晶振', '晶体', 'XTAL', 'OSC']),
  ('滤波器', ['滤波器', 'FILTER']),
  ('保险丝', ['保险丝', 'FUSE']),
  ('肖特基二极管', ['肖特基', 'SCHOTTKY', 'SBD']),
  ('快恢复二极管', ['快恢复', 'FRD']),
  ('稳压二极管', ['稳压二极管', '齐纳', 'ZENER']),
  ('TVS', ['TVS', '瞬态抑制', 'ESD']),
  ('整流桥', ['整流桥', '桥堆', 'BRIDGE']),
  ('光电器件', ['LED', '发光', '光电器件']),
  ('二极管', ['二极管']),
  ('MOS', ['MOS', 'MOSFET', '场效应']),
  ('IGBT', ['IGBT']),
  ('可控硅', ['可控硅', 'TRIAC']),
  ('三极管', ['三极管', 'BJT']),
  ('触摸芯片', ['触摸芯片', '触摸IC', '触摸按键芯片']),
  ('集成电路', ['芯片', '集成电路']),
  (
    '连接器',
    [
      '连接器', '排针', '排母', '母座', '插座', '端子', 'USB', 'TYPE-C',
      'CONNECTOR', 'CONN', 'HEADER', 'SOCKET', 'FPC', 'HDMI',
    ],
  ),
  ('开关', ['开关', 'SWITCH', '按钮', '按键']),
  ('继电器', ['继电器', 'RELAY']),
  (
    '传感器',
    [
      '传感器', '温度', '湿度', '压力', '霍尔', '电流传感', '电压传感', '加速度',
      '陀螺仪', '光敏', '触摸', '气体',
    ],
  ),
  ('蜂鸣器', ['蜂鸣器', 'BUZZER']),
  ('麦克风', ['麦克风', '咪头']),
  ('扬声器', ['扬声器', '喇叭', 'SPEAKER']),
  ('电机', ['电机', '马达', '风扇', 'MOTOR']),
  ('天线', ['天线', 'ANTENNA']),
  ('电池', ['电池', 'BATTERY', 'BAT']),
  ('模块', ['模块', 'MODULE', '开发板']),
  ('线材', ['数据线', '导线', '线材', 'CABLE']),
  (
    '结构件',
    [
      '结构件', '螺丝', '螺母', '铜柱', '平垫', '外壳', '散热', '导热', '双面胶',
      '扎带', '热缩', '标签纸', '泡棉', '磁铁', 'MECH',
    ],
  ),
];

final RegExp _irToken = RegExp(r'(?<![A-Z])IR(?:LED|D)?(?![A-Z])', caseSensitive: false);

/// 按立创常见分类给元件归类，返回中文分类名；先细分再落到大类。
String jlcCategory(String name, [String pn = '']) {
  // 桌面端先把料号整体转大写再拼进文本，这里保持一致。
  final text = '$name ${pn.toUpperCase()}';
  final upper = text.toUpperCase();

  // 红外传感器优先归传感器，避免被 IR 料号抢走。
  if (text.contains('传感器')) return '传感器';
  if (_irToken.hasMatch(text)) return '红外二极管';
  if (text.contains('红外') &&
      const ['二极管', '发射', '接收', 'LED', 'IRED', 'IRLED']
          .any(text.contains)) {
    return '红外二极管';
  }

  for (final (category, keywords) in categoryRules) {
    if (keywords.any((keyword) => upper.contains(keyword.toUpperCase()))) {
      return category;
    }
  }

  final upperPn = pn.toUpperCase();
  if (upperPn.startsWith('IC-') || upperPn.startsWith('MCU-')) return '集成电路';
  return '';
}

/// 右下角的短类型角标：MCU / MLCC / 贴片电阻 …；认不出就空着。
String labelTag(String name, String pn) => jlcTags[jlcCategory(name, pn)] ?? '';
