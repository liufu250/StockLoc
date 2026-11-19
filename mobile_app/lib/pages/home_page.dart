import 'package:flutter/material.dart';

import '../data/sync_engine.dart';
import '../haptics.dart';
import '../theme.dart';
import '../widgets.dart';
import 'boards_page.dart';
import 'boxes_page.dart';
import 'pending_page.dart';
import 'search_page.dart';
import 'settings_page.dart';
import 'weld_page.dart';

/// 主界面：顶部选项框（搜索 / 盒子 / 设置），下方是白色工作区。
class HomeShell extends StatefulWidget {
  const HomeShell({super.key, this.initialIndex = 0});

  /// 起始页签，默认首页；截图和宣传图需要直接停在某个页签上。
  final int initialIndex;

  @override
  State<HomeShell> createState() => _HomeShellState();
}

class _HomeShellState extends State<HomeShell> {
  late int _index = widget.initialIndex;

  static const _tabs = <({String label, IconData icon})>[
    (label: '库存查询', icon: Icons.search_rounded),
    (label: '盒子', icon: Icons.grid_view_rounded),
    (label: '待入库', icon: Icons.inbox_rounded),
    (label: '焊接', icon: Icons.handyman_rounded),
    (label: '板子库', icon: Icons.memory_rounded),
    (label: '设置', icon: Icons.settings_outlined),
  ];

  @override
  Widget build(BuildContext context) {
    final app = AppScope.of(context);
    final sync = app.sync;
    final size = MediaQuery.sizeOf(context);
    final landscape = size.width > size.height;
    // 焊接页不要大标题：内容直接贴着状态栏
    final showTitle = _index != 3 && _index != 4;
    final content = IndexedStack(
      key: const ValueKey('home-content'),
      index: _index,
      children: const [
        SearchPage(),
        BoxesPage(),
        PendingPage(),
        WeldPage(),
        BoardsPage(),
        SettingsPage(),
      ],
    );

    // 横竖屏共用**同一棵树**（只换 Flex 方向和栏的位置）：
    // 旋转时不重建页面，3D、搜索框、二级详情都不会丢状态。
    return Scaffold(
      body: SafeArea(
        bottom: false,
        child: Flex(
          direction: landscape ? Axis.horizontal : Axis.vertical,
          children: [
            // 0: 横屏左侧栏 / 竖屏占位
            landscape ? _rail(context) : const SizedBox.shrink(),
            // 1: 竖屏大标题 / 横屏占位
            !landscape && showTitle
                ? Padding(
                    padding: const EdgeInsets.fromLTRB(16, 8, 16, 12),
                    child: Row(
                      children: [
                        Text(
                          '库位管家',
                          style: TextStyle(
                            fontSize: 34,
                            fontWeight: FontWeight.w700,
                            color: AppColors.text,
                            letterSpacing: 0.37,
                          ),
                        ),
                        const SizedBox(width: 10),
                        Expanded(
                          child: Align(
                            alignment: Alignment.centerRight,
                            child: SyncBadge(
                              phase: sync?.phase ?? SyncPhase.idle,
                              conn: app.conn,
                              mode: app.mode,
                              lastSyncAt: sync?.lastSyncAt,
                              pending: sync?.pendingCount ?? 0,
                              conflicts: sync?.conflictCount ?? 0,
                              onTap: () => app.syncNow(),
                            ),
                          ),
                        ),
                      ],
                    ),
                  )
                : const SizedBox.shrink(),
            // 2: 内容区（位置固定，旋转时 element 不会换位置）
            Expanded(child: content),
            // 3: 竖屏底部页签 / 横屏占位
            landscape ? const SizedBox.shrink() : _tabBar(context),
          ],
        ),
      ),
    );
  }

