import 'package:flutter/material.dart';

import 'cloud/cloud_session.dart';
import 'data/sync_engine.dart';
import 'discovery.dart';
import 'session.dart';
import 'theme.dart';

/// 发现不到电脑时的排查清单（配对页 / 离线页共用）。
const String kDiscoveryHints = '发现不到电脑，按这个顺序看一下：\n'
    '· 手机和电脑连的是同一个 Wi-Fi（不是访客网络，也没挂着 VPN / 代理）\n'
    '· 电脑上 StockLoc 还开着，「设置 → 手机访问」的开关也是开的\n'
    '· 电脑防火墙放开 UDP 5353（mDNS）和面板上显示的那个 TCP 端口\n'
    '· 路由器没开「AP 隔离 / 客户端隔离」\n'
    '· 实在发现不到，就手输电脑上显示的地址，或者直接扫码配对';

/// 全 App 共用一个 AppState（会话 + 连接状态）。
class AppScope extends InheritedNotifier<AppState> {
  const AppScope({super.key, required AppState state, required super.child})
      : super(notifier: state);

  static AppState of(BuildContext context) =>
      context.dependOnInheritedWidgetOfExactType<AppScope>()!.notifier!;

  /// 不订阅变化（在 initState / 回调里取用）。
  static AppState read(BuildContext context) =>
      context.getInheritedWidgetOfExactType<AppScope>()!.notifier!;
}

/// 圆角白卡片，和桌面端的表格/分组卡片同款。
class SectionCard extends StatelessWidget {
  const SectionCard({
    super.key,
    this.title,
    this.trailing,
    required this.child,
    this.padding = const EdgeInsets.all(14),
  });

  final String? title;
  final Widget? trailing;
  final Widget child;
  final EdgeInsets padding;

  @override
  Widget build(BuildContext context) {
    final palette = ApplePalette.of(context);
    return Container(
      decoration: BoxDecoration(
        color: palette.card,
        borderRadius: BorderRadius.circular(kRadius),
        border: Border.all(
          color: palette.separator,
          width: ApplePalette.hairline(context),
        ),
      ),
      padding: padding,
      child: Column(
        crossAxisAlignment: CrossAxisAlignment.start,
        children: [
          if (title != null) ...[
            Row(
              children: [
                Expanded(
                  child: Text(
                    title!,
                    style: TextStyle(
                      fontSize: 13,
                      fontWeight: FontWeight.w700,
                      color: palette.text,
                    ),
                  ),
                ),
                ?trailing,
              ],
            ),
            const SizedBox(height: 10),
          ],
          child,
        ],
      ),
    );
  }
}

/// 表单字段：标题在上、输入框在下（桌面端也是这个顺序）。
class LabeledField extends StatelessWidget {
  const LabeledField({
    super.key,
    required this.label,
    required this.child,
    this.hint,
  });

  final String label;
  final Widget child;
  final String? hint;

  @override
  Widget build(BuildContext context) {
    return Column(
      crossAxisAlignment: CrossAxisAlignment.start,
      children: [
        Text(
          label,
          style: const TextStyle(
            fontSize: 12.5,
            fontWeight: FontWeight.w600,
            color: AppColors.muted,
          ),
        ),
        const SizedBox(height: 6),
        child,
        if (hint != null) ...[
          const SizedBox(height: 6),
          Text(
            hint!,
            style: const TextStyle(fontSize: 11.5, color: AppColors.placeholder),
          ),
        ],
      ],
    );
  }
}

/// 连接状态小圆点 + 文字。
class ConnBadge extends StatelessWidget {
  const ConnBadge({super.key, required this.conn, this.textStyle});

  final ConnState conn;
  final TextStyle? textStyle;

