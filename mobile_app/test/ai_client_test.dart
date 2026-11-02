import 'dart:async';
import 'dart:convert';
import 'dart:io';
import 'dart:typed_data';

import 'package:flutter_test/flutter_test.dart';
import 'package:http/http.dart' as http;
import 'package:http/testing.dart';
import 'package:stockloc_mobile/ai/client.dart';
import 'package:stockloc_mobile/ai/errors.dart';
import 'package:stockloc_mobile/ai/settings.dart';

const _jsonHeaders = {'content-type': 'application/json; charset=utf-8'};
const _settings = AiSettings(
  baseUrl: 'https://ai.test/v1',
  model: 'vis-1',
  apiKey: 'sk-secret',
);

final _image = Uint8List.fromList([0xFF, 0xD8, 0xFF, 0x00]);

http.Response _json(Object body) =>
    http.Response(jsonEncode(body), 200, headers: _jsonHeaders);

http.Response _chatOk(String content) => _json({
      'choices': [
        {
          'message': {'content': content},
          'finish_reason': 'stop',
        }
      ]
    });

http.Response _error(int status, String message) => http.Response(
      jsonEncode({
        'error': {'code': 'e$status', 'message': message}
      }),
      status,
      headers: _jsonHeaders,
    );

const _cellsJson = '{"cells":[[0,0,"10K 0805","10K",""]]}';

Matcher _throwsAi(AiErrorKind kind) => throwsA(
      isA<AiException>().having((e) => e.kind, 'kind', kind),
    );

