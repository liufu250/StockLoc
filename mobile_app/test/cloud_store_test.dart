import 'package:flutter_test/flutter_test.dart';
import 'package:stockloc_mobile/cloud/cloud_session.dart';

void main() {
  group('坚果云凭据存储', () {
    test('记住我：账号、库标识、应用密码都存下来', () async {
      final storage = MemorySecretStorage();
      final store = CloudStore(storage: storage);
      await store.write(const CloudSession(
        username: 'me@example.com',
        password: 'app-pass',
        library: 'home',
        remember: true,
      ));
      final loaded = await store.read();
      expect(loaded, isNotNull);
      expect(loaded!.username, 'me@example.com');
      expect(loaded.password, 'app-pass');
      expect(loaded.library, 'home');
      expect(loaded.remember, isTrue);
    });

    test('不记住我：不落盘应用密码，重启后当作没登录', () async {
      final storage = MemorySecretStorage();
      final store = CloudStore(storage: storage);
      await store.write(const CloudSession(
        username: 'me@example.com',
        password: 'app-pass',
        library: 'home',
        remember: false,
      ));
      final raw = storage.values['stockloc.cloud'] ?? '';
      expect(raw, isNot(contains('app-pass')));
      expect(await store.read(), isNull);
    });

    test('退出登录清凭据；仅本机开关单独存', () async {
      final storage = MemorySecretStorage();
      final store = CloudStore(storage: storage);
      await store.write(const CloudSession(
        username: 'me@example.com',
        password: 'app-pass',
        library: 'home',
        remember: true,
      ));
      await store.setLocalOnly(true);
      expect(await store.localOnly, isTrue);
      await store.clear();
      expect(await store.read(), isNull);
      expect(await store.localOnly, isTrue);
      await store.setLocalOnly(false);
      expect(await store.localOnly, isFalse);
    });

    test('损坏的 JSON 当作没登录并清掉', () async {
      final storage = MemorySecretStorage();
      storage.values['stockloc.cloud'] = '{not json';
      final store = CloudStore(storage: storage);
      expect(await store.read(), isNull);
      expect(storage.values.containsKey('stockloc.cloud'), isFalse);
    });
  });
}
