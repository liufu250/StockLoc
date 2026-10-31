import 'dart:io';

import 'package:flutter/material.dart';
import 'package:flutter/services.dart';

import '../api.dart';
import '../install.dart';
import '../models.dart';
import '../session.dart';
import '../theme.dart';
import '../update.dart';
import '../widgets.dart';

/// 设置：服务器地址、连接状态、版本与更新（OTA）、解除配对。
/// 连接状态用 `/api/health` 探活（契约 §3.1）。
class SettingsPage extends StatefulWidget {
  const SettingsPage({super.key});

  @override
  State<SettingsPage> createState() => _SettingsPageState();
}

class _SettingsPageState extends State<SettingsPage> with WidgetsBindingObserver {
  bool _unpairing = false;

  /// OTA：检查/下载/安装的临时状态都留在这个页面上，离开再回来也不丢。
  bool _checking = false;
  bool _downloading = false;
  bool _installLaunched = false;
  AppRelease? _release;
  DownloadProgress? _progress;
  File? _apk;
  File? _waitingApk;
  String? _hint;
  String? _error;

  @override
  void initState() {
    super.initState();
    WidgetsBinding.instance.addObserver(this);
  }

  @override
  void dispose() {
    WidgetsBinding.instance.removeObserver(this);
    super.dispose();
  }

  /// 从系统安装器 / 授权页回来：先接着装（刚授权完），再看装没装上。
  @override
  void didChangeAppLifecycleState(AppLifecycleState state) {
    if (state != AppLifecycleState.resumed) return;
    final waiting = _waitingApk;
    if (waiting != null) {
      _waitingApk = null;
      _install(waiting);
      return;
    }
    if (!_installLaunched) return;
    _installLaunched = false;
    _afterInstallerReturn();
  }

  String _time(DateTime? time) {
    if (time == null) return '';
    String two(int value) => value.toString().padLeft(2, '0');
    return '${two(time.hour)}:${two(time.minute)}:${two(time.second)}';
  }

  Future<void> _checkUpdate() async {
    final app = AppScope.read(context);
    final api = app.api;
    if (api == null) return;
    setState(() {
      _checking = true;
      _error = null;
      _hint = null;
      _release = null;
      _apk = null;
    });
    try {
      final release = await api.latestAppRelease();
      if (!mounted) return;
      setState(() => _checking = false);
      if (!release.hasUpdateMeta) {
        setState(() => _hint = '电脑上还没有发布安装包。');
        return;
      }
      if (!release.isNewerThan(app.versionCode)) {
        setState(() => _hint = '已是最新版本（${release.versionName}）。');
        return;
      }
      setState(() => _release = release);
      if (await _confirmUpdate(release) && mounted) await _download(release);
    } on ApiException catch (error) {
      if (!mounted) return;
      setState(() {
        _checking = false;
        _error = friendlyError(error);
      });
    }
  }

  Future<bool> _confirmUpdate(AppRelease release) async {
    final confirmed = await showDialog<bool>(
      context: context,
      builder: (context) => AlertDialog(
        title: Text('有新版本 ${release.versionName}',
            style: const TextStyle(fontSize: 16)),
        content: SingleChildScrollView(
          child: Column(
            crossAxisAlignment: CrossAxisAlignment.start,
            mainAxisSize: MainAxisSize.min,
            children: [
              Text(
                '大小 ${release.sizeText} · 发布 ${release.publishedAt}',
                style: const TextStyle(fontSize: 12.5, color: AppColors.muted),
              ),
              const SizedBox(height: 8),
              Text(
                release.notes.trim().isEmpty
                    ? '（这次没有填写更新说明）'
                    : release.notes.trim(),
                style: const TextStyle(fontSize: 13, height: 1.5),
              ),
              const SizedBox(height: 10),
              const Text(
                '下载完会先校验文件，再交给系统安装器。',
                style: TextStyle(fontSize: 12, color: AppColors.placeholder),
              ),
            ],
          ),
        ),
        actions: [
          TextButton(
            onPressed: () => Navigator.of(context).pop(false),
            child: const Text('稍后'),
          ),
          TextButton(
            onPressed: () => Navigator.of(context).pop(true),
            child: const Text('下载并安装'),
          ),
        ],
      ),
    );
    return confirmed == true;
  }

  Future<void> _download(AppRelease release) async {
    final api = AppScope.read(context).api;
    if (api == null) return;
    setState(() {
      _downloading = true;
      _error = null;
      _hint = null;
      _progress = null;
    });
    try {
      final apk = await ApkDownloader(api).download(
        release,
        onProgress: (progress) {
          if (mounted) setState(() => _progress = progress);
        },
      );
      if (!mounted) return;
      setState(() {
        _downloading = false;
        _apk = apk;
      });
      await _install(apk);
    } on ApiException catch (error) {
      if (!mounted) return;
      setState(() {
        _downloading = false;
        _error = friendlyError(error);
      });
    } on UpdateException catch (error) {
      if (!mounted) return;
      setState(() {
        _downloading = false;
        _error = error.message;
      });
    }
  }