void main() {
  group('请求体', () {
    test('照搬桌面端：model / temperature / max_tokens / system + 图片 data URL', () async {
      late http.Request seen;
      final client = AiClient(
        settings: _settings,
        clientFactory: () => MockClient((request) async {
          seen = request;
          return _chatOk(_cellsJson);
        }),
      );
      final analysis = await client.analyzePhoto(
        imageBytes: _image,
        rows: 7,
        cols: 8,
      );

      expect(analysis.count, 1);
      expect(seen.method, 'POST');
      expect(seen.url.toString(), 'https://ai.test/v1/chat/completions');
      expect(seen.headers['Authorization'], 'Bearer sk-secret');
      expect(seen.headers['Content-Type'], startsWith('application/json'));

      final body = jsonDecode(seen.body) as Map<String, dynamic>;
      expect(body['model'], 'vis-1');
      expect(body['temperature'], 0);
      expect(body['max_tokens'], 5680);
      expect(body['thinking'], {
        'type': 'disabled',
      });
      expect(body.containsKey('reasoning_effort'), isFalse);

      final messages = body['messages'] as List;
      expect(messages, hasLength(2));
      expect((messages[0] as Map)['role'], 'system');
      final content = (messages[1] as Map)['content'] as List;
      expect(content, hasLength(2));
      expect((content[0] as Map)['type'], 'text');
      expect(
        (content[0] as Map)['text'] as String,
        contains('这个盒子是 7 行 × 8 列，共 56 格。'),
      );
      expect((content[1] as Map)['type'], 'image_url');
      expect(
        ((content[1] as Map)['image_url'] as Map)['url'] as String,
        startsWith('data:image/jpeg;base64,'),
      );
    });

    test('低思考发 reasoning_effort，高思考不加参数', () async {
      final bodies = <Map<String, dynamic>>[];
      Future<void> run(AiThinking thinking) async {
        final client = AiClient(
          settings: _settings.copyWith(thinking: thinking),
          clientFactory: () => MockClient((request) async {
            bodies.add(jsonDecode(request.body) as Map<String, dynamic>);
            return _chatOk(_cellsJson);
          }),
        );
        await client.analyzePhoto(imageBytes: _image, rows: 2, cols: 2);
      }

      await run(AiThinking.low);
      await run(AiThinking.high);
      expect(bodies[0]['reasoning_effort'], 'low');
      expect(bodies[0].containsKey('thinking'), isFalse);
      expect(bodies[1].containsKey('reasoning_effort'), isFalse);
      expect(bodies[1].containsKey('thinking'), isFalse);
    });

    test('接口不认思考参数（400）时自动去掉参数重发', () async {
      final bodies = <Map<String, dynamic>>[];
      final client = AiClient(
        settings: _settings,
        clientFactory: () => MockClient((request) async {
          bodies.add(jsonDecode(request.body) as Map<String, dynamic>);
          if (bodies.length == 1) {
            return _error(400, 'thinking is not supported');
          }
          return _chatOk(_cellsJson);
        }),
      );
      final analysis =
          await client.analyzePhoto(imageBytes: _image, rows: 2, cols: 2);
      expect(analysis.count, 1);
      expect(bodies, hasLength(2));
      expect(bodies[0].containsKey('thinking'), isTrue);
      expect(bodies[1].containsKey('thinking'), isFalse);
    });
  });

  group('结果内容', () {
    test('content 是分段数组也能拼起来', () async {
      final client = AiClient(
        settings: _settings,
        clientFactory: () => MockClient((_) async => _json({
              'choices': [
                {
                  'message': {
                    'content': [
                      {'type': 'text', 'text': '{"cells":[[0,0,'},
                      {'type': 'text', 'text': '"1K","1K",""]]}'},
                    ]
                  },
                  'finish_reason': 'stop',
                }
              ]
            })),
      );
      final analysis =
          await client.analyzePhoto(imageBytes: _image, rows: 1, cols: 1);
      expect(analysis.cellAt(0, 0)!.pn, '1K');
    });

    test('只返回思考内容时提示换模型', () async {
      final client = AiClient(
        settings: _settings,
        clientFactory: () => MockClient((_) async => _json({
              'choices': [
                {
                  'message': {
                    'content': '',
                    'reasoning_content': '我想了很久…',
                  },
                  'finish_reason': 'length',
                }
              ]
            })),
      );
      try {
        await client.analyzePhoto(imageBytes: _image, rows: 2, cols: 2);
        fail('应该抛异常');
      } on AiException catch (error) {
        expect(error.kind, AiErrorKind.empty);
        expect(error.message, contains('思考内容'));
        expect(error.raw, contains('我想了很久'));
      }
    });

    test('200 里带 error 字段按接口错误处理', () async {
      final client = AiClient(
        settings: _settings,
        clientFactory: () => MockClient(
          (_) async => _json({
            'error': {'message': 'model not found'}
          }),
        ),
      );
      await expectLater(
        client.analyzePhoto(imageBytes: _image, rows: 2, cols: 2),
        throwsA(isA<AiException>()
            .having((e) => e.kind, 'kind', AiErrorKind.server)
            .having((e) => e.message, 'message', contains('model not found'))),
      );
    });

    test('第一次没读到格子：换短提示、关思考、30000 预算再试一次', () async {
      final bodies = <Map<String, dynamic>>[];
      final client = AiClient(
        settings: _settings,
        clientFactory: () => MockClient((request) async {
          bodies.add(jsonDecode(request.body) as Map<String, dynamic>);
          if (bodies.length == 1) return _chatOk('{"cells":[]}');
          return _chatOk(_cellsJson);
        }),
      );
      final analysis =
          await client.analyzePhoto(imageBytes: _image, rows: 2, cols: 2);
      expect(analysis.cellAt(0, 0)!.pn, '10K');
      expect(analysis.raw, contains('--- 第二次 AI 返回 ---'));
      expect(analysis.raw, contains('"cells":[]'));
      expect(bodies, hasLength(2));
      final second = bodies[1];
      expect(second['max_tokens'], 30000);
      expect(second['thinking'], {
        'type': 'disabled',
      });
      final content = ((second['messages'] as List)[1] as Map)['content'] as List;
      expect(
        (content[0] as Map)['text'] as String,
        contains('只返回 JSON 对象，不要 Markdown、不要解释'),
      );
    });

    test('两次都失败：原文里两段都保留', () async {
      final client = AiClient(
        settings: _settings,
        clientFactory: () => MockClient(
          (_) async => _chatOk('抱歉，我看不清这张照片。'),
        ),
      );
      try {
        await client.analyzePhoto(imageBytes: _image, rows: 2, cols: 2);
        fail('应该抛异常');
      } on AiException catch (error) {
        expect(error.kind, AiErrorKind.parse);
        expect(error.raw, contains('抱歉，我看不清这张照片。'));
        expect(error.raw, contains('--- 第二次 AI 返回 ---'));
      }
    });
  });

  group('HTTP 错误', () {
    test('401：提示 Key 错误，不重试', () async {
      var calls = 0;
      final client = AiClient(
        settings: _settings,
        clientFactory: () => MockClient((_) async {
          calls += 1;
          return _error(401, 'invalid api key');
        }),
      );
      try {
        await client.analyzePhoto(imageBytes: _image, rows: 2, cols: 2);
        fail('应该抛异常');
      } on AiException catch (error) {
        expect(error.kind, AiErrorKind.auth);
        expect(error.status, 401);
        expect(error.message, contains('API Key 无效'));
      }
      expect(calls, 1);
    });

    test('429：按 Retry-After 退避后重试', () async {
      var calls = 0;
      final sleeps = <Duration>[];
      final client = AiClient(
        settings: _settings,
        clientFactory: () => MockClient((_) async {
          calls += 1;
          if (calls == 1) {
            return http.Response(
              '{"error":{"code":"rate_limited","message":"slow down"}}',
              429,
              headers: {'retry-after': '3', ..._jsonHeaders},
            );
          }
          return _chatOk(_cellsJson);
        }),
        sleep: (delay) async => sleeps.add(delay),
      );
      final analysis =
          await client.analyzePhoto(imageBytes: _image, rows: 2, cols: 2);
      expect(analysis.count, 1);
      expect(calls, 2);
      expect(sleeps, [const Duration(seconds: 3)]);
    });

    test('5xx：指数退避重试，最多次数用完才报错', () async {
      var calls = 0;
      final sleeps = <Duration>[];
      final client = AiClient(
        settings: _settings,
        clientFactory: () => MockClient((_) async {
          calls += 1;
          return _error(503, 'busy');
        }),
        sleep: (delay) async => sleeps.add(delay),
      );
      await expectLater(
        client.analyzePhoto(imageBytes: _image, rows: 2, cols: 2),
        throwsA(isA<AiException>()
            .having((e) => e.status, 'status', 503)
            .having((e) => e.kind, 'kind', AiErrorKind.server)),
      );
      expect(calls, 3); // 第一次 + 2 次重试
      expect(sleeps, [const Duration(seconds: 1), const Duration(seconds: 2)]);
    });

    test('错误信息里的 Key 被抹掉', () async {
      final client = AiClient(
        settings: _settings,
        clientFactory: () =>
            MockClient((_) async => _error(500, 'upstream rejected sk-secret')),
      );
      try {
        await client.analyzePhoto(imageBytes: _image, rows: 2, cols: 2);
        fail('应该抛异常');
      } on AiException catch (error) {
        expect(error.message, contains('***'));
        expect(error.message, isNot(contains('sk-secret')));
      }
    });

    test('网络异常归为 network，不抛裸异常', () async {
      final client = AiClient(
        settings: _settings,
        clientFactory: () => MockClient(
          (_) async => throw const SocketException('no route'),
        ),
      );
      await expectLater(
        client.analyzePhoto(imageBytes: _image, rows: 2, cols: 2),
        _throwsAi(AiErrorKind.network),
      );
    });

    test('没填地址/模型直接给 config 错误', () async {
      const empty = AiSettings();
      await expectLater(
        AiClient(settings: empty).analyzePhoto(
          imageBytes: _image,
          rows: 2,
          cols: 2,
        ),
        _throwsAi(AiErrorKind.config),
      );
    });
  });

  group('取消', () {
    test('重试等待期间取消：不再发下一次请求', () async {
      var calls = 0;
      late AiClient client;
      client = AiClient(
        settings: _settings,
        clientFactory: () => MockClient((_) async {
          calls += 1;
          return _error(500, 'busy');
        }),
        sleep: (_) async => client.cancel(),
      );
      await expectLater(
        client.analyzePhoto(imageBytes: _image, rows: 2, cols: 2),
        _throwsAi(AiErrorKind.cancelled),
      );
      expect(calls, 1);
    });

    test('请求在飞时取消：即使响应回来也算取消', () async {
      final gate = Completer<http.Response>();
      final client = AiClient(
        settings: _settings,
        clientFactory: () => MockClient((_) => gate.future),
      );
      final future = client.analyzePhoto(imageBytes: _image, rows: 2, cols: 2);
      final expectation = expectLater(future, _throwsAi(AiErrorKind.cancelled));
      await Future<void>.delayed(Duration.zero);
      client.cancel();
      gate.complete(_chatOk(_cellsJson));
      await expectation;
    });
  });

  group('测试连接', () {
    test('发一条极小的文字请求', () async {
      late http.Request seen;
      final client = AiClient(
        settings: _settings,
        clientFactory: () => MockClient((request) async {
          seen = request;
          return _chatOk('OK');
        }),
      );
      final message = await client.testConnection();
      expect(message, contains('连接正常'));
      expect(message, contains('OK'));
      final body = jsonDecode(seen.body) as Map<String, dynamic>;
      expect(body['max_tokens'], 16);
      final content = ((body['messages'] as List)[1] as Map)['content'];
      expect(content, isA<String>());
      expect(content as String, contains('连通性测试'));
      expect(body.containsKey('thinking'), isFalse);
    });

    test('Key 错时给 401 提示', () async {
      final client = AiClient(
        settings: _settings,
        clientFactory: () => MockClient((_) async => _error(401, 'bad key')),
      );
      await expectLater(
        client.testConnection(),
        _throwsAi(AiErrorKind.auth),
      );
    });
  });
}
