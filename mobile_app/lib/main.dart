import 'package:flutter/material.dart';
import 'package:flutter/services.dart';

import 'cloud/cloud_session.dart';
import 'pages/home_page.dart';
import 'pages/login_page.dart';
import 'session.dart';
import 'theme.dart';
import 'widgets.dart';

void main() {
  WidgetsFlutterBinding.ensureInitialized();
  runApp(const StockLocApp());
}

class StockLocApp extends StatefulWidget {
  const StockLocApp({super.key});

  @override
  State<StockLocApp> createState() => _StockLocAppState();
}

class _StockLocAppState extends State<StockLocApp> with WidgetsBindingObserver {
  final AppState _state = AppState(openLocalStore: true);

  @override
  void initState() {
    super.initState();
    WidgetsBinding.instance.addObserver(this);
    _state.restore();
  }

  @override
  void didChangeAppLifecycleState(AppLifecycleState state) {
    // 回前台立刻同步一次，不等 60s 定时器（契约 §7.3）。
    if (state == AppLifecycleState.resumed) {
      _state.sync?.onResume();
    }
  }

  /// 系统在深浅色之间切换：让旧页面的 `AppColors` 也跟着换（见 theme.dart）。
  @override
  void didChangePlatformBrightness() {
    if (mounted) setState(() {});
  }

  @override
  void dispose() {
    WidgetsBinding.instance.removeObserver(this);
    _state.dispose();
    super.dispose();
  }

  @override
  Widget build(BuildContext context) {
    final dark = WidgetsBinding
            .instance.platformDispatcher.platformBrightness ==
        Brightness.dark;
    final palette = dark ? ApplePalette.dark : ApplePalette.light;
    // 历史页面还在用 AppColors.*，先把它指到当前色板再建树。
    AppColors.use(palette);
    // 状态栏/导航栏图标跟着主题走（以前写死成深色图标，深色模式下看不见）。
    SystemChrome.setSystemUIOverlayStyle(
      SystemUiOverlayStyle(
        statusBarColor: Colors.transparent,
        statusBarIconBrightness: dark ? Brightness.light : Brightness.dark,
        systemNavigationBarColor: palette.background,
        systemNavigationBarIconBrightness:
            dark ? Brightness.light : Brightness.dark,
      ),
    );
    return AppScope(
      state: _state,
      child: MaterialApp(
        title: '库位管家',
        debugShowCheckedModeBanner: false,
        theme: buildAppTheme(),
        darkTheme: buildAppTheme(brightness: Brightness.dark),
        themeMode: ThemeMode.system,
        navigatorKey: _state.navigatorKey,
        home: const _RootSwitch(),
      ),
    );
  }
}

/// 选过使用方式就进主界面：本地库先给数据，网络在后台同步。
/// 什么都没选（或退出登录）才回登录页。
class _RootSwitch extends StatelessWidget {
  const _RootSwitch();

  @override
  Widget build(BuildContext context) {
    final app = AppScope.of(context);
    if (app.booting) return const _Splash();
    if (app.mode == SyncMode.none) return const LoginPage();
    if (app.mode == SyncMode.lan && app.session == null) {
      return const LoginPage();
    }
    return const HomeShell();
  }
}

class _Splash extends StatelessWidget {
  const _Splash();

  @override
  Widget build(BuildContext context) {
    return const Scaffold(
      body: Center(
        child: SizedBox(
          width: 22,
          height: 22,
          child: CircularProgressIndicator(strokeWidth: 2),
        ),
      ),
    );
  }
}