  @override
  Widget build(BuildContext context) {
    final (color, label) = switch (conn) {
      ConnState.online => (AppColors.ok, '在线'),
      ConnState.checking => (AppColors.accent, '连接中'),
      ConnState.offline => (AppColors.muted, '离线'),
      ConnState.unknown => (AppColors.placeholder, '未检查'),
    };
    return Row(
      mainAxisSize: MainAxisSize.min,
      children: [
        Container(
          width: 7,
          height: 7,
          decoration: BoxDecoration(color: color, shape: BoxShape.circle),
        ),
        const SizedBox(width: 6),
        Text(
          label,
          style: textStyle ??
              TextStyle(fontSize: 12, color: color, fontWeight: FontWeight.w600),
        ),
      ],
    );
  }
}

/// 顶部同步状态：`在线 / 离线 / 同步中` + 最后同步时间 + 待同步条数。
///
/// 失败不弹框，只在这里说人话；点一下立刻重试。
class SyncBadge extends StatelessWidget {
  const SyncBadge({
    super.key,
    required this.phase,
    required this.conn,
    this.mode = SyncMode.none,
    this.lastSyncAt,
    this.pending = 0,
    this.conflicts = 0,
    this.onTap,
  });

  final SyncPhase phase;
  final ConnState conn;
  final SyncMode mode;
  final DateTime? lastSyncAt;
  final int pending;
  final int conflicts;
  final VoidCallback? onTap;

  static String _time(DateTime? time) {
    if (time == null) return '';
    String two(int value) => value.toString().padLeft(2, '0');
    return '${two(time.hour)}:${two(time.minute)}';
  }

  @override
  Widget build(BuildContext context) {
    if (mode == SyncMode.local) {
      return InkWell(
        onTap: onTap,
        borderRadius: BorderRadius.circular(6),
        child: Padding(
          padding: const EdgeInsets.symmetric(horizontal: 2, vertical: 4),
          child: Row(
            mainAxisSize: MainAxisSize.min,
            children: [
              Container(
                width: 7,
                height: 7,
                decoration: const BoxDecoration(
                  color: AppColors.placeholder,
                  shape: BoxShape.circle,
                ),
              ),
              const SizedBox(width: 6),
              const Flexible(
                child: Text(
                  '本机模式 · 未开启同步',
                  maxLines: 1,
                  overflow: TextOverflow.ellipsis,
                  style: TextStyle(
                    fontSize: 11.5,
                    color: AppColors.muted,
                    fontWeight: FontWeight.w600,
                  ),
                ),
              ),
            ],
          ),
        ),
      );
    }
    final (color, label) = switch (phase) {
      SyncPhase.syncing => (AppColors.accent, '同步中…'),
      _ when conflicts > 0 => (AppColors.warn, '冲突 $conflicts 条'),
      SyncPhase.online => (
          AppColors.ok,
          lastSyncAt == null
              ? (mode == SyncMode.cloud ? '已连上坚果云' : '在线 · 还没同步过')
              : '已同步 ${_time(lastSyncAt)}',
        ),
      SyncPhase.offline => (
          AppColors.muted,
          lastSyncAt == null
              ? (mode == SyncMode.cloud ? '还没连上坚果云' : '离线 · 还没有本地数据')
              : (mode == SyncMode.cloud
                  ? '未连上坚果云 · 改动在本机'
                  : '离线 · 数据截至 ${_time(lastSyncAt)}'),
        ),
      SyncPhase.idle => (
          conn == ConnState.online ? AppColors.ok : AppColors.placeholder,
          conn == ConnState.online ? '在线' : '等待同步',
        ),
    };
    final suffix = pending > 0 ? ' · $pending 条待同步' : '';
    return InkWell(
      onTap: onTap,
      borderRadius: BorderRadius.circular(6),
      child: Padding(
        padding: const EdgeInsets.symmetric(horizontal: 2, vertical: 4),
        child: Row(
          mainAxisSize: MainAxisSize.min,
          children: [
            if (phase == SyncPhase.syncing)
              const SizedBox(
                width: 9,
                height: 9,
                child: CircularProgressIndicator(
                  strokeWidth: 1.5,
                  color: AppColors.accent,
                ),
              )
            else
              Container(
                width: 7,
                height: 7,
                decoration: BoxDecoration(color: color, shape: BoxShape.circle),
              ),
            const SizedBox(width: 6),
            Flexible(
              child: Text(
                '$label$suffix',
                maxLines: 1,
                overflow: TextOverflow.ellipsis,
                style: TextStyle(
                  fontSize: 11.5,
                  color: color,
                  fontWeight: FontWeight.w600,
                ),
              ),
            ),
          ],
        ),
      ),
    );
  }
}