  /// 底部页签（竖屏唯一导航）。
  Widget _tabBar(BuildContext context) {
    final palette = ApplePalette.of(context);
    return Container(
      key: const ValueKey('home-tabbar'),
      decoration: BoxDecoration(
        color: palette.isDark ? palette.card : const Color(0xF2F9F9F9),
        border: Border(
          top: BorderSide(
            color: palette.separator,
            width: ApplePalette.hairline(context),
          ),
        ),
      ),
      child: SafeArea(
        top: false,
        child: SizedBox(
          height: 50,
          child: Row(
            children: [
              for (var i = 0; i < _tabs.length; i++)
                Expanded(
                  child: _TabButton(
                    label: _tabs[i].label,
                    icon: _tabs[i].icon,
                    selected: _index == i,
                    onTap: () => _select(i),
                  ),
                ),
            ],
          ),
        ),
      ),
    );
  }

  /// 横屏左侧栏：宽 72，5 个页签垂直居中，不留多余上下留白。
  Widget _rail(BuildContext context) {
    final palette = ApplePalette.of(context);
    return Container(
      key: const ValueKey('home-rail'),
      width: 72,
      height: double.infinity,
      color: palette.isDark ? palette.card : palette.background,
      padding: const EdgeInsets.symmetric(horizontal: 2),
      child: Center(
        child: Column(
          mainAxisSize: MainAxisSize.min,
          children: [
            for (var i = 0; i < _tabs.length; i++) ...[
              if (i > 0) const SizedBox(height: 2),
              _RailButton(
                label: _tabs[i].label,
                icon: _tabs[i].icon,
                selected: _index == i,
                onTap: () => _select(i),
              ),
            ],
          ],
        ),
      ),
    );
  }

  void _select(int i) {
    tapHaptic();
    // 切页签先收键盘：否则搜索框的光标和键盘会跟着到别的页签上
    FocusManager.instance.primaryFocus?.unfocus();
    setState(() => _index = i);
  }
}

/// 横屏左侧栏的一格：图标 22 + 文字 10.5，选中浅蓝底 + 蓝字。
class _RailButton extends StatelessWidget {
  const _RailButton({
    required this.label,
    required this.icon,
    required this.selected,
    required this.onTap,
  });

  final String label;
  final IconData icon;
  final bool selected;
  final VoidCallback onTap;

  @override
  Widget build(BuildContext context) {
    final palette = ApplePalette.of(context);
    return InkWell(
      onTap: onTap,
      borderRadius: BorderRadius.circular(10),
      child: Container(
        width: 64,
        padding: const EdgeInsets.symmetric(vertical: 6),
        decoration: BoxDecoration(
          color: selected
              ? palette.accent.withValues(alpha: 0.14)
              : Colors.transparent,
          borderRadius: BorderRadius.circular(10),
        ),
        child: Column(
          mainAxisSize: MainAxisSize.min,
          children: [
            Icon(
              icon,
              size: 22,
              color: selected ? palette.accent : palette.textSecondary,
            ),
            const SizedBox(height: 2),
            Text(
              label,
              style: TextStyle(
                fontSize: 10.5,
                height: 1.1,
                fontWeight: selected ? FontWeight.w600 : FontWeight.w400,
                color: selected ? palette.accent : palette.textSecondary,
              ),
            ),
          ],
        ),
      ),
    );
  }
}

class _TabButton extends StatelessWidget {
  const _TabButton({
    required this.label,
    required this.icon,
    required this.selected,
    required this.onTap,
  });

  final String label;
  final IconData icon;
  final bool selected;
  final VoidCallback onTap;

  @override
  Widget build(BuildContext context) {
    // iOS 页签观感：图标 24 + 文字 10，选中蓝
    return InkWell(
      onTap: onTap,
      borderRadius: BorderRadius.circular(10),
      child: AnimatedContainer(
        duration: const Duration(milliseconds: 140),
        padding: const EdgeInsets.symmetric(horizontal: 12, vertical: 4),
        decoration: const BoxDecoration(color: Colors.transparent),
        child: Column(
          mainAxisSize: MainAxisSize.min,
          children: [
            Icon(
              icon,
              size: 22,
              color: selected ? AppColors.accent : AppColors.muted,
            ),
            const SizedBox(height: 2),
            Text(
              label,
              style: TextStyle(
                fontSize: 10,
                height: 1.1,
                fontWeight: selected ? FontWeight.w600 : FontWeight.w400,
                color: selected ? AppColors.accent : AppColors.muted,
              ),
            ),
          ],
        ),
      ),
    );
  }
}
