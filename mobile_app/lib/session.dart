import 'dart:convert';
import 'dart:io';

import 'package:flutter/widgets.dart';
import 'package:flutter_secure_storage/flutter_secure_storage.dart';
import 'package:http/http.dart' as http;
import 'package:package_info_plus/package_info_plus.dart';

import 'api.dart';
import 'data/local_database.dart';
import 'data/sync_engine.dart';
import 'discovery.dart';
import 'discovery_nsd.dart';
import 'models.dart';

/// 配对结果（契约 §2.3）。整个对象存成一个 JSON，key = `stockloc.session`。
///
/// 除了 token，还记下这台电脑的 `server_id`：以后 IP / 端口变了，
/// 手机靠它从 mDNS 里认回同一台电脑，不用用户重新配对。
class Session {
  Session({
    required this.baseUrl,
    required this.token,
    required this.tokenId,
    required this.serverName,
    required this.api,
    required this.deviceName,
    required this.pairedAt,
    this.serverId = '',
  });

  /// 电脑的 origin：`scheme://host[:port]`。IP 变了会被自动找回改写。
  final String baseUrl;
  final String token;
  final String tokenId;
  final String serverName;

  /// 电脑的固定 id（`/api/health` 的 `server_id`）。
  /// 1.0.2 及更早配对的会话没有这个字段，连上后自动补齐。
  final String serverId;

  final int api;
  final String deviceName;
  final String pairedAt;

  /// 有没有 server_id 可校验（老会话没有）。
  bool get verified => serverId.isNotEmpty;

  Session copyWith({String? serverId, String? serverName}) => Session(
        baseUrl: baseUrl,
        token: token,
        tokenId: tokenId,
        serverName: (serverName == null || serverName.isEmpty)
            ? this.serverName
            : serverName,
        serverId: (serverId == null || serverId.isEmpty)
            ? this.serverId
            : serverId,
        api: api,
        deviceName: deviceName,
        pairedAt: pairedAt,
      );

  /// 同一台电脑换了地址：只改 origin（和顺手刷新的名字）。
  Session withOrigin(String baseUrl, {String? serverName}) => Session(
        baseUrl: baseUrl,
        token: token,
        tokenId: tokenId,
        serverName: (serverName == null || serverName.isEmpty)
            ? this.serverName
            : serverName,
        serverId: serverId,
        api: api,
        deviceName: deviceName,
        pairedAt: pairedAt,
      );

  Map<String, dynamic> toJson() => {
        'base_url': baseUrl,
        'token': token,
        'token_id': tokenId,
        'server_name': serverName,
        'server_id': serverId,
        'api': api,
        'device_name': deviceName,
        'paired_at': pairedAt,
      };

  factory Session.fromJson(Map<String, dynamic> json) => Session(
        baseUrl: (json['base_url'] ?? '').toString(),
        token: (json['token'] ?? '').toString(),
        tokenId: (json['token_id'] ?? '').toString(),
        serverName: (json['server_name'] ?? '').toString(),
        serverId: (json['server_id'] ?? '').toString(),
        api: json['api'] is num ? (json['api'] as num).toInt() : 1,
        deviceName: (json['device_name'] ?? '').toString(),
        pairedAt: (json['paired_at'] ?? '').toString(),
      );
}

/// 存会话的地方（token + server_id + origin）。
///
/// 抽出接口只为一件事：启动流程（探活 / mDNS 找回 / 离线态）要能单测，
/// 真机上是 [SessionStore]，测试里换成内存实现。
abstract class SessionStorage {
  Future<Session?> read();
  Future<void> write(Session session);
  Future<void> clear();
}

/// token 只放 secure storage（Android Keystore 加密），不放 shared_preferences。
class SessionStore implements SessionStorage {
  static const _key = 'stockloc.session';

  static const _storage = FlutterSecureStorage(
    aOptions: AndroidOptions(encryptedSharedPreferences: true),
  );

  @override
  Future<Session?> read() async {
    final raw = await _storage.read(key: _key);
    if (raw == null || raw.isEmpty) return null;
    try {
      return Session.fromJson(
        Map<String, dynamic>.from(jsonDecode(raw) as Map),
      );
    } catch (_) {
      await _storage.delete(key: _key);
      return null;
    }
  }