/// 一行「名称 — 值」，值可选中复制。
class KvRow extends StatelessWidget {
  const KvRow({
    super.key,
    required this.label,
    required this.value,
    this.mono = false,
  });

  final String label;
  final String value;
  final bool mono;

  @override
  Widget build(BuildContext context) {
    return Padding(
      padding: const EdgeInsets.symmetric(vertical: 5),
      child: Row(
        crossAxisAlignment: CrossAxisAlignment.start,
        children: [
          SizedBox(
            width: 92,
            child: Text(
              label,
              style: const TextStyle(fontSize: 13, color: AppColors.muted),
            ),
          ),
          Expanded(
            child: SelectableText(
              value.isEmpty ? '—' : value,
              style: TextStyle(
                fontSize: 13,
                color: AppColors.text,
                fontFamily: mono ? 'monospace' : null,
              ),
            ),
          ),
        ],
      ),
    );
  }
}

/// 空列表 / 无数据的一句话。
class EmptyHint extends StatelessWidget {
  const EmptyHint({super.key, required this.text, this.icon});

  final String text;
  final IconData? icon;

  @override
  Widget build(BuildContext context) {
    return Center(
      child: Padding(
        padding: const EdgeInsets.symmetric(vertical: 40, horizontal: 24),
        child: Column(
          mainAxisSize: MainAxisSize.min,
          children: [
            if (icon != null) ...[
              Icon(icon, size: 30, color: AppColors.placeholder),
              const SizedBox(height: 10),
            ],
            Text(
              text,
              textAlign: TextAlign.center,
              style: const TextStyle(fontSize: 13, color: AppColors.muted),
            ),
          ],
        ),
      ),
    );
  }
}

/// 错误条：给一句人话 + 「重试」。
class ErrorBar extends StatelessWidget {
  const ErrorBar({super.key, required this.message, this.onRetry});

  final String message;
  final VoidCallback? onRetry;

  @override
  Widget build(BuildContext context) {
    return Container(
      margin: const EdgeInsets.fromLTRB(14, 10, 14, 0),
      padding: const EdgeInsets.fromLTRB(12, 10, 8, 10),
      decoration: BoxDecoration(
        color: AppColors.warnBg,
        borderRadius: BorderRadius.circular(kRadiusSmall),
      ),
      child: Row(
        children: [
          const Icon(Icons.wifi_off_rounded, size: 16, color: AppColors.warn),
          const SizedBox(width: 8),
          Expanded(
            child: Text(
              message,
              style: const TextStyle(fontSize: 12.5, color: AppColors.warn),
            ),
          ),
          if (onRetry != null)
            TextButton(
              onPressed: onRetry,
              style: TextButton.styleFrom(
                foregroundColor: AppColors.accent,
                minimumSize: const Size(52, 32),
                padding: const EdgeInsets.symmetric(horizontal: 8),
              ),
              child: const Text('重试', style: TextStyle(fontSize: 12.5)),
            ),
        ],
      ),
    );
  }
}

/// 小标签（封装 / 耐压 / 数量单位）
class TagChip extends StatelessWidget {
  const TagChip(this.text, {super.key, this.color, this.background});

  final String text;
  final Color? color;
  final Color? background;

  @override
  Widget build(BuildContext context) {
    return Container(
      padding: const EdgeInsets.symmetric(horizontal: 7, vertical: 2.5),
      decoration: BoxDecoration(
        color: background ?? AppColors.accentSoft,
        borderRadius: BorderRadius.circular(5),
      ),
      child: Text(
        text,
        style: TextStyle(
          fontSize: 11,
          color: color ?? AppColors.accent,
          fontWeight: FontWeight.w600,
        ),
      ),
    );
  }
}

