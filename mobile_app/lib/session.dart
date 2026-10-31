import 'dart:convert';
import 'dart:io';

import 'package:flutter/widgets.dart';
import 'package:flutter_secure_storage/flutter_secure_storage.dart';
import 'package:package_info_plus/package_info_plus.dart';

import 'api.dart';
import 'models.dart';

/// 配对结果（契约 §2.3）。整个对象存成一个 JSON，key = `stockloc.session`。
class Session {
  Session({
    required this.baseUrl,
    required this.token,
    required this.tokenId,
    required this.serverName,
    required this.api,
    required this.deviceName,
    required this.pairedAt,
  });

  final String baseUrl;
  final String token;
  final String tokenId;
  final String serverName;
  final int api;
  final String deviceName;
  final String pairedAt;

  Map<String, dynamic> toJson() => {
        'base_url': baseUrl,
        'token': token,
        'token_id': tokenId,
        'server_name': serverName,
        'api': api,
        'device_name': deviceName,
        'paired_at': pairedAt,
      };

  factory Session.fromJson(Map<String, dynamic> json) => Session(
        baseUrl: (json['base_url'] ?? '').toString(),
        token: (json['token'] ?? '').toString(),
        tokenId: (json['token_id'] ?? '').toString(),
        serverName: (json['server_name'] ?? '').toString(),
        api: json['api'] is num ? (json['api'] as num).toInt() : 1,
        deviceName: (json['device_name'] ?? '').toString(),
        pairedAt: (json['paired_at'] ?? '').toString(),
      );
}

/// token 只放 secure storage（Android Keystore 加密），不放 shared_preferences。
class SessionStore {
  static const _key = 'stockloc.session';

  static const _storage = FlutterSecureStorage(
    aOptions: AndroidOptions(encryptedSharedPreferences: true),
  );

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

  Future<void> write(Session session) =>
      _storage.write(key: _key, value: jsonEncode(session.toJson()));

  Future<void> clear() => _storage.delete(key: _key);
}

/// 连接状态（契约 §7.3 的三态，只用于 UI 提示）。
enum ConnState { unknown, checking, online, offline }

class AppState extends ChangeNotifier {
  AppState();

  final SessionStore _store = SessionStore();
  final GlobalKey<NavigatorState> navigatorKey = GlobalKey<NavigatorState>();

  Session? session;
  ApiClient? api;
  HealthInfo? serverInfo;
  ConnState conn = ConnState.unknown;
  String? connError;
  DateTime? lastChecked;

  bool booting = true;

  /// 一行提示（例如被吊销后回配对页的原因）。
  String? notice;

  String clientVersion = '1.0.0';
  String versionName = '1.0.0';
  int versionCode = 0;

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
    if (session != null) _mountApi(session!);
    booting = false;
    notifyListeners();
    if (session != null) checkConnection();
  }

  void _mountApi(Session s) {
    api = ApiClient(
      baseUrl: s.baseUrl,
      token: s.token,
      clientVersion: 'stockloc-flutter/$clientVersion (${Platform.operatingSystem})',
      onUnauthorized: handleUnauthorized,
    );
  }

  /// `POST /api/pair` 的 `platform`（≤ 64 字符，`<系统> <版本>`）
  String get platformLabel {
    final version = Platform.operatingSystemVersion;
    final text = version.length > 64 ? version.substring(0, 64) : version;
    return text;
  }

  /// 配对 → 存 token → 进主界面
  Future<void> pair({
    required String baseUrl,
    required String code,
    required String deviceName,
  }) async {
    final client = ApiClient(
      baseUrl: baseUrl,
      clientVersion: 'stockloc-flutter/$clientVersion (${Platform.operatingSystem})',
    );
    final result = await client.pair(
      code: code,
      deviceName: deviceName.trim().isEmpty ? '未命名设备' : deviceName.trim(),
      platform: platformLabel,
    );
    final paired = Session(
      baseUrl: client.baseUrl,
      token: result.token,
      tokenId: result.tokenId,
      serverName: result.serverName,
      api: result.api,
      deviceName:
          result.deviceName.isEmpty ? deviceName.trim() : result.deviceName,
      pairedAt: '${DateTime.now().toUtc().toIso8601String().substring(0, 19)}Z',
    );
    await _store.write(paired);
    session = paired;
    notice = null;
    _mountApi(paired);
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
    await _store.clear();
    session = null;
    api = null;
    serverInfo = null;
    conn = ConnState.unknown;
    connError = null;
    lastChecked = null;
    navigatorKey.currentState?.popUntil((route) => route.isFirst);
    notifyListeners();
  }

  /// 任何接口 401：清 token、回配对页（契约 §2.6）。本期无缓存与发件箱。
  void handleUnauthorized() {
    if (session == null) return;
    notice = '这台设备已与电脑断开，可能已在电脑上被吊销。请重新配对。';
    _clearLocal();
  }

  Future<void> checkConnection() async {
    final client = api;
    if (client == null) return;
    conn = ConnState.checking;
    notifyListeners();
    try {
      serverInfo = await client.health();
      conn = ConnState.online;
      connError = null;
    } on ApiException catch (e) {
      conn = ConnState.offline;
      connError = e.message;
    }
    lastChecked = DateTime.now();
    notifyListeners();
  }

  @override
  void dispose() {
    api?.close();
    super.dispose();
  }
}
