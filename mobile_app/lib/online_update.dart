// 三端统一更新清单：手机端也能直接读 Gitee 上那份 `update.json`。
//
// 为什么要有这个：家里/公司局域网里连电脑很快，但手机上装完 App 之后电脑
// 不一定开着；这时走公网清单（和电脑端同一份 `update.json`）就能更新。
// 两边的包信息完全一样：`platforms.android` 里的 url/size/sha256/version_code。
//
// 安全边界（和电脑端 stockloc/update.py 对齐）：
// * 清单和安装包只走 https；
// * 安装包地址必须是 gitee.com 上本仓库的 `releases/download/...`；
// * sha256 必须填，下载完照旧校验（见 update.dart 的 verifyApkSha256）；
// * 清单里没写 `platforms.android` 就当「没有更新」，不猜别的地址。
import 'dart:async';
import 'dart:convert';
import 'dart:io';

import 'package:http/http.dart' as http;

import 'models.dart';
import 'update.dart';

/// 清单地址：默认 Gitee raw，可用
/// `--dart-define=STOCKLOC_MANIFEST_URL=...` 覆盖（自建镜像/测试用）。
const String kManifestUrl = String.fromEnvironment(
  'STOCKLOC_MANIFEST_URL',
  defaultValue: 'https://gitee.com/lfsm66/YuanJianCunChu/raw/main/update.json',
);

/// 清单里只认这一个仓库的下载地址，别的域名一律拒绝。
const String kReleaseHost = 'gitee.com';
const String kReleaseRepoPath = '/lfsm66/YuanJianCunChu/releases/download/';

/// 清单最大长度：正常只有几 KB，超过就当坏数据。
const int kManifestMaxBytes = 512 * 1024;

const Duration kManifestTimeout = Duration(seconds: 12);

final RegExp _sha256Re = RegExp(r'^[0-9a-fA-F]{64}$');

/// 校验清单里的下载地址：https + gitee.com + 本仓库 + releases/download。
///
/// 不合格返回空串，调用方据此认定「这份清单不能用」。
String checkReleaseUrl(String raw) {
  final text = raw.trim();
  if (text.isEmpty) return '';
  final uri = Uri.tryParse(text);
  if (uri == null) return '';
  if (uri.scheme.toLowerCase() != 'https') return '';
  if (uri.host.toLowerCase() != kReleaseHost) return '';
  if (!uri.path.startsWith(kReleaseRepoPath)) return '';
  if (uri.path.length <= kReleaseRepoPath.length) return '';
  return uri.toString();
}

/// 把清单 JSON 里 `platforms.android` 解析成 [AppRelease]。
///
/// 缺字段、地址不合格、sha256 不合法都返回 null：宁可「没有更新」，
/// 也不让 App 去装一个来路不明的包。
AppRelease? parseAndroidRelease(Map<String, dynamic> manifest) {
  final platforms = manifest['platforms'];
  if (platforms is! Map) return null;
  final android = platforms['android'];
  if (android is! Map) return null;

  final url = checkReleaseUrl('${android['url'] ?? ''}');
  final sha = '${android['sha256'] ?? ''}'.trim().toLowerCase();
  final size = _asInt(android['size']);
  final code = _asInt(android['version_code']);
  // 安卓的 version 只是给人看的：没写就退回清单顶层的 version，再退回 versionCode
  var version = '${android['version'] ?? ''}'.trim();
  if (version.isEmpty) version = '${manifest['version'] ?? ''}'.trim();
  if (url.isEmpty || size <= 0 || code <= 0) return null;
  if (!_sha256Re.hasMatch(sha)) return null;

  return AppRelease(
    hasUpdateMeta: true,
    versionName: version.isEmpty ? '$code' : version,
    versionCode: code,
    size: size,
    sha256: sha,
    notes: '${manifest['notes'] ?? ''}'.trim(),
    publishedAt: '${manifest['published_at'] ?? ''}'.trim(),
    // 绝对地址：ApiClient.url() 会原样返回，不再拼电脑端前缀。
    downloadUrl: url,
  );
}

