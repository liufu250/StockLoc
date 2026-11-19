import 'dart:io' show Platform;

import 'package:flutter/material.dart';
import 'package:flutter/services.dart';
import 'package:http/http.dart' as http;

import '../api.dart';
import '../ai/ai_client.dart';
import '../cloud/cloud_session.dart';
import '../cloud/config.dart';
import '../data/sync_engine.dart';
import '../install.dart';
import '../models.dart';
import '../online_update.dart';
import '../session.dart';
import '../theme.dart';
import '../update.dart';
import '../update_store.dart';
import '../widgets.dart';
import 'ai_settings_page.dart';
import 'login_page.dart';

/// 安装流程的状态机：没有在装 / 等用户在系统设置里授权 / 已拉起安装器。
enum _InstallStage { none, awaitingPermission, launched }

/// 设置：服务器地址、连接状态、版本与更新（OTA）、解除配对。
/// 连接状态用 `/api/health` 探活（契约 §3.1）。
class SettingsPage extends StatefulWidget {
  const SettingsPage({super.key, this.store});

  /// 测试用：替换待安装包的存取（默认落在 ApplicationSupport/updates）。
  final PendingUpdateStore? store;

  @override
  State<SettingsPage> createState() => _SettingsPageState();
}

class _SettingsPageState extends State<SettingsPage>
    with WidgetsBindingObserver {
  bool _unpairing = false;
  bool _statsStarted = false;
  Map<String, int>? _stats;
  AppState? _app;
  int _seenVersion = -1;

  /// 3D 画质（`devicePixelRatio` 上限）：1.5 流畅 / 2.0 标准 / 3.0 高清（设备原生）。
  double _quality = 2.0;
  static const String _qualityKey = 'weld.quality';

  /// OTA：检查/下载/安装的临时状态都留在这个页面上，离开再回来也不丢。
  bool _checking = false;
  bool _downloading = false;
  bool _installing = false;
  AppRelease? _release;
  DownloadProgress? _progress;
  PendingApk? _pending;

  /// 安装状态机：只有真的离开过 App，返回时才按这个状态继续。
  _InstallStage _stage = _InstallStage.none;
  bool _leftApp = false;
  String? _hint;
  String? _error;

  late final PendingUpdateStore _store;

  /// AI 识图接口（拍照识图用）：只显示状态，编辑在单独一页。
  AiSettings? _ai;
  bool _aiLoaded = false;
  static const AiSettingsStore _aiStore = AiSettingsStore();

  @override
  void initState() {
    super.initState();
    _store = widget.store ?? PendingUpdateStore();
    WidgetsBinding.instance.addObserver(this);
    _restorePending();
  }

  @override
  void dispose() {
    _app?.removeListener(_onAppChanged);
    WidgetsBinding.instance.removeObserver(this);
    super.dispose();
  }

  @override
  void didChangeDependencies() {
    super.didChangeDependencies();
    if (_statsStarted) return;
    _statsStarted = true;
    _app = AppScope.read(context);
    _app!.addListener(_onAppChanged);
    _refreshStats();
    _loadQuality();
    _loadAi();
  }

  Future<void> _loadAi() async {
    final settings = await _aiStore.load();
    if (!mounted) return;
    setState(() {
      _ai = settings;
      _aiLoaded = true;
    });
  }

  Future<void> _openAiSettings() async {
    await Navigator.of(context)
        .push(MaterialPageRoute<void>(builder: (_) => const AiSettingsPage()));
    await _loadAi();
  }

  void _onAppChanged() {
    if (_app!.dataVersion == _seenVersion) return;
    _seenVersion = _app!.dataVersion;
    _refreshStats();
  }

  Future<void> _loadQuality() async {
    final raw = await _app?.database?.metaValue(_qualityKey);
    final value = double.tryParse((raw ?? '').trim());
    if (value == null || !mounted) return;
    setState(() => _quality = value);
  }

  /// 存进 meta，然后通知一次本地变更：焊接页收到后会按新画质重载 3D。
  Future<void> _setQuality(double value) async {
    if (value == _quality) return;
    setState(() => _quality = value);
    await _app?.database?.setMetaValue(_qualityKey, value.toStringAsFixed(1));
    _app?.notifyLocalChange();
  }

  Future<void> _refreshStats() async {
    final db = AppScope.read(context).database;
    if (db == null) return;
    try {
      final stats = await db.stats();
      if (mounted) setState(() => _stats = stats);
    } catch (_) {
      // 统计失败不影响设置页其它功能
    }
  }

  /// App 启动时先看本地有没有下好的包：有就直接显示「安装更新」，不再下载。
  Future<void> _restorePending() async {
    // iOS 不允许 App 自己装包（没有 OTA 通道），这一整块只在 Android 生效。
    if (Platform.isIOS) return;
    final result = await _store.load();
    if (!mounted) return;
    final apk = result.apk;
    if (apk == null) {
      if (result.issue != null) setState(() => _error = result.issue);
      return;
    }
    final app = AppScope.read(context);
    if (apk.record.versionCode <= app.versionCode) {
      // 这一版已经装上了，只是记录没来得及清
      await _store.discard(apk.record);
      return;
    }
    setState(() {
      _pending = apk;
      _hint =
          '安装包已经下载好了（${apk.record.versionName}），'
          '点「安装更新」直接安装，不用重新下载。';
    });
  }

  /// 从系统安装器 / 授权页回来：先接着装（刚授权完），再看装没装上。
  @override
  void didChangeAppLifecycleState(AppLifecycleState state) {
    if (state != AppLifecycleState.resumed) {
      // 有的机型 startActivity 之后会立刻发一次 resumed，没真的离开过就忽略。
      if (_stage != _InstallStage.none) _leftApp = true;
      return;
    }
    if (!_leftApp) return;
    _leftApp = false;
    final stage = _stage;
    _stage = _InstallStage.none;
    switch (stage) {
      case _InstallStage.awaitingPermission:
        // 从「允许安装未知应用」设置页回来：授权了就接着装。
        final apk = _pending;
        if (apk != null) _install(apk, fromResume: true);
        break;
      case _InstallStage.launched:
        _afterInstallerReturn();
        break;
      case _InstallStage.none:
        break;
    }
  }

  String _time(DateTime? time) {
    if (time == null) return '';
    String two(int value) => value.toString().padLeft(2, '0');
    return '${two(time.hour)}:${two(time.minute)}:${two(time.second)}';
  }

  /// 查更新：先问电脑（局域网快），再读公网统一清单，谁新用谁。
  ///
  /// 两路都失败才报错；只有一路失败就把另一路的结果用上——手机在外面
  /// 连不上电脑时，靠公网清单也能升级。
  Future<void> _checkUpdate() async {
    final app = AppScope.read(context);
    final api = app.api;
    setState(() {
      _checking = true;
      _error = null;
      _hint = null;
    });

    AppRelease? lan;
    String? lanIssue;
    if (api != null) {
      try {
        lan = await api.latestAppRelease();
      } on ApiException catch (error) {
        lanIssue = friendlyError(error);
      }
    }

    AppRelease? online;
    String? onlineIssue;
    try {
      online = await fetchOnlineAndroidRelease();
    } on UpdateException catch (error) {
      onlineIssue = error.message;
    }

    if (!mounted) return;
    setState(() => _checking = false);
    final release = pickNewerRelease(lan, online);
    if (release == null) {
      setState(() {
        // 电脑那边没发布安装包不算错误，只是还没发包
        if (lan != null && !lan.hasUpdateMeta && onlineIssue == null) {
          _hint = '电脑上还没有发布安装包。';
        } else if (lanIssue != null && onlineIssue != null) {
          _error = '$lanIssue\n$onlineIssue';
        } else if (onlineIssue != null) {
          _error = onlineIssue;
        } else {
          _hint = '还没发布新版本。';
        }
      });
      return;
    }
    if (!release.hasUpdateMeta) {
      setState(() => _hint = '电脑上还没有发布安装包。');
      return;
    }
    if (!release.isNewerThan(app.versionCode)) {
      await _discardInstalledPending(app.versionCode);
      if (!mounted) return;
      setState(() => _hint = '已是最新版本（${release.versionName}）。');
      return;
    }
    setState(() => _release = release);
    // 本地已经下过同一个包（sha256 对得上）就直接复用，不再下载。
    if (await _reusePending(release) && mounted) return;
    if (await _confirmUpdate(release) && mounted) await _download(release);
  }

  /// 已经装上这一版时，把过期的待安装记录清掉。
  Future<void> _discardInstalledPending(int versionCode) async {
    final pending = _pending;
    if (pending != null && pending.record.versionCode <= versionCode) {
      await _store.discard(pending.record);
      if (mounted) setState(() => _pending = null);
    }
  }

  /// 本地包和电脑上最新发布的是同一个 → 直接给「安装更新」。返回是否命中。
  Future<bool> _reusePending(AppRelease release) async {
    final found = await findReusableApk(_store, release);
    if (!mounted) return false;
    final apk = found.apk;
    if (apk == null) {
      setState(() {
        _pending = null;
        if (found.issue != null) _error = found.issue;
      });
      return false;
    }
    setState(() {
      _pending = apk;
      _error = null;
      _hint = '安装包已经下载好了，点下面的「安装更新」直接装，不用重新下载。';
    });
    return true;
  }

  Future<bool> _confirmUpdate(AppRelease release) async {
    final confirmed = await showDialog<bool>(
      context: context,
      builder: (context) => AlertDialog(
        title: Text(
          '有新版本 ${release.versionName}',
          style: const TextStyle(fontSize: 16),
        ),
        content: SingleChildScrollView(
          child: Column(
            crossAxisAlignment: CrossAxisAlignment.start,
            mainAxisSize: MainAxisSize.min,
            children: [
              Text(
                '大小 ${release.sizeText} · 发布 ${release.publishedAt}',
                style: TextStyle(fontSize: 12.5, color: AppColors.muted),
              ),
              const SizedBox(height: 8),
              Text(
                release.notes.trim().isEmpty
                    ? '（这次没有填写更新说明）'
                    : release.notes.trim(),
                style: const TextStyle(fontSize: 13, height: 1.5),
              ),
              const SizedBox(height: 10),
              Text(
                '下载完会先校验文件，再自动打开系统安装器。',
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
    // 公网清单给的是绝对 https 地址：单独开一个 http.Client，不带配对 token。
    final online = release.downloadUrl.startsWith('https://') ||
        release.downloadUrl.startsWith('http://');
    if (!online && api == null) {
      setState(() => _error = '没有连上电脑，无法下载安装包。');
      return;
    }
    setState(() {
      _downloading = true;
      _error = null;
      _hint = null;
      _progress = null;
    });
    final client = online ? http.Client() : null;
    try {
      final downloader = client == null
          ? ApkDownloader(api)
          : ApkDownloader(api, opener: httpDownloadOpener(client));
      // 进度回调在下载器里已经按 200ms / 1MB 节流，不会每个分片都重建整页。
      final apk = await downloader.download(
        release,
        onProgress: (progress) {
          if (mounted) setState(() => _progress = progress);
        },
      );
      final sha = release.sha256.trim().isNotEmpty
          ? release.sha256.trim().toLowerCase()
          : await sha256OfFile(apk);
      final record = PendingUpdate(
        versionCode: release.versionCode,
        versionName: release.versionName,
        path: apk.path,
        size: apk.lengthSync(),
        sha256: sha,
        downloadedAt: DateTime.now().toIso8601String(),
      );
      // 先落盘记录，再拉起安装器：就算安装器把进程换掉，重进也知道包在哪。
      await _store.write(record);
      if (!mounted) return;
      setState(() {
        _downloading = false;
        _progress = null;
        _pending = PendingApk(record, apk);
        _hint = '下载完成，正在打开系统安装器…';
      });
      await _install(_pending!);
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
    } catch (error) {
      if (!mounted) return;
      setState(() {
        _downloading = false;
        _error = '下载失败（$error）。';
      });
    } finally {
      client?.close();
    }
  }

  /// 装之前先复核文件、再确认「安装未知应用」开着；没开就跳系统设置，回来后接着装。
  Future<void> _install(PendingApk apk, {bool fromResume = false}) async {
    if (_installing || _downloading) return;
    setState(() {
      _installing = true;
      _error = null;
      _hint = null;
    });
    if (!apk.file.existsSync()) {
      await _dropPending(apk, '安装包没了（可能被系统清理了），请重新下载。');
      return;
    }
    try {
      await verifyApkSha256(apk.file, apk.record.sha256);
    } on UpdateException catch (error) {
      await _dropPending(apk, error.message);
      return;
    }

    final installer = ApkInstaller();
    final bool allowed;
    try {
      allowed = await installer.canInstallPackages();
    } on PlatformException catch (error) {
      if (!mounted) return;
      setState(() {
        _installing = false;
        _error =
            '问不到「安装未知应用」权限（${error.message}）。'
            '请到系统设置 → 应用 → 库位管家 → 安装未知应用里打开开关，再点「安装更新」。';
      });
      return;
    }
    if (!mounted) return;
    if (!allowed) {
      _stage = _InstallStage.awaitingPermission;
      _leftApp = false;
      setState(() {
        _installing = false;
        _hint = fromResume
            ? '还没有打开「允许安装未知应用」。点「安装更新」会再带你过去，打开开关后返回即可。'
            : '请在打开的设置页里打开「允许安装未知应用」，返回后会自动继续安装。';
      });
      if (fromResume) return;
      try {
        await installer.openInstallSettings();
      } on PlatformException {
        if (!mounted) return;
        _stage = _InstallStage.none;
        setState(() {
          _error =
              '打不开系统设置页。请自己到「设置 → 应用 → 库位管家 → 安装未知应用」'
              '打开开关，再回来点「安装更新」。';
        });
      }
      return;
    }

    try {
      await installer.install(apk.file);
      if (!mounted) return;
      setState(() {
        _installing = false;
        _stage = _InstallStage.launched;
        _leftApp = false;
        _hint = '已打开系统安装器，按提示完成安装；装好后 App 会自动重启。';
      });
    } on UpdateException catch (error) {
      if (!apk.file.existsSync()) {
        await _dropPending(apk, '安装包没了（可能被系统清理了），请重新下载。');
        return;
      }
      if (!mounted) return;
      setState(() {
        _installing = false;
        _error = error.message;
      });
    } catch (error) {
      if (!mounted) return;
      setState(() {
        _installing = false;
        _stage = _InstallStage.none;
        _error = '打不开系统安装器（$error）。安装包还在，可以再点「安装更新」。';
      });
    }
  }

  Future<void> _dropPending(PendingApk apk, String message) async {
    await _store.discard(apk.record);
    if (!mounted) return;
    setState(() {
      _pending = null;
      _installing = false;
      _stage = _InstallStage.none;
      _leftApp = false;
      _error = message;
    });
  }

  /// 能回到这里，说明这次没装成（装成了 App 进程会被替换）。
  void _afterInstallerReturn() {
    if (!mounted) return;
    final app = AppScope.read(context);
    final target = _release?.versionCode ?? _pending?.record.versionCode ?? 0;
    if (target > 0 && app.versionCode >= target) {
      final pending = _pending;
      if (pending != null) _store.discard(pending.record);
      setState(() {
        _pending = null;
        _hint = '已经更新到 ${app.versionName}。';
      });
      return;
    }
    setState(
      () => _error =
          '安装没有完成（可能被系统拦截或签名不一致）。'
          '本机仍是 ${app.versionName}，安装包还在，可以再点「安装更新」重试；'
          '如果系统提示「应用未安装」，多半是新旧版本签名不一致，'
          '需要先卸载旧版本（会清掉配对信息）。',
    );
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

  Future<void> _openLogin() async {
    await Navigator.of(context).push<void>(
      MaterialPageRoute(builder: (_) => const LoginPage(fromSettings: true)),
    );
  }

  Future<void> _confirmDavLogout() async {
    final app = AppScope.read(context);
    final confirmed = await showDialog<bool>(
      context: context,
      builder: (context) => AlertDialog(
        title: const Text('退出坚果云账号？', style: TextStyle(fontSize: 16)),
        content: const Text(
          '退出后要重新填应用密码才能同步。本机库存和还没同步的改动都会保留。',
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
            child: const Text('退出登录'),
          ),
        ],
      ),
    );
    if (confirmed != true || !mounted) return;
    await app.davLogout();
  }

  /// 主按钮：检查更新 → 下载并安装 → 安装更新（已下载时始终保留这个兜底按钮）。
  String get _updateLabel {
    if (_downloading) return '下载中…';
    if (_installing) return '准备安装…';
    if (_pending != null) return '安装更新（${_pending!.record.versionName}）';
    if (_release != null) return '下载并安装 ${_release!.versionName}';
    return _checking ? '检查中…' : '检查更新';
  }

  VoidCallback? get _updateAction {
    if (_downloading || _checking || _installing) return null;
    if (_pending != null) return () => _install(_pending!);
    if (_release != null) return () => _download(_release!);
    return _checkUpdate;
  }

  Future<void> _confirmFullSync(AppState app) async {
    final cloud = app.mode == SyncMode.cloud;
    final ok = await showDialog<bool>(
      context: context,
      builder: (context) => AlertDialog(
        title: const Text('重新同步全部数据？', style: TextStyle(fontSize: 16)),
        content: Text(
          cloud
              ? '会从坚果云重新拉一份全量库存覆盖本机缓存；'
                    '本机还没同步的修改（发件箱）会保留，并在之后按顺序重发。'
              : '会从电脑重新拉一份全量库存覆盖本机缓存；'
                    '本机还没同步的修改（发件箱）会保留，并在之后按顺序重发。',
          style: const TextStyle(fontSize: 13.5, height: 1.5),
        ),
        actions: [
          TextButton(
            onPressed: () => Navigator.of(context).pop(false),
            child: const Text('取消'),
          ),
          TextButton(
            onPressed: () => Navigator.of(context).pop(true),
            child: const Text('重新同步'),
          ),
        ],
      ),
    );
    if (ok != true || !mounted) return;
    await app.syncNow(full: true);
    await _refreshStats();
  }

  Widget _syncCard(AppState app) {
    final sync = app.sync;
    if (app.mode == SyncMode.local) {
      return SectionCard(
        title: '同步',
        child: Column(
          crossAxisAlignment: CrossAxisAlignment.start,
          children: [
            const Text(
              '本机模式：数据只存在这台手机上，不联网、不登录账号。',
              style: TextStyle(
                fontSize: 13,
                height: 1.55,
                fontWeight: FontWeight.w600,
              ),
            ),
            const SizedBox(height: 6),
            Text(
              '查、改、扫码、蓝牙打印都能用；以后想同步时点下面的按钮登录坚果云，'
              '本机库存会保留。',
              style: TextStyle(
                fontSize: 11.5,
                height: 1.5,
                color: AppColors.placeholder,
              ),
            ),
            const SizedBox(height: 10),
            FilledButton.tonalIcon(
              onPressed: _openLogin,
              icon: const Icon(Icons.cloud_outlined, size: 18),
              label: const Text('登录并同步'),
            ),
          ],
        ),
      );
    }
    final (text, color) = switch (sync?.phase) {
      SyncPhase.syncing => ('正在同步…', AppColors.accent),
      SyncPhase.online => (
        app.mode == SyncMode.cloud ? '已连上坚果云，自动同步' : '在线，已和电脑同步',
        AppColors.ok,
      ),
      SyncPhase.offline => (
        app.mode == SyncMode.cloud ? '未连上坚果云，改动先存在本机' : '离线，数据在本机可用',
        AppColors.warn,
      ),
      _ => ('等待第一次同步', AppColors.muted),
    };
    final stats = _stats;
    return SectionCard(
      title: '本地数据与同步',
      trailing: sync == null
          ? null
          : Text(
              sync.pendingCount > 0
                  ? '${sync.pendingCount} 条待同步'
                  : (sync.conflictCount > 0
                        ? '${sync.conflictCount} 条冲突'
                        : '已同步'),
              style: TextStyle(
                fontSize: 11.5,
                fontWeight: FontWeight.w600,
                color: sync.conflictCount > 0
                    ? AppColors.warn
                    : AppColors.muted,
              ),
            ),
      child: Column(
        crossAxisAlignment: CrossAxisAlignment.start,
        children: [
          Text(
            text,
            style: TextStyle(
              fontSize: 13,
              fontWeight: FontWeight.w600,
              color: color,
            ),
          ),
          const SizedBox(height: 4),
          KvRow(
            label: '最后同步',
            value: sync?.lastSyncAt == null ? '' : _time(sync!.lastSyncAt),
          ),
          KvRow(label: '待同步', value: '${sync?.pendingCount ?? 0} 条'),
          KvRow(label: '冲突', value: '${sync?.conflictCount ?? 0} 条'),
          if (stats != null) ...[
            KvRow(
              label: '本机库存',
              value: '${stats['boxes']} 个盒子 · ${stats['slots']} 个有料格位',
            ),
            KvRow(
              label: '料号 / 待入库',
              value: '${stats['parts']} / ${stats['pending']}',
            ),
          ],
          if (sync?.lastError != null && sync!.lastError!.isNotEmpty) ...[
            const SizedBox(height: 6),
            Text(
              sync.lastError!,
              style: TextStyle(
                fontSize: 12,
                height: 1.5,
                color: AppColors.warn,
              ),
            ),
          ],
          const SizedBox(height: 10),
          Wrap(
            spacing: 8,
            runSpacing: 6,
            children: [
              FilledButton.tonalIcon(
                onPressed: sync == null || sync.busy
                    ? null
                    : () async {
                        await app.syncNow();
                        await _refreshStats();
                      },
                icon: const Icon(Icons.sync_rounded, size: 18),
                label: Text(sync?.busy == true ? '同步中…' : '立即同步'),
              ),
              OutlinedButton(
                onPressed: sync == null || sync.busy
                    ? null
                    : () => _confirmFullSync(app),
                child: const Text('重新同步全部'),
              ),
              if (app.mode == SyncMode.cloud && app.cloud != null)
                TextButton(
                  onPressed: _confirmDavLogout,
                  style: TextButton.styleFrom(
                    foregroundColor: AppColors.danger,
                  ),
                  child: const Text('退出登录'),
                ),
            ],
          ),
          const SizedBox(height: 6),
          Text(
            app.mode == SyncMode.cloud
                ? '坚果云连不上也能查、能改；改动用发件箱存在本机，连上后自动按顺序同步。'
                : '电脑不在线也能查、能改；改动用发件箱存在本机，连上电脑后自动按顺序同步。',
            style: TextStyle(
              fontSize: 11.5,
              height: 1.45,
              color: AppColors.placeholder,
            ),
          ),
        ],
      ),
    );
  }

  @override
  Widget build(BuildContext context) {
    final app = AppScope.of(context);
    final session = app.session;
    final health = app.serverInfo;
    final cloud = app.cloud;

    final (statusText, statusColor) = switch (app.mode) {
      SyncMode.local => ('本机模式：不联网，数据只在这台手机上', AppColors.muted),
      SyncMode.cloud => switch (app.sync?.phase) {
        SyncPhase.online => ('已连上坚果云', AppColors.ok),
        SyncPhase.syncing => ('正在同步…', AppColors.accent),
        SyncPhase.offline => ('未连上坚果云', AppColors.warn),
        _ => ('还没同步过', AppColors.muted),
      },
      _ => switch (app.conn) {
        ConnState.online => (
          health == null ? '已连接' : '已连接 · ${health.app} ${health.appVersion}',
          AppColors.ok,
        ),
        ConnState.checking => ('正在连接电脑…', AppColors.accent),
        ConnState.offline => ('连不上电脑', AppColors.warn),
        ConnState.unknown => ('还没检查', AppColors.muted),
      },
    };

    return ListView(
      padding: const EdgeInsets.fromLTRB(14, 6, 14, 24),
      children: [
        SectionCard(
          title: app.mode == SyncMode.lan ? '连接' : '同步账号',
          trailing: app.mode == SyncMode.local
              ? null
              : (app.mode == SyncMode.cloud
                    ? ConnBadge(
                        conn: app.conn,
                        textStyle: TextStyle(
                          fontSize: 12,
                          color: statusColor,
                          fontWeight: FontWeight.w600,
                        ),
                      )
                    : ConnBadge(conn: app.conn)),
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
              if (app.mode == SyncMode.cloud) ...[
                const SizedBox(height: 6),
                const KvRow(label: '同步服务', value: kDavServiceLabel),
                KvRow(label: '账号', value: cloud?.username ?? ''),
                KvRow(label: '库标识', value: cloud?.library ?? ''),
                KvRow(
                  label: '应用密码',
                  value: cloud?.password.isNotEmpty == true
                      ? '••••••••（存在系统安全存储里）'
                      : '',
                ),
                if (app.mode == SyncMode.cloud &&
                    app.sync?.lastError != null &&
                    app.sync!.lastError!.isNotEmpty) ...[
                  const SizedBox(height: 6),
                  Text(
                    app.sync!.lastError!,
                    style: TextStyle(
                      fontSize: 12,
                      height: 1.5,
                      color: AppColors.warn,
                    ),
                  ),
                ],
                if (app.lastChecked != null)
                  KvRow(label: '上次检查', value: _time(app.lastChecked)),
                const SizedBox(height: 10),
                Wrap(
                  spacing: 8,
                  runSpacing: 6,
                  children: [
                    OutlinedButton(
                      onPressed: app.conn == ConnState.checking
                          ? null
                          : app.checkConnection,
                      child: Text(
                        app.conn == ConnState.checking ? '检查中…' : '重新检查',
                      ),
                    ),
                    TextButton(
                      onPressed: _confirmDavLogout,
                      style: TextButton.styleFrom(
                        foregroundColor: AppColors.danger,
                      ),
                      child: const Text('退出登录'),
                    ),
                  ],
                ),
              ] else if (app.mode == SyncMode.local) ...[
                const SizedBox(height: 6),
                Text(
                  '不登录账号、不访问网络。本地库、扫码和蓝牙打印都照常可用；'
                  '想同步时点「登录并同步」。',
                  style: TextStyle(
                    fontSize: 12,
                    height: 1.5,
                    color: AppColors.placeholder,
                  ),
                ),
                const SizedBox(height: 10),
                FilledButton.tonalIcon(
                  onPressed: _openLogin,
                  icon: const Icon(Icons.cloud_outlined, size: 18),
                  label: const Text('登录并同步'),
                ),
              ] else if (session != null) ...[
                if (app.conn == ConnState.offline && app.connError != null) ...[
                  const SizedBox(height: 6),
                  Text(
                    '请依次确认：手机和电脑连的是同一个 Wi-Fi（不是访客网络）；'
                    '电脑上「设置 → 手机访问…」的开关还开着；电脑没有合盖或睡眠；'
                    '换过 Wi-Fi 的话点「重新检查」——同一台电脑换了 IP，'
                    'App 会用 mDNS 自己把它找回来。',
                    style: TextStyle(
                      fontSize: 12,
                      height: 1.5,
                      color: AppColors.warn,
                    ),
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
                  KvRow(label: '传输', value: health.tls ? 'HTTPS' : '明文 HTTP'),
                  KvRow(label: '电脑时间', value: health.serverTime),
                ],
                if (app.lastChecked != null)
                  KvRow(label: '上次检查', value: _time(app.lastChecked)),
                const SizedBox(height: 10),
                OutlinedButton(
                  onPressed: app.conn == ConnState.checking
                      ? null
                      : app.checkConnection,
                  child: Text(app.conn == ConnState.checking ? '检查中…' : '重新检查'),
                ),
              ] else ...[
                const SizedBox(height: 8),
                Text(
                  '还没有登录。点下面的按钮用坚果云账号登录，或者只在手机上使用。',
                  style: TextStyle(
                    fontSize: 12,
                    height: 1.5,
                    color: AppColors.placeholder,
                  ),
                ),
                const SizedBox(height: 10),
                FilledButton.tonalIcon(
                  onPressed: _openLogin,
                  icon: const Icon(Icons.login_rounded, size: 18),
                  label: const Text('登录并同步'),
                ),
              ],
            ],
          ),
        ),
        if (session != null) ...[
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
        ],
        const SizedBox(height: 10),
        SectionCard(
          title: 'AI 识图',
          trailing: _aiLoaded
              ? Text(
                  (_ai?.configured ?? false) ? '已配置' : '未配置',
                  style: TextStyle(
                    fontSize: 12,
                    fontWeight: FontWeight.w600,
                    color: (_ai?.configured ?? false)
                        ? AppColors.ok
                        : AppColors.placeholder,
                  ),
                )
              : null,
          child: Column(
            crossAxisAlignment: CrossAxisAlignment.start,
            children: [
              Text(
                '拍照识图入库、拍照入待入库、拍照重排都用这个接口；'
                '识别在手机上进行，没连电脑也能用。',
                style: TextStyle(fontSize: 12, color: AppColors.muted),
              ),
              if ((_ai?.configured ?? false)) ...[
                const SizedBox(height: 6),
                KvRow(label: '接口地址', value: _ai!.baseUrl, mono: true),
                KvRow(label: '模型', value: _ai!.model, mono: true),
                KvRow(
                  label: 'API Key',
                  value: _ai!.apiKey.trim().isEmpty
                      ? '（不填，接口不需要 Key）'
                      : _ai!.maskedKey,
                  mono: _ai!.apiKey.trim().isNotEmpty,
                ),
              ] else ...[
                const SizedBox(height: 6),
                Text(
                  '还没有配置。填上 OpenAI 兼容的接口地址、视觉模型和 API Key 就能拍。',
                  style: TextStyle(
                    fontSize: 12,
                    height: 1.5,
                    color: AppColors.placeholder,
                  ),
                ),
              ],
              const SizedBox(height: 10),
              FilledButton.tonalIcon(
                onPressed: _openAiSettings,
                icon: const Icon(Icons.tune_rounded, size: 18),
                label: Text(
                  (_ai?.configured ?? false) ? '修改 AI 接口' : '设置 AI 接口',
                ),
              ),
            ],
          ),
        ),
        const SizedBox(height: 10),
        SectionCard(
          title: '焊接 3D 画质',
          child: Column(
            children: [
              Text(
                '越高越清晰、越耗电：按 CSS 尺寸 × 画质上限渲染 3D 画布。'
                '老机器发热或掉电快就降到「流畅」。',
                style: TextStyle(fontSize: 12, color: AppColors.muted),
              ),
              const SizedBox(height: 6),
              for (final option in const [
                (1.5, '流畅', '最省电，老机器用'),
                (2.0, '标准', '默认，省电与清晰折中'),
                (3.0, '高清', '最清晰，发热也最大'),
              ])
                // SectionCard 自带背景色：ListTile 必须有自己的 Material，
                // 否则 Flutter 会断言「背景/水波纹会被挡住」
                Material(
                  type: MaterialType.transparency,
                  child: ListTile(
                    dense: true,
                    contentPadding: EdgeInsets.zero,
                    title: Text(
                      option.$2,
                      style: const TextStyle(fontSize: 14),
                    ),
                    subtitle: Text(
                      option.$3,
                      style: const TextStyle(fontSize: 11),
                    ),
                    trailing: (_quality == option.$1)
                        ? Icon(
                            Icons.check_rounded,
                            size: 18,
                            color: AppColors.accent,
                          )
                        : null,
                    onTap: () => _setQuality(option.$1),
                  ),
                ),
            ],
          ),
        ),
        const SizedBox(height: 10),
        SectionCard(
          title: '版本与更新',
          trailing: _downloading
              ? Text(
                  '下载中',
                  style: TextStyle(fontSize: 12, color: AppColors.accent),
                )
              : _pending != null
              ? Text(
                  '待安装 ${_pending!.record.versionName}',
                  style: TextStyle(
                    fontSize: 12,
                    fontWeight: FontWeight.w600,
                    color: AppColors.ok,
                  ),
                )
              : null,
          child: Column(
            crossAxisAlignment: CrossAxisAlignment.start,
            children: [
              KvRow(
                label: '当前版本',
                value: '${app.versionName}（${app.versionCode}）',
              ),
              if (Platform.isIOS)
                Padding(
                  padding: const EdgeInsets.only(top: 6),
                  child: Text(
                    'iOS 版的更新走 App Store / TestFlight，App 内不下载安装包。',
                    style: TextStyle(
                      fontSize: 12,
                      height: 1.5,
                      color: AppColors.muted,
                    ),
                  ),
                )
              else ...[
                if (_release != null) ...[
                  KvRow(
                    label: '新版本',
                    value:
                        '${_release!.versionName}'
                        '（${_release!.versionCode}）· ${_release!.sizeText}',
                  ),
                  if (_release!.notes.trim().isNotEmpty)
                    Padding(
                      padding: const EdgeInsets.only(top: 4, bottom: 2),
                      child: Text(
                        _release!.notes.trim(),
                        style: TextStyle(
                          fontSize: 12.5,
                          height: 1.5,
                          color: AppColors.text,
                        ),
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
                    style: TextStyle(fontSize: 12, color: AppColors.muted),
                  ),
                ],
                if (_hint != null) ...[
                  const SizedBox(height: 8),
                  Text(
                    _hint!,
                    style: TextStyle(
                      fontSize: 12,
                      height: 1.5,
                      color: AppColors.muted,
                    ),
                  ),
                ],
                if (_error != null) ...[
                  const SizedBox(height: 8),
                  Text(
                    _error!,
                    style: TextStyle(
                      fontSize: 12,
                      height: 1.5,
                      color: AppColors.danger,
                    ),
                  ),
                ],
                const SizedBox(height: 12),
                FilledButton(
                  onPressed: _updateAction,
                  child: Text(_updateLabel),
                ),
                if ((_release != null || _pending != null) && !_downloading)
                  Padding(
                    padding: const EdgeInsets.only(top: 4),
                    child: TextButton(
                      onPressed: _checkUpdate,
                      child: const Text('重新检查'),
                    ),
                  ),
              ],
            ],
          ),
        ),
        const SizedBox(height: 10),
        SectionCard(
          title: '关于',
          child: Column(
            children: [
              if (session != null)
                KvRow(label: '接口版本', value: 'api ${session.api}'),
              if (app.mode == SyncMode.cloud)
                const KvRow(label: '同步服务', value: kDavServiceLabel),
              Padding(
                padding: EdgeInsets.only(top: 6),
                child: Text(
                  '搜索、盒子、库位图、格位详情、待入库都可以离线查看；'
                  '改数量/备注/料号、清空格位、待入库增删改会先存本机，'
                  '回网后自动同步。',
                  style: TextStyle(
                    fontSize: 12,
                    height: 1.5,
                    color: AppColors.muted,
                  ),
                ),
              ),
            ],
          ),
        ),
        const SizedBox(height: 10),
        _syncCard(app),
        const SizedBox(height: 14),
        if (app.mode == SyncMode.lan)
          OutlinedButton(
            onPressed: _unpairing ? null : _confirmUnpair,
            style: OutlinedButton.styleFrom(
              foregroundColor: AppColors.danger,
              side: BorderSide(color: AppColors.danger),
            ),
            child: Text(_unpairing ? '正在解除…' : '解除配对'),
          )
        else if (app.mode == SyncMode.cloud)
          OutlinedButton(
            onPressed: _confirmDavLogout,
            style: OutlinedButton.styleFrom(
              foregroundColor: AppColors.danger,
              side: BorderSide(color: AppColors.danger),
            ),
            child: const Text('退出登录'),
          ),
        if (app.mode == SyncMode.lan) ...[
          const SizedBox(height: 8),
          Text(
            '解除后可在这台电脑的「手机访问」面板上重新配对；'
            '在电脑上吊销的设备也会在下次请求时回到登录页。',
            textAlign: TextAlign.center,
            style: TextStyle(fontSize: 11.5, color: AppColors.placeholder),
          ),
        ] else if (app.mode == SyncMode.cloud) ...[
          const SizedBox(height: 8),
          Text(
            '退出登录只清账号凭据，本机库存和还没同步的改动都保留。',
            textAlign: TextAlign.center,
            style: TextStyle(fontSize: 11.5, color: AppColors.placeholder),
          ),
        ],
      ],
    );
  }
}
