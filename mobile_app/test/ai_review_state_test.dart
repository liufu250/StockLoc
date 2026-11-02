import 'package:flutter_test/flutter_test.dart';
import 'package:stockloc_mobile/ai/parse.dart';
import 'package:stockloc_mobile/ai/review_state.dart';

AiAnalysis _analysis(String json) =>
    parseAnalysis(json, rows: 4, cols: 5);

void main() {
  group('从 AI 结果生成草稿', () {
    test('按行列排序，带照片序号', () {
      final state = ReviewState.fromPhotos(
        rows: 4,
        cols: 5,
        photos: [
          _analysis('{"cells":[[1,2,"1K","1K",""],[0,0,"10K","10K",""]]}'),
          _analysis('{"cells":[[3,4,"100nF","100nF",""]]}'),
        ],
      );
      expect(state.total, 3);
      expect(state.drafts.map((d) => d.label).toList(), ['1-1', '2-3', '4-5']);
      expect(state.cellAt(0, 0)!.photoIndex, 0);
      expect(state.cellAt(3, 4)!.photoIndex, 1);
      expect(state.cellAt(2, 2), isNull);
    });

    test('后面的照片覆盖同一格', () {
      final state = ReviewState.fromPhotos(
        rows: 4,
        cols: 5,
        photos: [
          _analysis('{"cells":[[0,0,"10K","10K",""]]}'),
          _analysis('{"cells":[[0,0,"10K 0805","10K 0805",""]]}'),
        ],
      );
      expect(state.total, 1);
      expect(state.cellAt(0, 0)!.raw, '10K 0805');
      expect(state.cellAt(0, 0)!.photoIndex, 1);
    });
  });

  group('逐格确认状态', () {
    test('初始都未确认', () {
      final state = ReviewState.fromPhotos(
        rows: 4,
        cols: 5,
        photos: [_analysis('{"cells":[[0,0,"10K","10K",""]]}')],
      );
      expect(state.confirmedCount, 0);
      expect(state.readyToWrite, isEmpty);
      expect(state.writtenCount, 0);
    });

    test('确认后计入已确认 / 待写入', () {
      final state = ReviewState.fromPhotos(
        rows: 4,
        cols: 5,
        photos: [_analysis('{"cells":[[0,0,"10K","10K",""]]}')],
      );
      final draft = state.cellAt(0, 0)!;
      expect(state.confirm(draft), isTrue);
      expect(state.confirmedCount, 1);
      expect(state.readyToWrite, [draft]);
    });

    test('料号空不能确认（要清格用标为空）', () {
      final state = ReviewState.fromPhotos(
        rows: 4,
        cols: 5,
        photos: [_analysis('{"cells":[[0,0,"","",""]]}')],
      );
      final draft = state.cellAt(0, 0)!;
      expect(draft.pn, isEmpty);
      expect(state.confirm(draft), isFalse);
      expect(state.confirmedCount, 0);
    });

    test('改过之后要重新确认，写入标记清掉', () {
      final state = ReviewState.fromPhotos(
        rows: 4,
        cols: 5,
        photos: [_analysis('{"cells":[[0,0,"10K","10K",""]]}')],
      );
      final draft = state.cellAt(0, 0)!;
      state.confirm(draft);
      state.markWritten(draft, ok: true);
      expect(draft.wrote, isTrue);
      expect(state.readyToWrite, isEmpty);

      state.update(draft, pn: '22K', qtyText: '50');
      expect(draft.pn, '22K');
      expect(draft.qtyText, '50');
      expect(draft.confirmed, isFalse);
      expect(draft.wrote, isFalse);
      expect(state.readyToWrite, isEmpty);
    });

    test('标为空：确认 + 料号清掉 + 待写入', () {
      final state = ReviewState.fromPhotos(
        rows: 4,
        cols: 5,
        photos: [_analysis('{"cells":[[0,0,"10K","10K",""]]}')],
      );
      final draft = state.cellAt(0, 0)!;
      draft.qtyText = '100';
      state.markEmpty(draft);
      expect(draft.markedEmpty, isTrue);
      expect(draft.pn, isEmpty);
      expect(draft.qtyText, isEmpty);
      expect(draft.confirmed, isTrue);
      expect(state.readyToWrite, [draft]);
    });

    test('清空：回到未确认、不是标空', () {
      final state = ReviewState.fromPhotos(
        rows: 4,
        cols: 5,
        photos: [_analysis('{"cells":[[0,0,"10K","10K",""]]}')],
      );
      final draft = state.cellAt(0, 0)!;
      state.markEmpty(draft);
      expect(draft.markedEmpty, isTrue);
      state.clear(draft);
      expect(draft.pn, isEmpty);
      expect(draft.qtyText, isEmpty);
      expect(draft.ocrText, isNull);
      expect(draft.markedEmpty, isFalse);
      expect(draft.confirmed, isFalse);
      expect(state.readyToWrite, isEmpty);
    });

    test('写入成功/失败都记在草稿上', () {
      final state = ReviewState.fromPhotos(
        rows: 4,
        cols: 5,
        photos: [_analysis('{"cells":[[0,0,"10K","10K",""]]}')],
      );
      final draft = state.cellAt(0, 0)!;
      state.confirm(draft);
      state.markWritten(draft, ok: false, message: '电脑正忙');
      expect(draft.wrote, isFalse);
      expect(draft.writeMessage, '电脑正忙');
      expect(state.readyToWrite, [draft]); // 还留着，方便重试
      state.markWritten(draft, ok: true);
      expect(draft.wrote, isTrue);
      expect(draft.writeMessage, isNull);
      expect(state.writtenCount, 1);
      expect(state.readyToWrite, isEmpty);
    });
  });

  group('数量解析', () {
    test('留空 = 不改数量', () {
      expect(ReviewState.parseQty(''), isNull);
      expect(ReviewState.parseQty('   '), isNull);
    });

    test('整数 / 小数 / 带逗号', () {
      expect(ReviewState.parseQty('100'), 100);
      expect(ReviewState.parseQty(' 2.5 '), 2.5);
      expect(ReviewState.parseQty('1,000'), 1000);
    });

    test('非法数字给 null，但会被表单拦下', () {
      expect(ReviewState.parseQty('abc'), isNull);
      expect(ReviewState.isQtyValid('abc'), isFalse);
      expect(ReviewState.isQtyValid(''), isTrue);
      expect(ReviewState.isQtyValid('12.5'), isTrue);
    });
  });
}