  @override
  Future<void> write(Session session) =>
      _storage.write(key: _key, value: jsonEncode(session.toJson()));

  @override
  Future<void> clear() => _storage.delete(key: _key);
}

/// 连接状态（契约 §7.3 的三态，只用于 UI 提示）。
enum ConnState { unknown, checking, online, offline }

class AppState extends ChangeNotifier {
  AppState({
    SessionStorage? storage,
    DiscoveryEngine? discovery,
    this.clientFactory,
    this.openLocalStore = false,
    this.database,
  })  : _store = storage ?? SessionStore(),
        _discovery = discovery ?? NsdDiscoveryEngine();

  final SessionStorage _store;
  final DiscoveryEngine _discovery;

  /// 测试用：给每个 ApiClient 造一个 `http.Client`；真机上留空。
  final http.Client Function()? clientFactory;

  /// 生产启动时打开本地 SQLite；测试默认不打开（配对/探活单测不需要数据库）。
  final bool openLocalStore;

  /// 本地库（只读页面 + 发件箱都靠它）。可以在测试里直接注入内存库。
  LocalDatabase? database;

  /// 双向同步；`database == null` 时为 null（纯在线老路径）。
  SyncEngine? sync;

  /// 本地数据版本：每次写入 / 同步成功后 +1，页面据此重查本地库。
  int dataVersion = 0;

  final GlobalKey<NavigatorState> navigatorKey = GlobalKey<NavigatorState>();

  Session? session;
  ApiClient? api;
  HealthInfo? serverInfo;
  ConnState conn = ConnState.unknown;
  String? connError;
  DateTime? lastChecked;

  bool booting = true;

  /// 启动时连不上、mDNS 也没找回：主界面换成离线页。
  /// 只在启动 / 离线页「重试」时置位，中途掉线只改连接状态，不踢用户出主界面。
  bool bootOffline = false;

  /// 离线页上那句原因（「电脑不在线…」/「找到 N 台…」）。
  String? offlineReason;

  /// 最近一次 mDNS 发现到的电脑（离线页、配对页共用）。
  List<DiscoveredServer> discovered = const [];

  /// 正在 mDNS 发现。
  bool discovering = false;

  /// 这次自动找回换成了哪个 origin（null = 没换过）。
  String? recoveredOrigin;

  /// 一行提示（例如被吊销后回配对页的原因）。
  String? notice;

  String clientVersion = '1.0.0';
  String versionName = '1.0.0';
  int versionCode = 0;

  /// 启动：读存储 → 探活 → 需要就 mDNS 找回 → 决定进主界面还是离线页。
  ///
  /// **没有 token 才去配对页**：连不上电脑时保留 token 显示离线页，
  /// 绝不回退成空白配对页把已有配对冲掉。
  Future<void> restore() async {
    try {
      final info = await PackageInfo.fromPlatform();
      versionName = info.version;
      versionCode = int.tryParse(info.buildNumber) ?? 0;
      clientVersion = '${info.version}+${info.buildNumber}';
    } catch (_) {
      // 拿不到版本号不影响使用
    }
    session = await _store.read();

    // 本地库优先：打开它，界面立刻进主界面，网络探活放到后面。
    if (openLocalStore && database == null) {
      try {
        database = await LocalDatabase.open();
      } catch (error) {
        debugPrint('打开本地库失败：$error');
      }
    }

    if (session == null) {
      booting = false;
      notifyListeners();
      return;
    }
    _ensureApi();
    // 不等网络：先让 UI 用本地库进主界面。
    booting = false;
    notifyListeners();
    _startSync();
    await _probe(allowRecovery: true, showOffline: true);
  }

  String get _clientLabel =>
      'stockloc-flutter/$clientVersion (${Platform.operatingSystem})';

