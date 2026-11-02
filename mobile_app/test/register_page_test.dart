import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:stockloc_mobile/cloud/config.dart';
import 'package:stockloc_mobile/pages/register_page.dart';

void main() {
  testWidgets('注册向导：三步状态，取消不提交任何凭据', (tester) async {
    var submits = 0;
    final opened = <String>[];
    await tester.pumpWidget(MaterialApp(
      home: Builder(
        builder: (context) => Scaffold(
          body: Center(
            child: ElevatedButton(
              onPressed: () => Navigator.of(context).push(
                MaterialPageRoute<void>(
                  builder: (_) => RegisterPage(
                    launcher: (uri) async {
                      opened.add(uri.toString());
                      return true;
                    },
                    onSubmit: (input) async {
                      submits++;
                      return null;
                    },
                  ),
                ),
              ),
              child: const Text('打开'),
            ),
          ),
        ),
      ),
    ));
    await tester.tap(find.text('打开'));
    await tester.pumpAndSettle();

    expect(find.text('第 1 / 3 步'), findsOneWidget);
    expect(find.text('打开坚果云注册页'), findsOneWidget);
    expect(submits, 0);

    await tester.tap(find.text('打开坚果云注册页'));
    await tester.pumpAndSettle();
    expect(opened, [kDavSignupUrl]);

    await tester.tap(find.byKey(const Key('register_next')));
    await tester.pumpAndSettle();
    expect(find.text('第 2 / 3 步'), findsOneWidget);
    expect(find.text('第三方应用管理'), findsOneWidget);

    await tester.tap(find.text('打开账户页（安全选项）'));
    await tester.pumpAndSettle();
    expect(opened, [kDavSignupUrl, kDavAccountUrl]);

    await tester.tap(find.byKey(const Key('register_next')));
    await tester.pumpAndSettle();
    expect(find.text('第 3 / 3 步'), findsOneWidget);
    expect(find.byKey(const Key('register_email')), findsOneWidget);
    expect(find.byKey(const Key('register_password')), findsOneWidget);
    expect(find.byKey(const Key('register_library')), findsOneWidget);
    expect(submits, 0);

    await tester.tap(find.byKey(const Key('register_back')));
    await tester.pumpAndSettle();
    expect(find.text('第 2 / 3 步'), findsOneWidget);

    await tester.tap(find.byKey(const Key('register_back')));
    await tester.pumpAndSettle();
    expect(find.text('第 1 / 3 步'), findsOneWidget);

    await tester.tap(find.text('取消'));
    await tester.pumpAndSettle();
    expect(find.text('打开'), findsOneWidget);
    expect(submits, 0);
  });

  testWidgets('注册向导：最后一步回填后提交一次，成功即关闭', (tester) async {
    RegisterInput? submitted;
    var submits = 0;
    await tester.pumpWidget(MaterialApp(
      home: Builder(
        builder: (context) => Scaffold(
          body: Center(
            child: ElevatedButton(
              onPressed: () => Navigator.of(context).push(
                MaterialPageRoute<void>(
                  builder: (_) => RegisterPage(
                    launcher: (_) async => true,
                    onSubmit: (input) async {
                      submits++;
                      submitted = input;
                      return null;
                    },
                  ),
                ),
              ),
              child: const Text('打开'),
            ),
          ),
        ),
      ),
    ));
    await tester.tap(find.text('打开'));
    await tester.pumpAndSettle();
    await tester.tap(find.byKey(const Key('register_next')));
    await tester.pumpAndSettle();
    await tester.tap(find.byKey(const Key('register_next')));
    await tester.pumpAndSettle();

    await tester.enterText(
        find.byKey(const Key('register_email')), 'me@example.com');
    await tester.enterText(find.byKey(const Key('register_password')), 'app-pass');
    await tester.enterText(find.byKey(const Key('register_library')), 'HOME');
    await tester.tap(find.text('完成并登录'));
    await tester.pumpAndSettle();

    expect(submits, 1);
    expect(submitted!.username, 'me@example.com');
    expect(submitted!.password, 'app-pass');
    expect(submitted!.library, 'home');
    expect(find.text('打开'), findsOneWidget);
  });

  testWidgets('注册向导：360 宽三步都不溢出', (tester) async {
    tester.view.physicalSize = const Size(360, 800);
    tester.view.devicePixelRatio = 1;
    addTearDown(() {
      tester.view.resetPhysicalSize();
      tester.view.resetDevicePixelRatio();
    });
    await tester.pumpWidget(MaterialApp(
      home: RegisterPage(
        launcher: (_) async => true,
        onSubmit: (_) async => null,
      ),
    ));
    expect(tester.takeException(), isNull);
    await tester.tap(find.byKey(const Key('register_next')));
    await tester.pumpAndSettle();
    expect(tester.takeException(), isNull);
    await tester.tap(find.byKey(const Key('register_next')));
    await tester.pumpAndSettle();
    expect(tester.takeException(), isNull);
  });

  testWidgets('注册向导：校验失败留在最后一步并显示原因', (tester) async {
    var submits = 0;
    await tester.pumpWidget(MaterialApp(
      home: RegisterPage(
        launcher: (_) async => true,
        onSubmit: (input) async {
          submits++;
          return '账号或应用密码不对。';
        },
      ),
    ));
    await tester.tap(find.byKey(const Key('register_next')));
    await tester.pumpAndSettle();
    await tester.tap(find.byKey(const Key('register_next')));
    await tester.pumpAndSettle();
    await tester.enterText(
        find.byKey(const Key('register_email')), 'me@example.com');
    await tester.enterText(find.byKey(const Key('register_password')), 'bad');
    await tester.tap(find.text('完成并登录'));
    await tester.pumpAndSettle();

    expect(submits, 1);
    expect(find.text('账号或应用密码不对。'), findsOneWidget);
    expect(find.text('第 3 / 3 步'), findsOneWidget);
  });
}
