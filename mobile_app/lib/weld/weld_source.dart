/// 焊接 HTML 的来源：系统文件选择器 / 局域网直连电脑。
///
/// 取舍（也写在 README 和设置页说明里）：
/// - **文件选择器**是本地文件的入口。选中的文件会复制到应用私有目录，
///   之后不依赖原位置。
/// - **局域网直连**按 `GET /api/weld/exports`（列表）和
///   `GET /api/weld/exports/<文件名>`（内容）实现，沿用已有的配对 token。
///   19 MB 的导出必须**流式落盘**：整包读进内存（老 `getBytes`）在手机上
///   等于「下载缓冲 + 写盘副本」两份 19 MB，慢 Wi-Fi 下还会撞上整包超时。
///   现在只有 256 KB 的写缓冲，并且按块判断空闲超时（默认 20 秒没数据才算断）。
library;

import 'dart:async';
import 'dart:convert';
import 'dart:io';
import 'dart:typed_data';

import 'package:file_selector/file_selector.dart';
import 'package:http/http.dart' as http;
import 'package:path/path.dart' as p;

import '../api.dart';
import '../models.dart';
import 'weld_bom.dart';

/// 带阶段名的错误：界面直接显示 `阶段 + 失败 + 关键数字`，
/// 用户截图就能说清是「取列表 / 下载 / 保存」哪一步挂的。
class WeldStageError implements Exception {
  const WeldStageError(this.stage, this.message);

  /// `取列表` / `下载` / `保存`
  final String stage;
  final String message;

  String get userMessage => '$stage失败：$message';

  @override
  String toString() => userMessage;
}

/// 电脑上的一份导出文件。
class WeldRemoteExport {
  const WeldRemoteExport({required this.name, required this.size});

  final String name;
  final int size;
}

/// 下载进度（给页面画进度条用）。
class WeldDownloadProgress {
  const WeldDownloadProgress(this.received, this.total);

  final int received;

  /// 总字节数；服务端没给 `Content-Length`、列表也没给大小时为 `null`。
  final int? total;

  double? get fraction {
    final size = total;
    if (size == null || size <= 0) return null;
    return (received / size).clamp(0.0, 1.0);
  }

  /// `8.3 / 19.2 MB · 43%`
  String get text {
    final size = total;
    if (size == null || size <= 0) return '已收 ${sizeText(received)}';
    final percent = ((fraction ?? 0) * 100).toStringAsFixed(0);
    return '${sizeText(received)} / ${sizeText(size)} · $percent%';
  }
}

/// `formatBytes` 把 0 显示成「—」，进度从 0 开始时那样很怪。
String sizeText(int bytes) => bytes <= 0 ? '0 B' : formatBytes(bytes);

/// 系统文件选择器：只选 .html / .htm。
Future<String?> pickWeldHtml() async {
  const group = XTypeGroup(
    label: '立创焊接 HTML',
    extensions: ['html', 'htm'],
    mimeTypes: ['text/html'],
    uniformTypeIdentifiers: ['public.html'],
  );
  final file = await openFile(acceptedTypeGroups: const [group]);
  return file?.path;
}

/// `GET /api/weld/exports`；接口不通时抛带阶段的 [WeldStageError]。
Future<List<WeldRemoteExport>> listPcExports(ApiClient api) async {
  try {
    return exportsFromJson(await api.getJson('/api/weld/exports'));
  } on ApiException catch (error) {
    throw WeldStageError('取列表', exportApiMissingMessage(error));
  } catch (error) {
    throw WeldStageError('取列表', '$error');
  }
}

List<WeldRemoteExport> exportsFromJson(Map<String, dynamic> json) {
  final items = json['exports'];
  if (items is! List) return const [];
  return [
    for (final item in items)
      if (item is Map)
        WeldRemoteExport(
          name: '${item['name'] ?? ''}',
          size: item['size'] is num ? (item['size'] as num).toInt() : 0,
        ),
  ];
}

/// 写盘缓冲：攒够 256 KB 才落一次盘（和服务端的发送分块一致）。
const int kWeldWriteBuffer = 256 * 1024;

/// 两次收到数据之间最多等多久（不是整包上限）。
const Duration kWeldIdleTimeout = Duration(seconds: 20);

