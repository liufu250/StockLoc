import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:sqflite_common_ffi/sqflite_ffi.dart';
import 'package:stockloc_mobile/cloud/cloud_session.dart';
import 'package:stockloc_mobile/cloud/config.dart';
import 'package:stockloc_mobile/pages/login_page.dart';
import 'package:stockloc_mobile/session.dart';
import 'package:stockloc_mobile/widgets.dart';

class _MemorySessionStorage implements SessionStorage {
  Session? value;

  @override
  Future<Session?> read() async => value;

  @override
  Future<void> write(Session session) async => value = session;

  @override
  Future<void> clear() async => value = null;
}

void main() {
  TestWidgetsFlutterBinding.ensureInitialized();
  setUpAll(() {
    sqfliteFfiInit();
    databaseFactory = databaseFactoryFfi;
  });

  testWidgets('登录页：只显示内置同步服务，没有地址输入框', (tester) async {
    final state = AppState(
      storage: _MemorySessionStorage(),
      cloudStore: CloudStore(storage: MemorySecretStorage()),
      autoSync: false,
    );
    await tester.pumpWidget(AppScope(
      state: state,
      child: const MaterialApp(home: LoginPage()),
    ));

    expect(find.text(kDavServiceLabel), findsOneWidget);
    expect(find.text('服务器地址'), findsNothing);
    expect(find.byKey(const Key('login_email')), findsOneWidget);
    expect(find.byKey(const Key('login_password')), findsOneWidget);
    expect(find.byKey(const Key('login_library')), findsOneWidget);
    expect(find.byKey(const Key('login_remember')), findsOneWidget);
    expect(find.byKey(const Key('login_register')), findsOneWidget);
    expect(find.byKey(const Key('login_local')), findsOneWidget);
    expect(find.byKey(const Key('login_lan')), findsOneWidget);
    expect(find.text('连接局域网里的电脑'), findsOneWidget);
  });

  testWidgets('登录页：360 宽也不溢出', (tester) async {
    tester.view.physicalSize = const Size(360, 800);
    tester.view.devicePixelRatio = 1;
    addTearDown(() {
      tester.view.resetPhysicalSize();
      tester.view.resetDevicePixelRatio();
    });
    final state = AppState(
      storage: _MemorySessionStorage(),
      cloudStore: CloudStore(storage: MemorySecretStorage()),
      autoSync: false,
    );
    await tester.pumpWidget(AppScope(
      state: state,
      child: const MaterialApp(home: LoginPage()),
    ));
    await tester.pumpAndSettle();
    expect(tester.takeException(), isNull);
    await tester.drag(
      find.byType(SingleChildScrollView),
      const Offset(0, -700),
    );
    await tester.pumpAndSettle();
    expect(tester.takeException(), isNull);
    expect(find.text(kDavServiceLabel), findsOneWidget);
  });

  testWidgets('仅本机使用：点一下就进本机模式，不发网络请求', (tester) async {
    var clients = 0;
    final state = AppState(
      storage: _MemorySessionStorage(),
      cloudStore: CloudStore(storage: MemorySecretStorage()),
      autoSync: false,
      davFactory: (_) {
        clients++;
        throw StateError('本机模式不该建客户端');
      },
    );
    await tester.pumpWidget(AppScope(
      state: state,
      child: const MaterialApp(home: LoginPage()),
    ));
    await tester.ensureVisible(find.byKey(const Key('login_local')));
    await tester.pumpAndSettle();
    await tester.tap(find.byKey(const Key('login_local')));
    await tester.pumpAndSettle();
    expect(state.mode, SyncMode.local);
    expect(clients, 0);
  });

  testWidgets('注册账号：从登录页打开三步向导', (tester) async {
    final state = AppState(
      storage: _MemorySessionStorage(),
      cloudStore: CloudStore(storage: MemorySecretStorage()),
      autoSync: false,
    );
    await tester.pumpWidget(AppScope(
      state: state,
      child: const MaterialApp(home: LoginPage()),
    ));
    await tester.ensureVisible(find.byKey(const Key('login_register')));
    await tester.pumpAndSettle();
    await tester.tap(find.byKey(const Key('login_register')));
    await tester.pumpAndSettle();
    expect(find.text('注册坚果云账号'), findsOneWidget);
    expect(find.text('第 1 / 3 步'), findsOneWidget);
  });
}