  /// 按当前会话建客户端；地址 / token 没变就复用（避免把在飞的请求掐掉）。
  void _ensureApi() {
    final current = session;
    if (current == null) return;
    final existing = api;
    if (existing != null &&
        existing.baseUrl == ApiClient.normalizeBaseUrl(current.baseUrl) &&
        existing.token == current.token) {
      return;
    }
    existing?.close();
    api = ApiClient(
      baseUrl: current.baseUrl,
      token: current.token,
      clientVersion: _clientLabel,
      client: clientFactory?.call(),
      onUnauthorized: handleUnauthorized,
    );
  }

  /// 建 / 重建同步器。数据库没准备好时什么都不做（老路径：纯在线只读）。
  void _startSync() {
    final local = database;
    if (local == null || session == null) return;
    sync?.dispose();
    final engine = SyncEngine(
      db: local,
      api: () => api,
      onUnauthorized: handleUnauthorized,
      onDataChanged: () {
        dataVersion++;
        notifyListeners();
      },
      serverId: () => session?.serverId,
    );
    engine.addListener(notifyListeners);
    sync = engine;
    engine.start();
  }

  /// 页面本地写入后调用：让所有监听者重查本地库。
  void notifyLocalChange() {
    dataVersion++;
    notifyListeners();
  }

  /// 页面下拉刷新 / 状态条点击：立刻同步（失败只更新状态，不弹框）。
  Future<void> syncNow({bool full = false}) async {
    final engine = sync;
    if (engine == null) {
      await checkConnection();
      return;
    }
    await (full ? engine.fullSync() : engine.syncNow());
  }

  /// 打开格位时顺手缓存服务端的 base.hlc，离线编辑才有前置条件。
  Future<void> refreshSlotBase(String boxUid, int row, int col) async {
    await sync?.refreshSlotBase(boxUid, row, col);
  }

  Future<void> resolveConflictMine(OutboxEntry entry) async {
    final engine = sync;
    if (engine == null) throw SyncException('同步器还没准备好。');
    await engine.resolveMine(entry);
  }

  Future<void> resolveConflictTheirs(OutboxEntry entry) async {
    final engine = sync;
    if (engine == null) throw SyncException('同步器还没准备好。');
    await engine.resolveTheirs(entry);
  }

  /// `POST /api/pair` 的 `platform`（≤ 64 字符，`<系统> <版本>`）
  String get platformLabel {
    final version = Platform.operatingSystemVersion;
    final text = version.length > 64 ? version.substring(0, 64) : version;
    return text;
  }

  /// 配对 → 存 token + server_id → 进主界面
  Future<void> pair({
    required String baseUrl,
    required String code,
    required String deviceName,
  }) async {
    final client = ApiClient(
      baseUrl: baseUrl,
      clientVersion: _clientLabel,
      client: clientFactory?.call(),
    );
    final result = await client.pair(
      code: code,
      deviceName: deviceName.trim().isEmpty ? '未命名设备' : deviceName.trim(),
      platform: platformLabel,
    );
    // 配对成功后立刻问一次 /api/health，把 server_id / server_name 存下来：
    // 以后电脑换 IP，靠这两个字段认人。拿不到也不影响这次配对（启动时会补齐）。
    HealthInfo? health;
    try {
      health = await ApiClient(
        baseUrl: client.baseUrl,
        token: result.token,
        clientVersion: _clientLabel,
        client: clientFactory?.call(),
      ).health();
    } on ApiException catch (_) {
      health = null;
    } finally {
      client.close();
    }

    final paired = Session(
      baseUrl: client.baseUrl,
      token: result.token,
      tokenId: result.tokenId,
      serverName: (health != null && health.serverName.isNotEmpty)
          ? health.serverName
          : result.serverName,
      serverId: health?.serverId ?? '',
      api: result.api,
      deviceName:
          result.deviceName.isEmpty ? deviceName.trim() : result.deviceName,
      pairedAt: '${DateTime.now().toUtc().toIso8601String().substring(0, 19)}Z',
    );
    await _store.write(paired);
    session = paired;
    notice = null;
    bootOffline = false;
    offlineReason = null;
    discovered = const [];
    recoveredOrigin = null;
    _ensureApi();
    if (database != null) {
      // 换了一台电脑（或重新配对）：本地旧状态与发件箱都不能带进新会话。
      await database!.resetForNewServer();
    }
    _startSync();
    // 从离线页 / 设置页推进来的配对页还在栈上：配对成功就回到根部（主界面）。
    navigatorKey.currentState?.popUntil((route) => route.isFirst);
    notifyListeners();
    checkConnection();
  }

