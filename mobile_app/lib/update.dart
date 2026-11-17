import 'dart:io';
import 'dart:typed_data';

import 'package:crypto/crypto.dart';
import 'package:http/http.dart' as http;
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
///
/// [bytesPerSecond] 是两次进度之间的平均速度，界面拿它显示 MB/s，
/// 让用户能区分「网络慢」和「程序卡」。
class DownloadProgress {
  const DownloadProgress(this.received, this.total, {this.bytesPerSecond});

  final int received;
  final int? total;
  final double? bytesPerSecond;

  double? get fraction {
    final size = total;
    if (size == null || size <= 0) return null;
    return (received / size).clamp(0.0, 1.0);
  }

  String get text {
    final size = total;
    final speed = bytesPerSecond;
    final speedText =
        speed != null && speed > 0 ? ' · ${formatBytes(speed.round())}/s' : '';
    if (size == null || size <= 0) {
      return '已下载 ${formatBytes(received)}$speedText';
    }
    return '${formatBytes(received)} / ${formatBytes(size)}'
        '（${(fraction! * 100).toStringAsFixed(0)}%）$speedText';
  }
}

/// 进度回调节流：距上次回调 ≥ [interval] 或新增 ≥ [byteStep] 才放行一次。
///
/// 几十 MB 的 APK 会分成上千个 socket 分片；每个分片都 `setState` 会让整页重建上千次，
/// 界面直接卡住、看起来像下载慢。真正写文件的节奏不受影响。
class ProgressThrottle {
  ProgressThrottle({
    this.interval = const Duration(milliseconds: 200),
    this.byteStep = 1024 * 1024,
    DateTime Function()? clock,
  }) : _clock = clock ?? DateTime.now;

  final Duration interval;
  final int byteStep;
  final DateTime Function() _clock;

  DateTime? _lastAt;
  int _lastBytes = 0;

  bool shouldEmit(int received, {bool force = false}) {
    final now = _clock();
    final lastAt = _lastAt;
    if (force || lastAt == null) {
      _lastAt = now;
      _lastBytes = received;
      return true;
    }
    final byTime = now.difference(lastAt) >= interval;
    final byBytes = received - _lastBytes >= byteStep;
    if (!byTime && !byBytes) return false;
    _lastAt = now;
    _lastBytes = received;
    return true;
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

/// 写文件时的缓冲区大小：攒够 256 KB 再落盘，减少几十 MB 下载里的系统调用次数。
const int kDownloadWriteBuffer = 256 * 1024;

/// OTA 安装包目录：**应用私有目录（ApplicationSupport）**下的 `updates/`。
///
/// 不能用 `getTemporaryDirectory()`（cache）：Android 存储紧张时会清 cache，
/// 用户重进 App 就发现包没了、又要重新下载。support 目录不会被系统随意清理。
/// 对应 `android/app/src/main/res/xml/file_paths.xml` 的 `<files-path>`。
Future<Directory> defaultUpdatesDirectory() async {
  final support = await getApplicationSupportDirectory();
  final dir = Directory('${support.path}/updates');
  if (!dir.existsSync()) await dir.create(recursive: true);
  return dir;
}

/// 打开一段安装包数据流：`from > 0` 时带 `Range: bytes=from-`。
///
/// 局域网走 [ApiClient]（带配对 token），公网统一清单的绝对地址走
/// [http.Client]；下载、续传、校验的代码只有一份。
typedef DownloadOpener = Future<http.StreamedResponse> Function(
  String url, {
  int from,
});

/// 下载 APK 到应用私有目录的 `updates/`。
///
/// 断了不删文件：字节留在 `xxx.apk.part`，下次带 `Range` 接着下；
/// 服务端不支持 Range 就自动从零重来。
class ApkDownloader {
  ApkDownloader(
    this.api, {
    Future<Directory> Function()? directory,
    ProgressThrottle? throttle,
    DateTime Function()? clock,
    DownloadOpener? opener,
  })  : _directory = directory ?? defaultUpdatesDirectory,
        _throttle = throttle ?? ProgressThrottle(),
        _clock = clock ?? DateTime.now,
        _opener = opener ?? _lanOpener(api);

  static DownloadOpener _lanOpener(ApiClient? api) =>
      (String url, {int from = 0}) {
        if (api == null) {
          throw UpdateException('offline', '没有连上电脑，无法下载安装包。');
        }
        return api.openDownload(url, from: from);
      };

  /// 电脑端客户端；走公网清单时可能是 null。
  final ApiClient? api;
  final Future<Directory> Function() _directory;
  final ProgressThrottle _throttle;
  final DateTime Function() _clock;
  final DownloadOpener _opener;

  /// 下载完成后的文件路径（`stockloc-<version_code>.apk`）。
  Future<File> target(AppRelease release) async =>
      File('${(await _directory()).path}/stockloc-${release.versionCode}.apk');

  /// 会把相对路径（`/api/app/download/2`）补成绝对地址，绝对地址原样返回。
  String absoluteDownloadUrl(String raw) {
    final client = api;
    if (raw.startsWith('http://') || raw.startsWith('https://')) return raw;
    if (client == null) return raw;
    return client.url(raw);
  }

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
    final response = await _opener(
      absoluteDownloadUrl(release.downloadUrl),
      from: start,
    );

    // 206 = 真的接着下；200 = 服务端不支持 Range，这已经是整包，从头覆盖写
    final append = start > 0 && response.statusCode == 206;
    var received = append ? start : 0;

    final length = response.contentLength;
    final total = length != null && length > 0
        ? received + length
        : (release.size > 0 ? release.size : null);

    final raf = await part.open(
      mode: append ? FileMode.append : FileMode.write,
    );
    // 顺序写：攒进 buffer，够 256 KB 才写一次磁盘；写入是 await 的，不会乱序。
    final buffer = BytesBuilder(copy: false);

    var lastAt = _clock();
    var lastBytes = received;

    void report({bool force = false}) {
      if (!_throttle.shouldEmit(received, force: force)) return;
      final now = _clock();
      final seconds = now.difference(lastAt).inMicroseconds / 1000000.0;
      final speed = seconds > 0 ? (received - lastBytes) / seconds : null;
      lastAt = now;
      lastBytes = received;
      onProgress?.call(
        DownloadProgress(received, total, bytesPerSecond: speed),
      );
    }

    Future<void> closeQuietly() async {
      try {
        await raf.close();
      } catch (_) {
        // 关闭失败的根因（磁盘满/断网）下面已经报过了
      }
    }

    report(force: true);
    try {
      await for (final chunk in response.stream) {
        buffer.add(chunk);
        received += chunk.length;
        if (buffer.length >= kDownloadWriteBuffer) {
          await raf.writeFrom(buffer.takeBytes());
        }
        report();
      }
      if (buffer.length > 0) await raf.writeFrom(buffer.takeBytes());
      await raf.flush();
      await raf.close();
      report(force: true);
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
        'interrupted',
        '下载中断（$error）。已下载的部分留在应用目录里，点「重试」继续。',
      );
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
