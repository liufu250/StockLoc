import 'package:flutter_test/flutter_test.dart';
import 'package:stockloc_mobile/ai/prompt.dart';
import 'package:stockloc_mobile/ai/settings.dart';

void main() {
  group('思考档位 → 请求参数（照搬 _thinking_extra）', () {
    test('关 = thinking.type=disabled', () {
      expect(AiThinking.off.requestExtra, {
        'thinking': {'type': 'disabled'},
      });
    });

    test('低 = reasoning_effort=low', () {
      expect(AiThinking.low.requestExtra, {'reasoning_effort': 'low'});
    });

    test('高 = 不加参数', () {
      expect(AiThinking.high.requestExtra, isNull);
    });

    test('标签与解析', () {
      expect(AiThinking.off.label, '关');
      expect(AiThinking.low.label, '低');
      expect(AiThinking.high.label, '高');
      expect(AiThinkingX.parse('low'), AiThinking.low);
      expect(AiThinkingX.parse('high'), AiThinking.high);
      expect(AiThinkingX.parse('whatever'), AiThinking.off);
      expect(AiThinkingX.parse(null), AiThinking.off);
    });
  });

  group('整图预算 _photo_budget', () {
    test('7×8=56 格：长边 1440，关思考 5680', () {
      final budget = photoBudget(7, 8, AiThinking.off);
      expect(budget.maxSide, 1440);
      expect(budget.maxTokens, 5680);
    });

    test('低思考至少 16000', () {
      expect(photoBudget(7, 8, AiThinking.low).maxTokens, 16000);
      expect(photoBudget(2, 3, AiThinking.low).maxTokens, 16000);
    });

    test('高思考固定 30000', () {
      expect(photoBudget(7, 8, AiThinking.high).maxTokens, 30000);
    });

    test('小盒子长边 1280', () {
      final budget = photoBudget(2, 3, AiThinking.off);
      expect(budget.maxSide, 1280);
      expect(budget.maxTokens, 1200 + 6 * 80);
    });

    test('输出预算封顶 8000', () {
      final budget = photoBudget(10, 10, AiThinking.off);
      expect(budget.maxSide, 1440);
      expect(budget.maxTokens, 8000);
    });

    test('0 格也按 1 格算，不返回 0 预算', () {
      final budget = photoBudget(0, 0, AiThinking.off);
      expect(budget.maxSide, 1280);
      expect(budget.maxTokens, 1200 + 80);
    });
  });

  group('提示词（逐字照搬桌面端 CELL_PROMPT）', () {
    test('默认要求 corners，并带上行列数', () {
      final prompt = cellPrompt(7, 8);
      expect(prompt, contains('你在读取电子元件库位盒照片'));
      expect(prompt, contains('"corners":[[x,y],[x,y],[x,y],[x,y]]'));
      expect(prompt, contains('"cells":[[0,0,"标签原文","料号或型号","类型（可空）"]]'));
      expect(prompt, contains('这个盒子是 7 行 × 8 列，共 56 格。'));
      expect(prompt, contains('直接给最终 JSON，不要写分析过程。'));
      expect(prompt, contains('0.1Ω 写 0.1R'));
      expect(prompt, contains('FFC连接线(柔性扁平线缆)'));
    });

    test('网格已对好时不要 corners', () {
      final prompt = cellPrompt(4, 5, hasQuad: true);
      expect(prompt, contains('网格已经对好，不要返回 corners，也不要改网格。'));
      expect(prompt, isNot(contains('"corners"')));
      expect(prompt, contains('"confidence":0.0,"cells"'));
      expect(prompt, contains('这个盒子是 4 行 × 5 列，共 20 格。'));
    });

    test('重试提示更短、强制 JSON、带上行列数', () {
      final prompt = retryCellPrompt(7, 8);
      expect(prompt, contains('只返回 JSON 对象，不要 Markdown、不要解释'));
      expect(prompt, contains('"cells":[[row,col,raw,pn,name],...]'));
      expect(prompt, contains('corners 顺序左上、右上、右下、左下'));
      expect(prompt, contains('这个盒子是 7 行 × 8 列，共 56 格。'));
      expect(prompt.length, lessThan(cellPrompt(7, 8).length));
    });

    test('重试提示在网格已对好时不提 corners', () {
      final prompt = retryCellPrompt(3, 3, hasQuad: true);
      expect(prompt, contains('网格已经对好，不要返回 corners；'));
      expect(prompt, isNot(contains('"corners"')));
      expect(prompt, contains('共 9 格'));
    });
  });
}