  /// `POST /api/unpair` → 204；本地无论如何都清掉。
  /// 返回一句需要提醒用户的话（电脑没确认时）。
  Future<String?> unpair() async {
    String? warning;
    final current = api;
    if (current != null) {
      try {
        await current.unpair();
      } on ApiException catch (e) {
        if (!e.isNetwork && e.status != 401) {
          warning = '电脑没有确认解除（${e.message}），如有需要请在电脑上吊销这台设备。';
        }
      }
    }
    await _clearLocal();
    return warning;
  }

  Future<void> _clearLocal() async {
    _resetLocal();
    await database?.clearOutbox();
    await _store.clear();
  }

  /// 同步把本地状态清干净：`handleUnauthorized` 里要靠它立刻让调用方看到
  /// 「已经没有会话了」，否则 401 之后还会拿着废 token 去 mDNS 里找电脑。
  void _resetLocal() {
    session = null;
    sync?.stop();
    sync?.dispose();
    sync = null;
    api?.close();
    api = null;
    serverInfo = null;
    conn = ConnState.unknown;
    connError = null;
    lastChecked = null;
    bootOffline = false;
    offlineReason = null;
    discovered = const [];
    recoveredOrigin = null;
    navigatorKey.currentState?.popUntil((route) => route.isFirst);
    notifyListeners();
  }

  /// 任何接口 401：清 token、回配对页（契约 §2.6）。
  ///
  /// 一台电脑上可能同时连着好几台手机，各自的 token 互不影响；
  /// 电脑端吊销了这台 → 之后的请求 401 → 这里统一回配对页并说明原因。
  void handleUnauthorized() {
    if (session == null) return;
    notice = '这台设备已与电脑断开，可能已在电脑上被吊销。请重新配对。';
    _resetLocal();
    // 401 后发件箱里的改动已无权限提交（契约 §2.6），清掉；只读缓存保留。
    _forgetStored();
    database?.clearOutbox();
  }

  Future<void> _forgetStored() async {
    try {
      await _store.clear();
    } catch (error) {
      debugPrint('清除配对信息失败：$error');
    }
  }

  /// 用记下的地址探一次活（设置页「重新检查」/ 主界面状态灯）。
  /// 不触发 mDNS 找回、也不切离线页：中途掉线只改状态。
  Future<void> checkConnection() async {
    if (session == null) return;
    _ensureApi();
    await _probe(allowRecovery: false, showOffline: false);
    if (conn == ConnState.online) await sync?.onResume();
  }

  /// 离线页 / 启动时的「重试」：先用记下的地址试，不行再 mDNS 找一轮。
  Future<void> retryConnect() async {
    if (session == null) return;
    bootOffline = false;
    offlineReason = null;
    _ensureApi();
    await _probe(allowRecovery: true, showOffline: true);
    if (conn == ConnState.online) await sync?.onResume();
  }

  /// 配对页「测试连接」：不碰会话，只对某个地址问一次 `/api/health`。
  /// 返回补好 scheme / 端口的 `baseUrl` 和响应。
  Future<({String baseUrl, HealthInfo health})> probe(String baseUrl) async {
    final client = ApiClient(
      baseUrl: baseUrl,
      clientVersion: _clientLabel,
      client: clientFactory?.call(),
    );
    try {
      return (baseUrl: client.baseUrl, health: await client.health());
    } finally {
      client.close();
    }
  }

  /// 配对页「发现附近的电脑」：扫一轮 mDNS。
  Future<List<DiscoveredServer>> discover({
    Duration window = kDiscoverWindow,
  }) async {
    if (discovering) return discovered;
    discovering = true;
    notifyListeners();
    try {
      discovered = await _discovery.discover(window: window);
    } catch (error) {
      debugPrint('mDNS 发现失败：$error');
      discovered = const [];
    } finally {
      discovering = false;
      notifyListeners();
    }
    return discovered;
  }

