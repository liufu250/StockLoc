import 'dart:convert';

import 'package:flutter_secure_storage/flutter_secure_storage.dart';

import 'config.dart';

/// 当前用哪种方式使用这台手机。
///
/// * [cloud]：坚果云 WebDAV（内置地址）；
/// * [lan]：局域网直连电脑（旧的配对模式）；
/// * [local]：只用本机，不联网；
/// * [none]：还没有选择 —— 显示登录页。
enum SyncMode { none, cloud, lan, local }

/// 坚果云账号（登录凭据）。
///
/// [password] 只在用户勾了「记住我」时才会写进 secure storage；否则只在
/// 内存里活到本次运行结束。
class CloudSession {
  const CloudSession({
    required this.username,
    required this.password,
    required this.library,
    required this.remember,
  });

  final String username;
  final String password;
  final String library;
  final bool remember;

  String get title => username;

  Map<String, dynamic> toJson({required bool withPassword}) => {
        'u': username,
        'l': normalizeLibrary(library),
        'r': remember,
        if (withPassword) 'p': password,
      };

  factory CloudSession.fromJson(Map<String, dynamic> json) => CloudSession(
        username: (json['u'] ?? '').toString(),
        password: (json['p'] ?? '').toString(),
        library: normalizeLibrary((json['l'] ?? kDavDefaultLibrary).toString()),
        remember: json['r'] == true,
      );
}

/// secure storage 的最小接口：真机走 Android Keystore / iOS Keychain，
/// 测试里换成内存实现（不碰平台通道）。
abstract class SecretStorage {
  Future<String?> read(String key);
  Future<void> write(String key, String value);
  Future<void> delete(String key);
}

class SecureSecretStorage implements SecretStorage {
  const SecureSecretStorage();

  static const _storage = FlutterSecureStorage(
    aOptions: AndroidOptions(encryptedSharedPreferences: true),
  );

  @override
  Future<String?> read(String key) => _storage.read(key: key);

  @override
  Future<void> write(String key, String value) =>
      _storage.write(key: key, value: value);

  @override
  Future<void> delete(String key) => _storage.delete(key: key);
}

class MemorySecretStorage implements SecretStorage {
  final Map<String, String> values = {};

  @override
  Future<String?> read(String key) async => values[key];

  @override
  Future<void> write(String key, String value) async => values[key] = value;

  @override
  Future<void> delete(String key) async => values.remove(key);
}

/// 账号与「仅本机使用」开关的落盘处。
class CloudStore {
  CloudStore({SecretStorage? storage})
      : _storage = storage ?? const SecureSecretStorage();

  static const _sessionKey = 'stockloc.cloud';
  static const _localKey = 'stockloc.local_only';

  final SecretStorage _storage;

  Future<CloudSession?> read() async {
    final raw = await _storage.read(_sessionKey);
    if (raw == null || raw.isEmpty) return null;
    try {
      final session = CloudSession.fromJson(
        Map<String, dynamic>.from(jsonDecode(raw) as Map),
      );
      // 没记住密码的会话重启后没有可用凭据：当作没登录。
      if (session.username.isEmpty || session.password.isEmpty) {
        await _storage.delete(_sessionKey);
        return null;
      }
      return session;
    } catch (_) {
      await _storage.delete(_sessionKey);
      return null;
    }
  }

  /// 记住我 → 密码一起存；否则只留一个不含密码的标记，重启后按「没登录」处理。
  Future<void> write(CloudSession session) async {
    await _storage.write(
      _sessionKey,
      jsonEncode(session.toJson(withPassword: session.remember)),
    );
  }

  /// 退出登录：清凭据；本地库不在这里处理。
  Future<void> clear() => _storage.delete(_sessionKey);

  Future<bool> get localOnly async =>
      (await _storage.read(_localKey)) == '1';

  Future<void> setLocalOnly(bool value) async {
    if (value) {
      await _storage.write(_localKey, '1');
    } else {
      await _storage.delete(_localKey);
    }
  }
}