int _asInt(Object? value) {
  if (value is int) return value;
  if (value is num) return value.toInt();
  if (value is String) return int.tryParse(value.trim()) ?? 0;
  return 0;
}

/// 拉统一清单，返回安卓包信息；没配安卓包返回 null。
///
/// 网络/格式问题抛 [UpdateException]，调用方可以降级到局域网那一路。
Future<AppRelease?> fetchOnlineAndroidRelease({
  http.Client? client,
  String manifestUrl = kManifestUrl,
  Duration timeout = kManifestTimeout,
}) async {
  final uri = Uri.tryParse(manifestUrl);
  if (uri == null || uri.scheme.toLowerCase() != 'https') {
    throw UpdateException('manifest', '更新清单地址必须是 https。');
  }
  final own = client == null;
  final http.Client session = client ?? http.Client();
  http.Response response;
  try {
    response = await session
        .get(uri, headers: const {'Accept': 'application/json'})
        .timeout(timeout);
  } on TimeoutException {
    throw UpdateException('manifest', '获取更新清单超时，检查手机网络后重试。');
  } on SocketException catch (error) {
    throw UpdateException('manifest', '连不上更新服务器（${error.message}）。');
  } catch (error) {
    throw UpdateException('manifest', '获取更新清单失败（$error）。');
  } finally {
    if (own) session.close();
  }

  if (response.statusCode != 200) {
    throw UpdateException('manifest', '更新清单返回 HTTP ${response.statusCode}。');
  }
  if (response.bodyBytes.length > kManifestMaxBytes) {
    throw UpdateException('manifest', '更新清单太大了，可能不是官方的文件。');
  }
  final Object? decoded;
  try {
    decoded = jsonDecode(utf8.decode(response.bodyBytes));
  } catch (_) {
    throw UpdateException('manifest', '更新清单不是合法 JSON。');
  }
  if (decoded is! Map) {
    throw UpdateException('manifest', '更新清单格式不对。');
  }
  return parseAndroidRelease(Map<String, dynamic>.from(decoded));
}

/// 局域网（电脑端 `/api/app/latest`）和公网清单取「更新的那个」。
///
/// 任一路为空或者解析失败都不影响另一路；两边都没有就返回 null。
AppRelease? pickNewerRelease(AppRelease? a, AppRelease? b) {
  if (a == null) return b;
  if (b == null) return a;
  if (!a.hasUpdateMeta || a.versionCode <= 0) return b;
  if (!b.hasUpdateMeta || b.versionCode <= 0) return a;
  return b.versionCode > a.versionCode ? b : a;
}

/// 公网下载用的数据流打开函数（交给 [ApkDownloader] 的 `opener` 参数）。
///
/// 不带任何配对 token：Gitee 只认地址，把电脑端的 token 发出去是没必要的风险。
DownloadOpener httpDownloadOpener(
  http.Client client, {
  Duration timeout = const Duration(seconds: 20),
}) => (String url, {int from = 0}) async {
  final uri = Uri.tryParse(url);
  if (uri == null || uri.scheme.toLowerCase() != 'https') {
    throw UpdateException('url', '安装包地址不是 https，已停止下载。');
  }
  final request = http.Request('GET', uri)..headers['Accept'] = '*/*';
  if (from > 0) request.headers['Range'] = 'bytes=$from-';
  final http.StreamedResponse response;
  try {
    response = await client.send(request).timeout(timeout);
  } on TimeoutException {
    throw UpdateException('network', '下载超时，检查网络后点「重试」。');
  }
  // 411/416 = 续传位置不对：按 0 重下由上层处理，这里只挡真正的错误
  if (response.statusCode >= 400 && response.statusCode != 416) {
    throw UpdateException('http', '下载失败（HTTP ${response.statusCode}），请稍后点「重试」。');
  }
  return response;
};
