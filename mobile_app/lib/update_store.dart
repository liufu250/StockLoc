import 'dart:convert';
import 'dart:io';

import 'models.dart';
import 'update.dart';

/// 已下载、等待安装的安装包记录。
///
/// 存成 `ApplicationSupport/updates/pending.json`（不放 shared_preferences：
/// 路径、大小、sha256 要一起核对，写一个 json 更直接）。
class PendingUpdate {
  const PendingUpdate({
    required this.versionCode,
    required this.versionName,
    required this.path,
    required this.size,
    required this.sha256,
    required this.downloadedAt,
  });

  final int versionCode;
  final String versionName;
  final String path;
  final int size;
  final String sha256;
  final String downloadedAt;

  Map<String, dynamic> toJson() => {
        'version_code': versionCode,
        'version_name': versionName,
        'path': path,
        'size': size,
        'sha256': sha256,
        'downloaded_at': downloadedAt,
      };

  factory PendingUpdate.fromJson(Map<String, dynamic> json) => PendingUpdate(
        versionCode: json['version_code'] is num
            ? (json['version_code'] as num).toInt()
            : int.tryParse('${json['version_code']}') ?? 0,
        versionName: (json['version_name'] ?? '').toString(),
        path: (json['path'] ?? '').toString(),
        size: json['size'] is num
            ? (json['size'] as num).toInt()
            : int.tryParse('${json['size']}') ?? 0,
        sha256: (json['sha256'] ?? '').toString(),
        downloadedAt: (json['downloaded_at'] ?? '').toString(),
      );
}

/// 记录 + 磁盘上的文件。
class PendingApk {
  const PendingApk(this.record, this.file);

  final PendingUpdate record;
  final File file;
}

/// 「本地有没有可装的包」的结论。
///
/// - [apk] 非空：可以直接交给安装器；
/// - [issue] 非空：之前下过的包不能用了（记录/坏文件已清理），文案可直接显示。
class PendingApkResult {
  const PendingApkResult.ready(PendingApk this.apk) : issue = null;
  const PendingApkResult.empty()
      : apk = null,
        issue = null;
  const PendingApkResult.broken(String this.issue) : apk = null;

  final PendingApk? apk;
  final String? issue;
}

/// 待安装包的持久化。目录和 [ApkDownloader] 共用（ApplicationSupport/updates）。
class PendingUpdateStore {
  PendingUpdateStore({Future<Directory> Function()? directory})
      : _directory = directory ?? defaultUpdatesDirectory;

  final Future<Directory> Function() _directory;

  Future<File> recordFile() async =>
      File('${(await _directory()).path}/pending.json');

  Future<PendingUpdate?> read() async {
    final file = await recordFile();
    if (!file.existsSync()) return null;
    try {
      final decoded = jsonDecode(await file.readAsString());
      if (decoded is! Map) return null;
      final record =
          PendingUpdate.fromJson(Map<String, dynamic>.from(decoded));
      if (record.path.isEmpty || record.versionCode <= 0) return null;
      return record;
    } catch (_) {
      // 记录坏了就当没有，下次下完会重写
      await clear();
      return null;
    }
  }

  Future<void> write(PendingUpdate record) async {
    final file = await recordFile();
    await file.writeAsString(jsonEncode(record.toJson()), flush: true);
  }

  Future<void> clear() async {
    final file = await recordFile();
    if (file.existsSync()) await file.delete();
  }

  /// 启动/回到设置页时用：只看记录和文件在不在，不算 sha256
  /// （几十 MB 的包每次启动都读一遍太浪费，装之前一定会复核）。
  Future<PendingApkResult> load() async {
    final record = await read();
    if (record == null) return const PendingApkResult.empty();
    final file = File(record.path);
    if (!file.existsSync()) {
      await clear();
      return const PendingApkResult.broken(
        '上次下好的安装包没了（可能被系统清理了），请重新下载。',
      );
    }
    if (record.size > 0 && file.lengthSync() != record.size) {
      await discard(record);
      return const PendingApkResult.broken(
        '上次下好的安装包不完整（可能被系统清理了），请重新下载。',
      );
    }
    return PendingApkResult.ready(PendingApk(record, file));
  }

  /// 装之前复核 sha256；不一致就删包清记录。
  Future<PendingApkResult> verify(PendingApk apk) async {
    final want = apk.record.sha256.trim().toLowerCase();
    if (want.isEmpty) return PendingApkResult.ready(apk);
    final got = await sha256OfFile(apk.file);
    if (got == want) return PendingApkResult.ready(apk);
    await discard(apk.record);
    return const PendingApkResult.broken(
      '上次下好的安装包校验不通过，已删除，请重新下载。',
    );
  }

  /// 本地这个包，就是电脑上 `/api/app/latest` 那一个吗？
  /// 只有「code / size / sha256」都对上才复用，避免把旧包当新包装。
  Future<bool> matches(PendingApk apk, AppRelease release) async {
    if (release.versionCode != apk.record.versionCode) return false;
    if (release.size > 0 && release.size != apk.record.size) return false;
    final want = release.sha256.trim().toLowerCase();
    if (want.isEmpty) return true;
    return await sha256OfFile(apk.file) == want;
  }

  /// 删掉包和记录（校验不过、系统清理、版本已经装上时）。
  Future<void> discard(PendingUpdate record) async {
    final file = File(record.path);
    if (file.existsSync()) {
      try {
        await file.delete();
      } on FileSystemException {
        // 删不掉也不影响重下（会覆盖写）
      }
    }
    await clear();
  }
}

/// 检查更新时先看本地：记录和文件都在、并且就是电脑上这一版（code/size/sha256
/// 都对得上）→ 直接复用，**不发起下载**。对不上就清理，允许重下。
Future<PendingApkResult> findReusableApk(
  PendingUpdateStore store,
  AppRelease release,
) async {
  final loaded = await store.load();
  final apk = loaded.apk;
  if (apk == null) return loaded;
  if (!await store.matches(apk, release)) {
    await store.discard(apk.record);
    return const PendingApkResult.empty();
  }
  return PendingApkResult.ready(apk);
}
