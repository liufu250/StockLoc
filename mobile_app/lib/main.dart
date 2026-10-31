import 'package:flutter/material.dart';
import 'package:flutter/services.dart';

import 'pages/home_page.dart';
import 'pages/pair_page.dart';
import 'session.dart';
import 'theme.dart';
import 'widgets.dart';

void main() {
  WidgetsFlutterBinding.ensureInitialized();
  SystemChrome.setSystemUIOverlayStyle(
    const SystemUiOverlayStyle(
      statusBarColor: Colors.transparent,
      statusBarIconBrightness: Brightness.dark,
      systemNavigationBarColor: AppColors.bg,
      systemNavigationBarIconBrightness: Brightness.dark,
    ),
  );
  runApp(const StockLocApp());
}

class StockLocApp extends StatefulWidget {
  const StockLocApp({super.key});

  @override
  State<StockLocApp> createState() => _StockLocAppState();
}

class _StockLocAppState extends State<StockLocApp> {
  final AppState _state = AppState();

  @override
  void initState() {
    super.initState();
    _state.restore();
  }

  @override
  void dispose() {
    _state.dispose();
    super.dispose();
  }

  @override
  Widget build(BuildContext context) {
    return AppScope(
      state: _state,
      child: MaterialApp(
        title: '库位管家',
        debugShowCheckedModeBanner: false,
        theme: buildAppTheme(),
        navigatorKey: _state.navigatorKey,
        home: const _RootSwitch(),
      ),
    );
  }
}

/// 有 session 进主界面，没有就回配对页（契约 §2.3）。
class _RootSwitch extends StatelessWidget {
  const _RootSwitch();

  @override
  Widget build(BuildContext context) {
    final app = AppScope.of(context);
    if (app.booting) return const _Splash();
    return app.session == null ? const PairPage() : const HomeShell();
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
