import 'package:flutter/material.dart';

import '../data/sync_engine.dart';
import '../theme.dart';
import '../widgets.dart';
import 'boxes_page.dart';
import 'pending_page.dart';
import 'search_page.dart';
import 'settings_page.dart';
import 'weld_page.dart';

/// 主界面：顶部选项框（搜索 / 盒子 / 设置），下方是白色工作区。
class HomeShell extends StatefulWidget {
  const HomeShell({super.key});

  @override
  State<HomeShell> createState() => _HomeShellState();
}

class _HomeShellState extends State<HomeShell> {
  int _index = 0;

  static const _tabs = <({String label, IconData icon})>[
    (label: '库存查询', icon: Icons.search_rounded),
    (label: '盒子', icon: Icons.grid_view_rounded),
    (label: '待入库', icon: Icons.inbox_rounded),
    (label: '焊接', icon: Icons.handyman_rounded),
    (label: '设置', icon: Icons.settings_outlined),
  ];

  @override
  Widget build(BuildContext context) {
    final app = AppScope.of(context);
    final sync = app.sync;
    return Scaffold(
      body: SafeArea(
        bottom: false,
        child: Column(
          children: [
            Padding(
              padding: const EdgeInsets.fromLTRB(16, 8, 16, 0),
              child: Column(
                crossAxisAlignment: CrossAxisAlignment.start,
                children: [
                  Row(
                    children: [
                      const Text(
                        '库位管家',
                        style: TextStyle(
                          fontSize: 20,
                          fontWeight: FontWeight.w700,
                          color: AppColors.text,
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
                  const SizedBox(height: 10),
                  SingleChildScrollView(
                    scrollDirection: Axis.horizontal,
                    child: Row(
                      children: [
                        for (var i = 0; i < _tabs.length; i++) ...[
                          if (i > 0) const SizedBox(width: 6),
                          _TabButton(
                            label: _tabs[i].label,
                            icon: _tabs[i].icon,
                            selected: _index == i,
                            onTap: () => setState(() => _index = i),
                          ),
                        ],
                      ],
                    ),
                  ),
                ],
              ),
            ),
            const SizedBox(height: 10),
            Expanded(
              child: IndexedStack(
                index: _index,
                children: const [
                  SearchPage(),
                  BoxesPage(),
                  PendingPage(),
                  WeldPage(),
                  SettingsPage(),
                ],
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
    return InkWell(
      onTap: onTap,
      borderRadius: BorderRadius.circular(kRadiusSmall),
      child: AnimatedContainer(
        duration: const Duration(milliseconds: 140),
        padding: const EdgeInsets.symmetric(horizontal: 13, vertical: 8),
        decoration: BoxDecoration(
          color: selected ? AppColors.card : Colors.transparent,
          borderRadius: BorderRadius.circular(kRadiusSmall),
          border: Border.all(
            color: selected ? AppColors.line : Colors.transparent,
          ),
        ),
        child: Row(
          mainAxisSize: MainAxisSize.min,
          children: [
            Icon(
              icon,
              size: 16,
              color: selected ? AppColors.accent : AppColors.muted,
            ),
            const SizedBox(width: 6),
            Text(
              label,
              style: TextStyle(
                fontSize: 13.5,
                fontWeight: selected ? FontWeight.w700 : FontWeight.w500,
                color: selected ? AppColors.text : AppColors.muted,
              ),
            ),
          ],
        ),
      ),
    );
  }
}
