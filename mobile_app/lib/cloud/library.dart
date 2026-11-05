import 'dart:convert';

import 'config.dart';
import 'dav_client.dart';

/// 登录校验 / 建库的结果。
class LibraryInfo {
  const LibraryInfo({
    required this.library,
    this.created = false,
    this.manifestCreated = false,
  });

  final String library;
  final bool created;
  final bool manifestCreated;
}

/// 库目录（相对 WebDAV 根）：`stockloc/<库>`。
String libraryRoot(String library) => '$kDavRoot/${normalizeLibrary(library)}';

String manifestPath(String library) => '${libraryRoot(library)}/manifest.json';

/// 登录 = 验证这组凭证能读写 `stockloc/<库>/`：
///
/// 1. `PROPFIND stockloc/<库>/`（Depth 0）—— 目录在不在；
/// 2. 404 / 409 → `MKCOL` 逐级建库（`stockloc` → `stockloc/<库>`）；
/// 3. `GET manifest.json` —— 没有就 `PUT {"v":1,"devices":{}}`，
///    带 `If-None-Match: *`；412 说明另一台设备同时建好了，视为成功。
///
/// 账号 / 应用密码不对、429、网络错误都由 [DavClient] 抛出 [DavException]，
/// 调用方用 [davFriendly] 翻成中文。
Future<LibraryInfo> ensureLibrary(DavApi client, String library) async {
  final name = normalizeLibrary(library);
  final error = validateLibrary(name);
  if (error != null) throw ArgumentError(error);
  final root = libraryRoot(name);
  final manifest = manifestPath(name);

  var created = false;
  try {
    await client.propfind(root, depth: 0);
  } on DavException catch (exception) {
    // 目标还不存在时两种服务端答法都要当「没建过」：RFC 的 404，以及坚果云在
    // 父目录 `stockloc` 也缺失时回的 409（AncestorsNotFound）。逐级 MKCOL 会先
    // 补上父目录，再建库目录。
    if (exception.status != 404 && exception.status != 409) rethrow;
    await client.ensureCollection(root);
    created = true;
  }

  var manifestCreated = false;
  try {
    await client.get(manifest);
  } on DavException catch (exception) {
    if (exception.status != 404) rethrow;
    final body = utf8.encode(jsonEncode({'v': 1, 'devices': {}}));
    try {
      await client.put(manifest, body, ifNoneMatch: true);
      manifestCreated = true;
    } on DavException catch (conflict) {
      // 412：另一台设备刚好同时建好了；409 在个别服务器上表示「目标已存在」。
      if (conflict.status != 412 && conflict.status != 409) rethrow;
    }
  }

  return LibraryInfo(
    library: name,
    created: created,
    manifestCreated: manifestCreated,
  );
}
