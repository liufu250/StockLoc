import 'package:flutter_test/flutter_test.dart';
import 'package:stockloc_mobile/ai/settings.dart';

void main() {
  group('接口地址归一化', () {
    test('没写 scheme 补 https', () {
      expect(
        AiSettings.normalizeBaseUrl('api.openai.com/v1'),
        'https://api.openai.com/v1',
      );
    });

    test('保留 http 和端口（不补 8760）', () {
      expect(
        AiSettings.normalizeBaseUrl('http://192.168.1.9:8000/v1/'),
        'http://192.168.1.9:8000/v1',
      );
    });

    test('去掉首尾空白和结尾斜杠', () {
      expect(
        AiSettings.normalizeBaseUrl('  https://a.test/v1//  '),
        'https://a.test/v1',
      );
      expect(AiSettings.normalizeBaseUrl('   '), '');
    });

    test('大写 scheme 也认', () {
      expect(
        AiSettings.normalizeBaseUrl('HTTPS://API.TEST/v1'),
        'HTTPS://API.TEST/v1',
      );
    });

    test('chat/completions 地址', () {
      const settings = AiSettings(baseUrl: 'https://ai.test/v1');
      expect(settings.chatCompletionsUrl, 'https://ai.test/v1/chat/completions');
    });
  });

  group('配置对象', () {
    test('configured 只看地址和模型', () {
      expect(const AiSettings().configured, isFalse);
      expect(
        const AiSettings(baseUrl: 'https://a/v1').configured,
        isFalse,
      );
      expect(
        const AiSettings(baseUrl: 'https://a/v1', model: 'm').configured,
        isTrue,
      );
    });

    test('Key 可以为空（本机接口）', () {
      const settings = AiSettings(baseUrl: 'http://localhost:8000/v1', model: 'm');
      expect(settings.configured, isTrue);
      expect(settings.hasKey, isFalse);
    });

    test('host', () {
      expect(const AiSettings(baseUrl: 'https://ai.test/v1').host, 'ai.test');
      expect(const AiSettings().host, '');
    });

    test('JSON 往返', () {
      const settings = AiSettings(
        baseUrl: 'https://ai.test/v1',
        model: 'vis-1',
        apiKey: 'sk-1',
        thinking: AiThinking.low,
      );
      final restored = AiSettings.fromJson(settings.toJson());
      expect(restored.baseUrl, settings.baseUrl);
      expect(restored.model, settings.model);
      expect(restored.apiKey, settings.apiKey);
      expect(restored.thinking, AiThinking.low);
    });

    test('fromJson 会归一化地址、兼容缺字段', () {
      final restored = AiSettings.fromJson(const {
        'base_url': 'ai.test/v1/',
        'model': ' vis-1 ',
      });
      expect(restored.baseUrl, 'https://ai.test/v1');
      expect(restored.model, 'vis-1');
      expect(restored.apiKey, '');
      expect(restored.thinking, AiThinking.off);
    });

    test('copyWith', () {
      const settings = AiSettings(model: 'a');
      final next = settings.copyWith(thinking: AiThinking.high, apiKey: 'k');
      expect(next.model, 'a');
      expect(next.thinking, AiThinking.high);
      expect(next.apiKey, 'k');
    });
  });

  group('内存存储', () {
    test('读写清空', () async {
      final store = MemoryAiSettingsStore();
      expect((await store.read()).configured, isFalse);
      await store.write(
        const AiSettings(baseUrl: 'https://a/v1', model: 'm', apiKey: 'k'),
      );
      final loaded = await store.read();
      expect(loaded.model, 'm');
      expect(loaded.apiKey, 'k');
      await store.clear();
      expect((await store.read()).apiKey, isEmpty);
    });
  });
}