/// 把电脑上的一份导出文件下到 [target]（覆盖）。
///
/// - 流式写 `.part`，不把 19 MB 读进内存；
/// - 断点续传：`.part` 已有 N 字节就带 `Range: bytes=N-`，服务端回 206 就接着写；
///   服务端忽略 Range 回 200 时从头覆盖写；
/// - 超时只看「多久没收到数据」，并把已收字节带进错误文案。
Future<File> downloadPcExport(
  ApiClient api,
  String name,
  File target, {
  int expectedSize = 0,
  void Function(WeldDownloadProgress progress)? onProgress,
  Duration idleTimeout = kWeldIdleTimeout,
}) async {
  if (name.isEmpty || name.contains('/') || name.contains('\\')) {
    throw const WeldStageError('下载', '电脑给的文件名不对');
  }
  final path = '/api/weld/exports/${Uri.encodeComponent(name)}';
  final part = File('${target.path}.part');

  try {
    await target.parent.create(recursive: true);
  } on FileSystemException catch (error) {
    throw WeldStageError(
      '保存',
      '建不了下载目录（${error.osError?.message ?? error.message}），'
          '多半是手机存储空间不够',
    );
  }

  var start = 0;
  try {
    if (await part.exists()) start = await part.length();
  } on FileSystemException {
    start = 0;
  }
  if (expectedSize > 0 && start >= expectedSize) {
    // 上次其实已经下完，只是没来得及改名：删掉重下，免得服务端回 416
    try {
      await part.delete();
    } on FileSystemException {
      // 删不掉也没关系，下面按 200 整包覆盖写
    }
    start = 0;
  }

  final http.StreamedResponse response;
  try {
    response = await api.openDownload(path, from: start);
  } on ApiException catch (error) {
    throw WeldStageError(
      '下载',
      error.isNetwork
          ? '${error.message}（已收 ${sizeText(start)}）'
          : 'HTTP ${error.status ?? '?'}（已收 ${sizeText(start)}）',
    );
  }

  // 206 = 真的接着下；200 = 服务端不支持 Range，这已经是整包，从头覆盖写
  final append = start > 0 && response.statusCode == 206;
  var received = append ? start : 0;
  final length = response.contentLength;
  // 列表里给的大小才是这份文件的真大小；服务端可能只发了半截 Content-Length
  final total = expectedSize > 0
      ? expectedSize
      : (length != null && length > 0 ? received + length : null);

  RandomAccessFile handle;
  try {
    handle = await part.open(
      mode: append ? FileMode.append : FileMode.write,
    );
  } on FileSystemException catch (error) {
    throw WeldStageError(
      '保存',
      '打不开下载文件（${error.osError?.message ?? error.message}）',
    );
  }

  final buffer = BytesBuilder(copy: false);
  var closed = false;

  Future<void> closeQuietly() async {
    if (closed) return;
    closed = true;
    try {
      await handle.close();
    } catch (_) {
      // 真正的根因（断网/磁盘满）下面已经报过了
    }
  }

  onProgress?.call(WeldDownloadProgress(received, total));
  try {
    // timeout 是「两个事件之间」的间隔，不是整包上限：慢 Wi-Fi 下只在真卡住时才失败
    await for (final chunk in response.stream.timeout(idleTimeout)) {
      buffer.add(chunk);
      received += chunk.length;
      if (buffer.length >= kWeldWriteBuffer) {
        await handle.writeFrom(buffer.takeBytes());
      }
      onProgress?.call(WeldDownloadProgress(received, total));
    }
    if (buffer.isNotEmpty) await handle.writeFrom(buffer.takeBytes());
    await handle.flush();
    await handle.close();
    closed = true;
    onProgress?.call(WeldDownloadProgress(received, total));
  } on TimeoutException {
    await closeQuietly();
    throw WeldStageError(
      '下载',
      '${idleTimeout.inSeconds} 秒没收到数据，已收 ${sizeText(received)}'
          '/ ${sizeText(total ?? received)}',
    );
  } on FileSystemException catch (error) {
    await closeQuietly();
    throw WeldStageError(
      '保存',
      '写下载文件失败（${error.osError?.message ?? error.message}），'
          '已收 ${sizeText(received)}，多半是手机存储空间不够',
    );
  } catch (error) {
    await closeQuietly();
    throw WeldStageError(
      '下载',
      '中断（$error），已收 ${sizeText(received)}'
          '/ ${sizeText(total ?? received)}',
    );
  }

  final want = total ?? 0;
  if (want > 0 && received != want) {
    if (received > want) {
      try {
        await part.delete();
      } on FileSystemException {
        // 留着也没用，下次会按 200 覆盖写
      }
    }
    throw WeldStageError(
      '下载',
      '不完整 ${sizeText(received)} / ${sizeText(want)}，'
          '点「从电脑取导出文件」会接着下',
    );
  }

  try {
    if (await target.exists()) await target.delete();
    return await part.rename(target.path);
  } on FileSystemException catch (error) {
    throw WeldStageError(
      '保存',
      '改名失败（${error.osError?.message ?? error.message}）',
    );
  }
}

/// 下载文件名：`download-<板名>-<hash8>.html`，只留 `[A-Za-z0-9._-]`。
///
/// 立创导出的名字里可能有很长的中文板名，某些 ROM 上写文件会失败；
/// 名字里的 hash 保证同一块板的续传能认出同一个 `.part`。
String weldDownloadFileName(String remoteName) {
  final hash = hash16(remoteName).substring(0, 8);
  final base = p.basename(remoteName.replaceAll('\\', '/'));
  final dot = base.lastIndexOf('.');
  var stem = (dot > 0 ? base.substring(0, dot) : base)
      .replaceAll(RegExp(r'[^A-Za-z0-9._-]+'), '-')
      .replaceAll(RegExp(r'^-+|-+$'), '');
  if (stem.length > 24) stem = stem.substring(0, 24);
  return stem.isEmpty ? 'download-$hash.html' : 'download-$stem-$hash.html';
}

/// 服务端没这个接口时给用户的话（不是网络故障）。
String exportApiMissingMessage(ApiException error) {
  if (error.status == 404) {
    return '电脑端还没有开放导出文件（当前 PC 版本没有 /api/weld/exports）。\n'
        '请先在电脑上把 HTML 传到手机，再用「从本机文件导入」。';
  }
  return error.message;
}

/// 电脑返回的 JSON 里 `exports` 的解析（给测试用，不依赖网络）。
List<WeldRemoteExport> parseExports(String text) {
  final decoded = jsonDecode(text);
  return decoded is Map<String, dynamic> ? exportsFromJson(decoded) : const [];
}
