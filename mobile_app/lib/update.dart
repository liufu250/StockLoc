import 'dart:io';

import 'package:crypto/crypto.dart';
import 'package:path_provider/path_provider.dart';

import 'api.dart';
import 'models.dart';

/// 更新流程里能直接显示给用户的错误（`message` 已经是中文短句）。
class UpdateException implements Exception {
  UpdateException(this.code, this.message);

  final String code;
  final String message;

  @override
  String toString() => '$code: $message';
}

/// 下载进度。`total == null` 表示不知道总长度（服务端没给 `Content-Length`）。
class DownloadProgress {
  const DownloadProgress(this.received, this.total);

  final int received;
  final int? total;

  double? get fraction {
    final size = total;
    if (size == null || size <= 0) return null;
    return (received / size).clamp(0.0, 1.0);
  }

  String get text {
    final size = total;
    if (size == null || size <= 0) return '已下载 ${formatBytes(received)}';
    return '${formatBytes(received)} / ${formatBytes(size)}'
        '（${(fraction! * 100).toStringAsFixed(0)}%）';
  }
}

/// 分块算 sha256（APK 几十 MB，不整读进内存）。
Future<String> sha256OfFile(File file) async =>
    (await sha256.bind(file.openRead()).first).toString();

/// 校验下载好的安装包：不一致就删掉，别把半截包交给系统安装器。
Future<void> verifyApkSha256(File apk, String expected) async {
  final want = expected.trim().toLowerCase();
  final got = await sha256OfFile(apk);
  if (want.isNotEmpty && got == want) return;
  await apk.delete();
  throw UpdateException('sha256', '下载的安装包校验不通过（sha256 对不上），已删除，请点「重试」重新下载。');
}

/// 下载 APK 到应用缓存目录的 `updates/`。
///
/// 断了不删文件：字节留在 `xxx.apk.part`，下次带 `Range` 接着下；
/// 服务端不支持 Range 就自动从零重来。
class ApkDownloader {
  ApkDownloader(this.api, {Future<Directory> Function()? directory})
    : _directory = directory ?? _cacheUpdatesDir;

  final ApiClient api;
  final Future<Directory> Function() _directory;

  static Future<Directory> _cacheUpdatesDir() async {
    final cache = await getTemporaryDirectory();
    final dir = Directory('${cache.path}/updates');
    if (!dir.existsSync()) await dir.create(recursive: true);
    return dir;
  }

  /// 下载完成后的文件路径（`stockloc-<version_code>.apk`）。
  Future<File> target(AppRelease release) async =>
      File('${(await _directory()).path}/stockloc-${release.versionCode}.apk');

  Future<File> download(
    AppRelease release, {
    void Function(DownloadProgress progress)? onProgress,
  }) async {
    final file = await target(release);
    final part = File('${file.path}.part');
    var start = part.existsSync() ? part.lengthSync() : 0;
    if (start > 0 && release.size > 0 && start >= release.size) {
      // 上次其实已经下完，只是没来得及改名：删掉重下，免得服务端回 416
      await part.delete();
      start = 0;
    }
    final response = await api.openDownload(
      api.url(release.downloadUrl),
      from: start,
    );

    // 206 = 真的接着下；200 = 服务端不支持 Range，这已经是整包，从头覆盖写
    final append = start > 0 && response.statusCode == 206;
    var received = append ? start : 0;

    final length = response.contentLength;
    final total = length != null && length > 0
        ? received + length
        : (release.size > 0 ? release.size : null);

    final sink = part.openWrite(
      mode: append ? FileMode.append : FileMode.write,
    );
    Future<void> closeQuietly() async {
      try {
        await sink.close();
      } catch (_) {
        // 关闭失败的根因（磁盘满/断网）下面已经报过了
      }
    }

    onProgress?.call(DownloadProgress(received, total));
    try {
      await for (final chunk in response.stream) {
        sink.add(chunk);
        received += chunk.length;
        onProgress?.call(DownloadProgress(received, total));
      }
      await sink.flush();
      await sink.close();
    } on ApiException {
      await closeQuietly();
      rethrow;
    } on FileSystemException catch (error) {
      await closeQuietly();
      throw UpdateException(
        'disk',
        '写入安装包失败（${error.osError?.message ?? error.message}），'
            '多半是手机存储空间不够。清一点空间后点「重试」。',
      );
    } catch (error) {
      await closeQuietly();
      throw UpdateException(
          'interrupted', '下载中断（$error）。已下载的部分留在缓存里，点「重试」继续。');
    }

    if (release.size > 0 && received != release.size) {
      throw UpdateException(
        'incomplete',
        '下载不完整（${formatBytes(received)} / ${formatBytes(release.size)}），'
            '点「重试」继续。',
      );
    }

    await verifyApkSha256(part, release.sha256);
    if (file.existsSync()) await file.delete();
    return part.rename(file.path);
  }
}
