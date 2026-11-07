// 手机直连视觉模型的请求构造与返回解析：用 MockClient 抓真实发出的请求。
import 'dart:convert';

import 'package:flutter_test/flutter_test.dart';
import 'package:http/http.dart' as http;
import 'package:http/testing.dart';
import 'package:stockloc_mobile/ai/ai_client.dart';

const _settings = AiSettings(
  baseUrl: 'https://api.example.com/v1',
  model: 'vision-model',
  apiKey: 'sk-test',
);

http.Response _reply(String content, {int status = 200}) => http.Response(
      jsonEncode({
        'choices': [
          {
            'message': {'content': content},
          },
        ],
      }),
      status,
      headers: {'content-type': 'application/json; charset=utf-8'},
    );

void main() {
  test('chat/completions：地址、鉴权、图片和提示词', () async {
    late http.Request seen;
    final client = AiClient(
      _settings,
      client: MockClient((request) async {
        seen = request;
        return _reply(
          '```json\n{"corners":[[0.1,0.1],[0.9,0.1],[0.9,0.9],[0.1,0.9]],'
          '"confidence":0.8,"cells":[[0,0,"10K 0603","10K","贴片电阻"]]}\n```',
        );
      }),
    );
    final result = await client.analyzeCells(
      imageBytes: const [1, 2, 3],
      rows: 2,
      cols: 2,
    );
    expect(seen.method, 'POST');
    expect(seen.url.toString(), 'https://api.example.com/v1/chat/completions');
    expect(seen.headers['Authorization'], 'Bearer sk-test');
    final body = jsonDecode(seen.body) as Map<String, dynamic>;
    expect(body['model'], 'vision-model');
    expect(body['temperature'], 0);
    expect(body['max_tokens'], isA<int>());
    final messages = body['messages'] as List;
    expect(messages, hasLength(2));
    final content = (messages.last as Map)['content'] as List;
    expect((content.first as Map)['type'], 'text');
    final image = content.last as Map;
    expect(image['type'], 'image_url');
    expect(
      ((image['image_url'] as Map)['url'] as String).startsWith(
            'data:image/jpeg;base64,',
          ),
      isTrue,
    );
    expect(result.cells, hasLength(1));
    expect(result.cells.first.pn, '10K');
    expect(result.cells.first.spec, '0603');
    expect(result.confidence, closeTo(0.8, 1e-9));
    expect(result.corners, isNotNull);
  });

  test('第一次没读到格子：自动换短提示重试一次', () async {
    var calls = 0;
    final client = AiClient(
      _settings,
      client: MockClient((request) async {
        calls++;
        if (calls == 1) return _reply('{"confidence":0.2,"cells":[]}');
        return _reply(
          '{"cells":[[0,0,"100nF 0805","100nF","MLCC"]]}',
        );
      }),
    );
    final result = await client.analyzeCells(
      imageBytes: const [1],
      rows: 1,
      cols: 1,
    );
    expect(calls, 2);
    expect(result.cells.first.pn, '100nF');
    expect(result.raw, contains('第二次 AI 返回'));
  });

  test('两次都没读到：抛错并带上原文', () async {
    final client = AiClient(
      _settings,
      client: MockClient((_) async => _reply('{"cells":[]}')),
    );
    await expectLater(
      client.analyzeCells(imageBytes: const [1], rows: 1, cols: 1),
      throwsA(
        isA<AiException>().having(
          (error) => error.message,
          'message',
          contains('没有读到'),
        ),
      ),
    );
  });

  test('返回空内容：提示模型不支持图片', () async {
    final client = AiClient(
      _settings,
      client: MockClient((_) async => _reply('   ')),
    );
    await expectLater(
      client.analyzeCells(imageBytes: const [1], rows: 1, cols: 1),
      throwsA(
        isA<AiException>().having(
          (error) => error.message,
          'message',
          contains('空内容'),
        ),
      ),
    );
  });

  test('HTTP 401：提示 Key 不对', () async {
    final client = AiClient(
      _settings,
      client: MockClient(
        (_) async => http.Response(
          jsonEncode({
            'error': {'message': 'invalid api key'},
          }),
          401,
          headers: {'content-type': 'application/json'},
        ),
      ),
    );
    await expectLater(
      client.analyzeCells(imageBytes: const [1], rows: 1, cols: 1),
      throwsA(
        isA<AiException>().having(
          (error) => error.message,
          'message',
          allOf(contains('HTTP 401'), contains('Key')),
        ),
      ),
    );
  });

  test('listModels：GET /models 并带 Bearer', () async {
    late http.Request seen;
    final client = AiClient(
      _settings,
      client: MockClient((request) async {
        seen = request;
        return http.Response(
          jsonEncode({
            'data': [
              {'id': 'b-model'},
              {'id': 'a-model'},
            ],
          }),
          200,
          headers: {'content-type': 'application/json'},
        );
      }),
    );
    final models = await client.listModels();
    expect(seen.method, 'GET');
    expect(seen.url.toString(), 'https://api.example.com/v1/models');
    expect(seen.headers['Authorization'], 'Bearer sk-test');
    expect(models, ['a-model', 'b-model']);
  });

  test('reorder：把现有格位带上，解析 moves', () async {
    late http.Request seen;
    final client = AiClient(
      _settings,
      client: MockClient((request) async {
        seen = request;
        return _reply(
          '{"moves":[{"id":"0,0","row":1,"col":0,"photo":"22K"}]}',
        );
      }),
    );
    final result = await client.reorder(
      imageBytes: const [1],
      rows: 2,
      cols: 1,
      entries: [
        {'id': '0,0', 'label': '1', 'pn': '22K'},
      ],
    );
    final body = jsonDecode(seen.body) as Map<String, dynamic>;
    final prompt = (((body['messages'] as List).last as Map)['content'] as List)
        .first as Map;
    expect(prompt['text'], contains('"id":"0,0"'));
    expect(result.moves, hasLength(1));
    expect(result.moves.first.row, 1);
  });

  test('没有配置时不发请求', () async {
    var calls = 0;
    final client = AiClient(
      const AiSettings(),
      client: MockClient((_) async {
        calls++;
        return _reply('{}');
      }),
    );
    await expectLater(
      client.analyzeCells(imageBytes: const [1], rows: 1, cols: 1),
      throwsA(isA<AiException>()),
    );
    expect(calls, 0);
  });
}
