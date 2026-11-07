import 'package:flutter/material.dart';
import 'package:flutter/services.dart';

import 'cloud/cloud_session.dart';
import 'pages/home_page.dart';
import 'pages/login_page.dart';
import 'session.dart';
import 'splash.dart';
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
///
/// 启动页放完后**不直接替换页面**，而是把它当作一层覆盖在上面的白色，
/// 慢慢淡出：底下的主界面已经排好版、画过一帧，露出来时不会生硬地「闪」。
class _RootSwitch extends StatefulWidget {
  const _RootSwitch();

  @override
  State<_RootSwitch> createState() => _RootSwitchState();
}

class _RootSwitchState extends State<_RootSwitch> {
  /// 启动动画放完了：底下的页面开始建，但还被启动页盖着。
  bool _splashDone = false;

  /// 底下的页面已经画过一帧，可以开始淡出启动页了。
  bool _pageReady = false;

  /// 启动页已经完全淡出、可以摘掉。
  bool _splashGone = false;

  static const Duration _splashFade = Duration(milliseconds: 420);

  void _onSplashDone() {
    if (_splashDone || !mounted) return;
    setState(() => _splashDone = true);
    // 等下一帧：让主界面先在白底下面排好版、画出来，再开始淡出。
    WidgetsBinding.instance.addPostFrameCallback((_) {
      if (mounted) setState(() => _pageReady = true);
    });
  }

  @override
  Widget build(BuildContext context) {
    final app = AppScope.of(context);

    Widget? page;
    if (_splashDone) {
      if (app.mode == SyncMode.none) {
        page = const LoginPage();
      } else if (app.mode == SyncMode.lan && app.session == null) {
        page = const LoginPage();
      } else {
        page = const HomeShell();
      }
    }

    // 数据还没恢复完就先别露：宁可多停一会儿白底。
    final reveal = _pageReady && !app.booting;

    return Stack(
      fit: StackFit.expand,
      children: [
        if (page != null)
          KeyedSubtree(key: const ValueKey('page'), child: page),
        if (!_splashGone)
          IgnorePointer(
            ignoring: reveal,
            child: AnimatedOpacity(
              opacity: reveal ? 0 : 1,
              duration: _splashFade,
              curve: Curves.easeInOut,
              onEnd: () {
                if (reveal && mounted && !_splashGone) {
                  setState(() => _splashGone = true);
                }
              },
              // 固定 key：页面插到它下面时 State 不能被重建，否则动画会重新开始。
              child: SplashScreen(
                key: const ValueKey('splash'),
                onDone: _onSplashDone,
              ),
            ),
          ),
      ],
    );
  }
}