  /// 直接连失败 / 连到的不是同一台之后：mDNS 找回上次那台电脑的新地址，
  /// 把新 origin 写回存储，再用原 token 重连（用户不用重新配对）。
  Future<void> recover() async {
    final current = session;
    if (current == null) return;
    conn = ConnState.checking;
    discovering = true;
    offlineReason = null;
    notifyListeners();

    List<DiscoveredServer> found;
    try {
      found = await _discovery.discover(
        untilId: current.verified ? current.serverId : null,
        window: kDiscoverWindow,
      );
    } catch (error) {
      debugPrint('mDNS 发现失败：$error');
      found = const [];
    }
    discovered = found;
    discovering = false;
    if (session == null) {
      // 发现期间被吊销了：配对页那条提示已经由 handleUnauthorized 写好。
      notifyListeners();
      return;
    }

    final target = pickServer(found, current.serverId);
    if (target == null) {
      conn = ConnState.offline;
      bootOffline = true;
      offlineReason = found.isEmpty
          ? '电脑不在线（没在同一 Wi-Fi / StockLoc 没开手机访问）'
          : '找到 ${found.length} 台电脑，但都不是你上次配对的那台';
      lastChecked = DateTime.now();
      notifyListeners();
      return;
    }

    // 同一台电脑换了 IP / 端口：写回 origin，再用原 token 重连。
    if (target.origin != current.baseUrl) {
      recoveredOrigin = target.origin;
      final next = current.withOrigin(target.origin, serverName: target.name);
      session = next;
      await _store.write(next);
    }
    _ensureApi();
    await _probe(allowRecovery: false, showOffline: true);
  }

  /// 探活 + 校验 server_id。
  ///
  /// [allowRecovery]：连不上 / 不是同一台时是否转去 [recover]。
  /// [showOffline]：失败时是否切到离线页（中途掉线不切）。
  Future<void> _probe({
    required bool allowRecovery,
    required bool showOffline,
  }) async {
    final current = session;
    final client = api;
    if (current == null || client == null) return;
    conn = ConnState.checking;
    connError = null;
    notifyListeners();
    try {
      final health = await client.health();
      if (session == null) return; // 探活期间被吊销
      // 双校验：origin 对、server_id 也得对。同 IP 同端口换了另一台电脑时，
      // 这里会看出来，不会被「地址没变」骗过去。
      if (current.verified &&
          health.serverId.isNotEmpty &&
          health.serverId != current.serverId) {
        connError = '这个地址上现在是另一台电脑（${health.serverName}）';
        if (allowRecovery) {
          await recover();
          return;
        }
        conn = ConnState.offline;
        if (showOffline) {
          bootOffline = true;
          offlineReason = '这个地址上现在是另一台电脑，你上次配对的那台不在这里。';
        }
      } else {
        await _adopt(health);
        serverInfo = health;
        conn = ConnState.online;
        bootOffline = false;
        offlineReason = null;
        connError = null;
      }
    } on ApiException catch (e) {
      if (session == null) return; // 401：handleUnauthorized 已经清了会话
      connError = e.message;
      if (allowRecovery) {
        await recover();
        return;
      }
      conn = ConnState.offline;
      if (showOffline) {
        bootOffline = true;
        offlineReason = '电脑不在线（没在同一 Wi-Fi / StockLoc 没开手机访问）';
      }
    }
    lastChecked = DateTime.now();
    notifyListeners();
  }

  /// 把 `/api/health` 里的 server_id / server_name 补进会话。
  ///
  /// 1.0.2 及更早配对的会话没有 server_id，第一次连上时在这里补齐，
  /// 之后就按 id 认人了。
  Future<void> _adopt(HealthInfo health) async {
    final current = session;
    if (current == null) return;
    final next = current.copyWith(
      serverId: health.serverId,
      serverName: health.serverName,
    );
    if (next.serverId == current.serverId &&
        next.serverName == current.serverName) {
      return;
    }
    session = next;
    await _store.write(next);
  }

  @override
  void dispose() {
    sync?.dispose();
    api?.close();
    super.dispose();
  }
}
