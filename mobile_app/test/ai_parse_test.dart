import 'package:flutter_test/flutter_test.dart';
import 'package:stockloc_mobile/ai/errors.dart';
import 'package:stockloc_mobile/ai/parse.dart';

Matcher throwsAi(AiErrorKind kind) => throwsA(
      isA<AiException>().having((e) => e.kind, 'kind', kind),
    );

void main() {
  group('extractJson', () {
    test('代码块里的 JSON', () {
      final data = extractJson('结果如下：\n```json\n{"a":1}\n```\n完毕');
      expect(data, {'a': 1});
    });

    test('前后有说明、对象外面还有文字', () {
      final data = extractJson('我先解释一下。{"a":2,"b":[1,2]} 以上。');
      expect(data, {'a': 2, 'b': [1, 2]});
    });

    test('字符串里的括号不影响配对', () {
      final data = extractJson('{"raw":"10K } 0805","pn":"10K"}');
      expect((data as Map)['raw'], '10K } 0805');
    });

    test('尾逗号可以容忍', () {
      final data = extractJson('{"cells":[[0,0,"1K","1K",""]],}');
      expect(data, isA<Map>());
    });

    test('顶层数组也能取出来', () {
      final data = extractJson('[[0,0,"10K","10K",""]]');
      expect(data, isA<List>());
    });

    test('半截 JSON 抛 parse，并保留原文', () {
      expect(
        () => extractJson('{"cells":[[0,0,"10K"'),
        throwsAi(AiErrorKind.parse),
      );
      try {
        extractJson('{"cells":[[0,0,"10K"');
      } on AiException catch (error) {
        expect(error.raw, '{"cells":[[0,0,"10K"');
        expect(error.message, contains('不是有效 JSON'));
      }
    });
  });

  group('parseAnalysis', () {
    test('照搬的 5 值数组形状', () {
      final analysis = parseAnalysis(
        '{"confidence":0.9,"cells":[[0,0,"10K 0805","10K","贴片电阻"]]}',
        rows: 2,
        cols: 3,
      );
      expect(analysis.count, 1);
      expect(analysis.confidence, 0.9);
      final cell = analysis.cellAt(0, 0)!;
      expect(cell.raw, '10K 0805');
      expect(cell.pn, '10K');
      expect(cell.name, '贴片电阻');
      expect(cell.confidence, 0.8);
    });

    test('对象数组 + 多余字段被忽略', () {
      final analysis = parseAnalysis(
        '{"cells":[{"row":1,"col":2,"raw":"100nF 0805","pn":"100nF",'
        '"name":"","qty":10,"box":"A","confidence":0.66}]}',
        rows: 4,
        cols: 5,
      );
      final cell = analysis.cellAt(1, 2)!;
      expect(cell.pn, '100nF');
      expect(cell.confidence, closeTo(0.66, 1e-9));
      expect(analysis.raw, contains('"qty":10'));
    });

    test('cells 是映射也认', () {
      final analysis = parseAnalysis(
        '{"cells":{"0,0":{"row":0,"col":0,"pn":"1K"}}}',
        rows: 2,
        cols: 2,
      );
      expect(analysis.cellAt(0, 0)!.pn, '1K');
    });

    test('缺 row/col 时用 1 基的 id 定位', () {
      final analysis = parseAnalysis(
        '{"cells":[{"id":"2-3","pn":"SY8301"}]}',
        rows: 4,
        cols: 5,
      );
      expect(analysis.cellAt(1, 2)!.pn, 'SY8301');
      expect(analysis.cellAt(0, 0), isNull);
    });

    test('越界的格子直接丢掉，其他照收', () {
      final analysis = parseAnalysis(
        '{"cells":[[9,9,"X","X",""],[0,1,"1K","1K",""]]}',
        rows: 2,
        cols: 2,
      );
      expect(analysis.count, 1);
      expect(analysis.cellAt(0, 1)!.pn, '1K');
    });

    test('全部越界 = 没读到格子', () {
      expect(
        () => parseAnalysis('{"cells":[[9,9,"X","X",""]]}', rows: 2, cols: 2),
        throwsAi(AiErrorKind.empty),
      );
    });

    test('不是 JSON 对象', () {
      expect(
        () => parseAnalysis('[[1,2,3]]', rows: 2, cols: 2),
        throwsAi(AiErrorKind.parse),
      );
    });

    test('cells 为空抛 empty 并保留原文', () {
      try {
        parseAnalysis('{"cells":[]}', rows: 2, cols: 2);
        fail('应该抛异常');
      } on AiException catch (error) {
        expect(error.kind, AiErrorKind.empty);
        expect(error.raw, '{"cells":[]}');
      }
    });

    test('半截 JSON 抛 parse', () {
      expect(
        () => parseAnalysis('{"cells":[[0,0,"10K"', rows: 2, cols: 2),
        throwsAi(AiErrorKind.parse),
      );
    });

    test('confidence 夹到 0~1', () {
      final high = parseAnalysis(
        '{"confidence":5,"cells":[[0,0,"","10K",""],[0,1,"","1K",""]]}',
        rows: 2,
        cols: 2,
      );
      expect(high.confidence, 1);
      final low = parseAnalysis(
        '{"confidence":-2,"cells":[[0,0,"","10K",""]]}',
        rows: 2,
        cols: 2,
      );
      expect(low.confidence, 0);
    });

    test('rawForDisplay 覆盖返回的原文（两次重试拼在一起）', () {
      final analysis = parseAnalysis(
        '{"cells":[[0,0,"","10K",""]]}',
        rows: 1,
        cols: 1,
        raw: '第一次\n\n--- 第二次 AI 返回 ---\n\n第二次',
      );
      expect(analysis.raw, contains('第二次 AI 返回'));
    });
  });
}
