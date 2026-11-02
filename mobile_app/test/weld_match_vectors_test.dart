import 'dart:convert';
import 'dart:io';

import 'package:flutter_test/flutter_test.dart';
import 'package:stockloc_mobile/weld/weld_bom.dart';
import 'package:stockloc_mobile/weld/weld_match.dart';

/// Python `stockloc/weld.py` ↔ Dart 移植的对拍。
///
/// 向量由 `tests/vectors/build_weld_vectors.py` 生成：真实库存库 +
/// 真实立创 HTML 的 82 行 + 若干构造用例。
File _vectorsFile() {
  for (final path in const [
    '../tests/vectors/weld_match_vectors.json',
    'tests/vectors/weld_match_vectors.json',
  ]) {
    final file = File(path);
    if (file.existsSync()) return file;
  }
  fail(
    '找不到 tests/vectors/weld_match_vectors.json；先跑 py tests/vectors/build_weld_vectors.py',
  );
}

Map<String, dynamic> _json(Object? value) =>
    value is Map ? Map<String, dynamic>.from(value) : <String, dynamic>{};

List<dynamic> _list(Object? value) => value is List ? value : const [];

WeldSlot _slot(Map<String, dynamic> json) => WeldSlot(
  boxUid: '${json['box']}',
  boxName: '${json['box_name'] ?? ''}',
  row: json['row'] is num ? (json['row'] as num).toInt() : 0,
  col: json['col'] is num ? (json['col'] as num).toInt() : 0,
  label: '${json['label'] ?? ''}',
  pn: '${json['pn'] ?? ''}',
  qty: json['qty'] is num ? (json['qty'] as num).toDouble() : null,
  spec: '${json['spec'] ?? ''}',
  name: '${json['name'] ?? ''}',
  unit: '${json['unit'] ?? ''}',
  note: '${json['note'] ?? ''}',
  voltage: '${json['voltage'] ?? ''}',
);

String _place(WeldSlot slot) =>
    '${slot.boxUid}:${slot.row},${slot.col} ${slot.pn} @${slot.label}';

WeldBomRow _row(Map<String, dynamic> json) => WeldBomRow(
  topRefs: [for (final ref in _list(json['refs'])) '$ref'],
  value: '${json['value'] ?? ''}',
  model: '${json['model'] ?? ''}',
  footprint: '${json['footprint'] ?? ''}',
);

/// `型号相近 A/B` 里 A、B 的顺序在 Python 端取决于 set 迭代顺序，Dart 端定死了字典序。
/// 只把这一种说明按「排序后的两个名字」比较，其余文字必须一字不差。
String _normalizeNote(String note) =>
    note.replaceAllMapped(RegExp(r'型号相近 (\S+)/(\S+)'), (match) {
      final pair = [match.group(1)!, match.group(2)!]..sort();
      return '型号相近 ${pair[0]}/${pair[1]}';
    });

void main() {
  final data = _json(jsonDecode(_vectorsFile().readAsStringSync()));
  final slots = [for (final item in _list(data['slots'])) _slot(_json(item))];
  final index = WeldInventoryIndex(slots);

  final cases = <({String name, Map<String, dynamic> row})>[
    for (final item in _list(
      data['board'] is Map ? _json(data['board'])['rows'] : null,
    ))
      (
        name: '真实 BOM ${_json(item)['row']?['refs'] ?? ''}',
        row: _json(_json(item)['row']),
      ),
    for (final item in _list(data['cases']))
      (name: '${_json(item)['name']}', row: _json(_json(item)['row'])),
  ];
  final expected = <Map<String, dynamic>>[
    for (final item in _list(
      data['board'] is Map ? _json(data['board'])['rows'] : null,
    ))
      _json(item),
    for (final item in _list(data['cases'])) _json(item),
  ];

  test('对拍：真实库 + 构造用例，逐条比对匹配库位 / 候选 / 说明', () {
    final failures = <String>[];
    for (var i = 0; i < cases.length; i++) {
      final name = cases[i].name;
      final row = _row(cases[i].row);
      final result = index.match(row);
      final want = expected[i];

      final gotSlots = result.slots.map(_place).toList();
      final wantSlots = [
        for (final item in _list(want['matched'])) _place(_slot(_json(item))),
      ];
      if (gotSlots.join('|') != wantSlots.join('|')) {
        failures.add('$name\n  匹配库位不同\n  Dart: $gotSlots\n  Py  : $wantSlots');
        continue;
      }
      if (_normalizeNote(result.note) !=
          _normalizeNote('${want['note'] ?? ''}')) {
        failures.add(
          '$name\n  说明不同\n  Dart: ${result.note}\n  Py  : ${want['note']}',
        );
        continue;
      }

      final gotSuggestions = index.suggest(row);
      final wantSuggestions = _list(want['suggestions']).map(_json).toList();
      if (gotSuggestions.length != wantSuggestions.length) {
        failures.add(
          '$name\n  候选数量不同 Dart ${gotSuggestions.length} / Py ${wantSuggestions.length}',
        );
        continue;
      }
      for (var j = 0; j < gotSuggestions.length; j++) {
        final got = gotSuggestions[j];
        final wantSlot = _slot(_json(wantSuggestions[j]['slot']));
        if (_place(got.slot) != _place(wantSlot)) {
          failures.add(
            '$name 候选 ${j + 1}\n  库位不同\n  Dart: ${_place(got.slot)}\n  Py  : ${_place(wantSlot)}',
          );
        }
        final wantScore = (wantSuggestions[j]['score'] as num).toDouble();
        if ((got.score - wantScore).abs() > 1e-9) {
          failures.add(
            '$name 候选 ${j + 1}\n  分数不同 Dart ${got.score} / Py $wantScore',
          );
        }
        final wantWhy = _normalizeNote('${wantSuggestions[j]['why'] ?? ''}');
        if (_normalizeNote(got.why) != wantWhy) {
          failures.add(
            '$name 候选 ${j + 1}\n  理由不同\n  Dart: ${got.why}\n  Py  : $wantWhy',
          );
        }
      }
    }

    // ignore: avoid_print
    print('焊接匹配对拍：总 ${cases.length} 条，不一致 ${failures.length} 条');
    if (failures.isNotEmpty) {
      // ignore: avoid_print
      print(failures.take(12).join('\n\n'));
    }
    expect(failures, isEmpty, reason: failures.take(5).join('\n'));
  });

  test('向量自检：82 行真实 BOM，且构造用例覆盖阻容/型号/候选', () {
    final board = _json(data['board']);
    expect(board['row_count'], 82);
    expect(_list(board['rows']), hasLength(82));
    expect((board['matched_rows'] as num).toInt(), greaterThan(0));
    expect(_list(data['cases']).length, greaterThanOrEqualTo(20));
  });
}