  /// 装之前先确认「安装未知应用」开着；没开就跳系统设置，回来后接着装。
  Future<void> _install(File apk) async {
    setState(() {
      _error = null;
      _hint = null;
    });
    final installer = ApkInstaller();
    final allowed = await installer.canInstallPackages();
    if (!mounted) return;
    if (!allowed) {
      _waitingApk = apk;
      setState(() => _hint = '请在打开的设置页里打开「允许安装未知应用」，返回后会自动继续安装。');
      try {
        await installer.openInstallSettings();
      } on PlatformException {
        if (!mounted) return;
        setState(() => _error = '打不开系统设置页。请自己到「设置 → 应用 → 库位管家 → '
            '安装未知应用」打开开关，再回来点「安装更新」。');
      }
      return;
    }
    try {
      await installer.install(apk);
      _installLaunched = true;
    } on UpdateException catch (error) {
      if (!mounted) return;
      setState(() => _error = error.message);
    }
  }

  /// 能回到这里，说明这次没装成（装成了 App 进程会被替换）。
  void _afterInstallerReturn() {
    if (!mounted) return;
    final app = AppScope.read(context);
    setState(() => _hint = '还没装上？本机仍是 ${app.versionName}。'
        '如果系统提示「应用未安装」，多半是新包和手机上的旧版本签名不一样：'
        '请先卸载旧版本再安装（卸载会清掉配对信息，装好后需要重新配对）。');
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

  /// 主按钮：检查更新 → 下载并安装 → 安装更新。
  String get _updateLabel {
    if (_downloading) return '下载中…';
    if (_apk != null) return '安装更新';
    if (_release != null) return '下载并安装';
    return _checking ? '检查中…' : '检查更新';
  }

  VoidCallback? get _updateAction {
    if (_downloading || _checking) return null;
    if (_apk != null) return () => _install(_apk!);
    if (_release != null) return () => _download(_release!);
    return _checkUpdate;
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
                  '换过 Wi-Fi 的话点「重新检查」——同一台电脑换了 IP，'
                  'App 会用 mDNS 自己把它找回来。',
                  style: TextStyle(
                      fontSize: 12, height: 1.5, color: AppColors.warn),
                ),
              ],
              const SizedBox(height: 6),
              KvRow(label: '服务器地址', value: session.baseUrl),
              KvRow(
                label: '电脑 ID',
                value: session.serverId.isEmpty
                    ? '（旧版本配对，连上后自动补齐）'
                    : session.serverId,
                mono: session.serverId.isNotEmpty,
              ),
              if (app.recoveredOrigin != null)
                KvRow(label: '自动找回', value: app.recoveredOrigin!),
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
          title: '版本与更新',
          trailing: _downloading
              ? const Text(
                  '下载中',
                  style: TextStyle(fontSize: 12, color: AppColors.accent),
                )
              : null,
          child: Column(
            crossAxisAlignment: CrossAxisAlignment.start,
            children: [
              KvRow(
                label: '当前版本',
                value: '${app.versionName}（${app.versionCode}）',
              ),
              if (_release != null) ...[
                KvRow(
                  label: '新版本',
                  value: '${_release!.versionName}'
                      '（${_release!.versionCode}）· ${_release!.sizeText}',
                ),
                if (_release!.notes.trim().isNotEmpty)
                  Padding(
                    padding: const EdgeInsets.only(top: 4, bottom: 2),
                    child: Text(
                      _release!.notes.trim(),
                      style: const TextStyle(
                          fontSize: 12.5, height: 1.5, color: AppColors.text),
                    ),
                  ),
              ],
              if (_downloading) ...[
                const SizedBox(height: 10),
                ClipRRect(
                  borderRadius: BorderRadius.circular(3),
                  child: LinearProgressIndicator(
                    value: _progress?.fraction,
                    minHeight: 6,
                    backgroundColor: AppColors.lineSoft,
                  ),
                ),
                const SizedBox(height: 6),
                Text(
                  _progress?.text ?? '准备下载…',
                  style: const TextStyle(fontSize: 12, color: AppColors.muted),
                ),
              ],
              if (_hint != null) ...[
                const SizedBox(height: 8),
                Text(
                  _hint!,
                  style: const TextStyle(
                      fontSize: 12, height: 1.5, color: AppColors.muted),
                ),
              ],
              if (_error != null) ...[
                const SizedBox(height: 8),
                Text(
                  _error!,
                  style: const TextStyle(
                      fontSize: 12, height: 1.5, color: AppColors.danger),
                ),
              ],
              const SizedBox(height: 12),
              FilledButton(
                onPressed: _updateAction,
                child: Text(_updateLabel),
              ),
              if (_release != null && !_downloading)
                Padding(
                  padding: const EdgeInsets.only(top: 4),
                  child: TextButton(
                    onPressed: _checkUpdate,
                    child: const Text('重新检查'),
                  ),
                ),
            ],
          ),
        ),
        const SizedBox(height: 10),
        SectionCard(
          title: '关于',
          child: Column(
            children: [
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