/// 页头：图标 + App 名 + 一句副标题（配对页 / 离线页共用）。
class BrandHeader extends StatelessWidget {
  const BrandHeader({super.key, this.subtitle = '手机端 · 可离线查询与修改'});

  final String subtitle;

  @override
  Widget build(BuildContext context) {
    return Row(
      children: [
        Container(
          width: 46,
          height: 46,
          decoration: BoxDecoration(
            color: AppColors.accent,
            borderRadius: BorderRadius.circular(12),
          ),
          child: const Icon(Icons.inventory_2_outlined,
              color: Colors.white, size: 24),
        ),
        const SizedBox(width: 12),
        Expanded(
          child: Column(
            crossAxisAlignment: CrossAxisAlignment.start,
            children: [
              const Text(
                '库位管家 StockLoc',
                style: TextStyle(
                    fontSize: 18,
                    fontWeight: FontWeight.w700,
                    color: AppColors.text),
              ),
              const SizedBox(height: 2),
              Text(
                subtitle,
                style: const TextStyle(fontSize: 12.5, color: AppColors.muted),
              ),
            ],
          ),
        ),
      ],
    );
  }
}

/// 发现到的一台电脑：名字 + `host:port` + 短 id，点一下就用它。
///
/// 同一网段可能有好几台电脑，列表必须让人分得清是哪一台 —— 名字、地址、
/// id 三样都显示；上次配对的那台多一个「上次配对」标记。
class ServerTile extends StatelessWidget {
  const ServerTile({
    super.key,
    required this.server,
    required this.onTap,
    this.highlight = false,
    this.note,
  });

  final DiscoveredServer server;
  final VoidCallback? onTap;

  /// 是不是上次配对的那台。
  final bool highlight;

  /// 第二行下面补一句（例如「这台不是上次那台，需要它的配对码」）。
  final String? note;

  @override
  Widget build(BuildContext context) {
    return Padding(
      padding: const EdgeInsets.only(bottom: 8),
      child: Material(
        color: highlight ? AppColors.accentSoft : AppColors.card,
        borderRadius: BorderRadius.circular(kRadiusSmall),
        child: InkWell(
          onTap: onTap,
          borderRadius: BorderRadius.circular(kRadiusSmall),
          child: Container(
            padding: const EdgeInsets.fromLTRB(10, 9, 10, 9),
            decoration: BoxDecoration(
              borderRadius: BorderRadius.circular(kRadiusSmall),
              border: Border.all(
                color: highlight ? AppColors.accentLine : AppColors.line,
              ),
            ),
            child: Row(
              children: [
                Icon(
                  Icons.computer_rounded,
                  size: 18,
                  color: highlight ? AppColors.accent : AppColors.muted,
                ),
                const SizedBox(width: 10),
                Expanded(
                  child: Column(
                    crossAxisAlignment: CrossAxisAlignment.start,
                    children: [
                      Text(
                        server.name,
                        maxLines: 1,
                        overflow: TextOverflow.ellipsis,
                        style: const TextStyle(
                          fontSize: 13.5,
                          fontWeight: FontWeight.w600,
                          color: AppColors.text,
                        ),
                      ),
                      const SizedBox(height: 2),
                      Text(
                        server.hostLabel,
                        maxLines: 1,
                        overflow: TextOverflow.ellipsis,
                        style: const TextStyle(
                          fontSize: 11.5,
                          color: AppColors.muted,
                          fontFamily: 'monospace',
                        ),
                      ),
                      if (note != null) ...[
                        const SizedBox(height: 3),
                        Text(
                          note!,
                          style: const TextStyle(
                              fontSize: 11, color: AppColors.warn),
                        ),
                      ],
                    ],
                  ),
                ),
                const SizedBox(width: 8),
                if (highlight)
                  const TagChip('上次配对')
                else
                  TagChip(server.shortId,
                      color: AppColors.muted,
                      background: AppColors.lineSoft),
              ],
            ),
          ),
        ),
      ),
    );
  }
}
