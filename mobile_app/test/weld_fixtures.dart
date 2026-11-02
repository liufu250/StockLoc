import 'dart:convert';

/// 造一份最小的立创导出 HTML：结构和真文件一样是
/// `window.files = {"bom_merge": "<json 字符串>"}`，里面再套一层 data。
String jlcHtml({
  String title = 'PCB-T',
  required List<Map<String, Object?>> designators,
  Map<String, Map<String, Object?>> comps = const {},
  bool withFiles = true,
}) {
  final inner = {
    'file_info': {'pcb_name': title, 'board': 'Board1'},
    'comp_info': comps,
    'designator_info': [
      {'name': 'default', 'top': designators, 'bottom': <Object?>[]},
    ],
  };
  final merge = {'sum': 1, 'data': jsonEncode(inner)};
  if (!withFiles) return '<html><body>no bom</body></html>';
  final files = {'bom_merge': jsonEncode(merge), 'language': 'zh-hans'};
  return '<html><head><script>window.files = '
      '${jsonEncode(files)}; window.__ENGING__ = {};</script></head><body></body></html>';
}

/// 造一份 KiCad InteractiveHtmlBom 的 pcbdata（旧格式退路）。
String kicadHtml({bool twoLayers = false}) {
  final data = {
    'bom': twoLayers
        ? {
            'F': [
              {
                'value': '100nF',
                'footprint': 'C0603',
                'refs': ['C1', 'C2'],
                'extra': ['CL10B104'],
              },
            ],
            'B': [
              {
                'value': '10K',
                'footprint': 'R0603',
                'refs': ['R1'],
                'extra': <String>[],
              },
            ],
          }
        : {
            'both': [
              {
                'value': '100nF',
                'footprint': 'C0603',
                'refs': [
                  ['C1', 0],
                  ['C2', 1],
                ],
                'extra': ['CL10B104'],
              },
            ],
          },
    'footprints': [
      {'layer': 'F'},
      {'layer': twoLayers ? 'B' : 'F'},
    ],
  };
  return '<html><head><script>var pcbdata = ${jsonEncode(data)};</script>'
      '</head><body></body></html>';
}
