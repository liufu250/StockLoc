import 'package:flutter/material.dart';

import '../session.dart';
import '../theme.dart';
import '../widgets.dart';

/// 设置：服务器地址、连接状态、解除配对、版本（契约 §3.1 用 `/api/health` 探活）。
class SettingsPage extends StatefulWidget {
  const SettingsPage({super.key});

  @override
  State<SettingsPage> createState() => _SettingsPageState();
}

class _SettingsPageState extends State<SettingsPage> {
  bool _unpairing = false;

  String _time(DateTime? time) {
    if (time == null) return '';
    String two(int value) => value.toString().padLeft(2, '0');
    return '${two(time.hour)}:${two(time.minute)}:${two(time.second)}';
  }

  Future<void> _confirmUnpair() async {
    final app = AppScope.read(context);
    final messenger = ScaffoldMessenger.of(context);
    final confirmed = await showDialog<bool>(
      context: context,
      builder: (context) => AlertDialog(
        title: const Text('解除配对？', style: TextStyle(fontSize: 16)),
        content: const Text(
          '解除后这台手机要重新输入配对码才能用。电脑上的库存不受影响。',
          style: TextStyle(fontSize: 13.5, height: 1.5),
        ),
        actions: [
          TextButton(
            onPressed: () => Navigator.of(context).pop(false),
            child: const Text('取消'),
          ),
          TextButton(
            onPressed: () => Navigator.of(context).pop(true),
            style: TextButton.styleFrom(foregroundColor: AppColors.danger),
            child: const Text('解除配对'),
          ),
        ],
      ),
    );
    if (confirmed != true || !mounted) return;
    setState(() => _unpairing = true);
    final warning = await app.unpair();
    if (!mounted) return;
    setState(() => _unpairing = false);
    if (warning != null) {
      messenger.showSnackBar(SnackBar(content: Text(warning)));
    }
  }

  @override
  Widget build(BuildContext context) {
    final app = AppScope.of(context);
    final session = app.session;
    if (session == null) return const SizedBox.shrink();
    final health = app.serverInfo;

    final (statusText, statusColor) = switch (app.conn) {
      ConnState.online => (
          health == null
              ? '已连接'
              : '已连接 · ${health.app} ${health.appVersion}',
          AppColors.ok
        ),
      ConnState.checking => ('正在连接电脑…', AppColors.accent),
      ConnState.offline => ('连不上电脑', AppColors.warn),
      ConnState.unknown => ('还没检查', AppColors.muted),
    };

    return ListView(
      padding: const EdgeInsets.fromLTRB(14, 6, 14, 24),
      children: [
        SectionCard(
          title: '连接',
          trailing: ConnBadge(conn: app.conn),
          child: Column(
            crossAxisAlignment: CrossAxisAlignment.start,
            children: [
              Text(
                statusText,
                style: TextStyle(
                  fontSize: 13,
                  fontWeight: FontWeight.w600,
                  color: statusColor,
                ),
              ),
              if (app.conn == ConnState.offline && app.connError != null) ...[
                const SizedBox(height: 6),
                const Text(
                  '请依次确认：手机和电脑连的是同一个 Wi-Fi（不是访客网络）；'
                  '电脑上「设置 → 手机访问…」的开关还开着；电脑没有合盖或睡眠；'
                  '换过 Wi-Fi 的话重新填地址。',
                  style: TextStyle(
                      fontSize: 12, height: 1.5, color: AppColors.warn),
                ),
              ],
              const SizedBox(height: 6),
              KvRow(label: '服务器地址', value: session.baseUrl),
              if (health != null) ...[
                KvRow(
                  label: '接口版本',
                  value: 'api ${health.api} · schema ${health.schema}',
                ),
                KvRow(
                  label: '传输',
                  value: health.tls ? 'HTTPS' : '明文 HTTP',
                ),
                KvRow(label: '电脑时间', value: health.serverTime),
              ],
              if (app.lastChecked != null)
                KvRow(label: '上次检查', value: _time(app.lastChecked)),
              const SizedBox(height: 10),
              OutlinedButton(
                onPressed:
                    app.conn == ConnState.checking ? null : app.checkConnection,
                child: Text(app.conn == ConnState.checking ? '检查中…' : '重新检查'),
              ),
            ],
          ),
        ),
        const SizedBox(height: 10),
        SectionCard(
          title: '这台手机',
          child: Column(
            children: [
              KvRow(label: '设备名字', value: session.deviceName),
              KvRow(label: '设备 ID', value: session.tokenId, mono: true),
              KvRow(label: '配对时间', value: session.pairedAt),
              KvRow(label: '电脑', value: session.serverName),
            ],
          ),
        ),
        const SizedBox(height: 10),
        SectionCard(
          title: '关于',
          child: Column(
            children: [
              KvRow(label: 'App 版本', value: app.clientVersion),
              KvRow(label: '接口版本', value: 'api ${session.api}'),
              const Padding(
                padding: EdgeInsets.only(top: 6),
                child: Text(
                  '本期为只读查询版：搜索、盒子、库位图、格位详情。'
                  '修改数量/备注、拍照识图、焊接扣减都在后续版本。',
                  style: TextStyle(
                      fontSize: 12, height: 1.5, color: AppColors.muted),
                ),
              ),
            ],
          ),
        ),
        const SizedBox(height: 14),
        OutlinedButton(
          onPressed: _unpairing ? null : _confirmUnpair,
          style: OutlinedButton.styleFrom(
            foregroundColor: AppColors.danger,
            side: const BorderSide(color: AppColors.danger),
          ),
          child: Text(_unpairing ? '正在解除…' : '解除配对'),
        ),
        const SizedBox(height: 8),
        const Text(
          '解除后可在这台电脑的「手机访问」面板上重新配对；'
          '在电脑上吊销的设备也会在下次请求时回到配对页。',
          textAlign: TextAlign.center,
          style: TextStyle(fontSize: 11.5, color: AppColors.placeholder),
        ),
      ],
    );
  }
}
