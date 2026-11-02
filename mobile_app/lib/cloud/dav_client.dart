import 'dart:async';
import 'dart:convert';
import 'dart:io';

import 'package:http/http.dart' as http;
import 'package:xml/xml.dart';

/// WebDAV 传输层（只用 `http` + `xml`，不引不维护的 `webdav_client`）。
///
/// 本 App 只需要五件事：列目录、读文件、写文件、原子改名、建目录。
/// 不做 PROPPATCH / LOCK / Range —— 坚果云支持的部分刚好覆盖这些。
///
/// 路径一律相对 [baseUrl]，逐段 percent-encode（库标识可能是中文，虽然界面
/// 只允许 `[a-z0-9_-]`，但桌面端可能建过中文库）。
class DavClient implements DavApi {
  DavClient({
    required String baseUrl,
    this.username = '',
    this.password = '',
    http.Client? client,
    this.timeout = const Duration(seconds: 20),
  })  : baseUrl = _normalizeBase(baseUrl),
        _client = client ?? http.Client(),
        _ownClient = client == null;

  @override
  final String baseUrl;
  final String username;
  final String password;
  final Duration timeout;

  final http.Client _client;
  final bool _ownClient;

  /// 进程内已经确认存在的目录，省掉每轮重复 MKCOL。
  final Set<String> _made = {};

  static String _normalizeBase(String value) {
    var text = value.trim();
    if (text.isEmpty) throw ArgumentError('WebDAV 地址不能为空');
    if (!text.endsWith('/')) text += '/';
    return text;
  }

  /// 把相对路径拼到 baseUrl 上；[collection] 为真时补结尾斜杠。
  @override
  Uri url(String rel, {bool collection = false}) {
    final base = Uri.parse(baseUrl);
    final segments = <String>[
      ...base.pathSegments.where((part) => part.isNotEmpty),
      ...rel.split('/').where((part) => part.isNotEmpty),
      if (collection) '',
    ];
    return Uri(
      scheme: base.scheme,
      userInfo: base.userInfo,
      host: base.host,
      port: base.hasPort ? base.port : null,
      pathSegments: segments,
    );
  }

  /// PROPFIND 的 href → 相对 baseUrl 的路径（不含首尾斜杠）。
  String relativeHref(String href) {
    final target = Uri.tryParse(href);
    if (target == null) return '';
    final base = Uri.parse(baseUrl);
    final targetParts = target.pathSegments.where((part) => part.isNotEmpty).toList();
    final baseParts = base.pathSegments.where((part) => part.isNotEmpty).toList();
    var index = 0;
    while (index < baseParts.length &&
        index < targetParts.length &&
        baseParts[index].toLowerCase() == targetParts[index].toLowerCase()) {
      index++;
    }
    return targetParts.skip(index).join('/');
  }

  @override
  Future<List<DavEntry>> propfind(String rel, {int depth = 1}) async {
    final body = utf8.encode(
      '<?xml version="1.0" encoding="utf-8"?>'
      '<d:propfind xmlns:d="DAV:"><d:prop>'
      '<d:resourcetype/><d:getcontentlength/><d:getetag/>'
      '</d:prop></d:propfind>',
    );
    final response = await _send(
      'PROPFIND',
      url(rel, collection: true),
      body: body,
      headers: {
        'Depth': '$depth',
        'Content-Type': 'application/xml; charset="utf-8"',
      },
    );
    return _parseMultistatus(response.body);
  }

  List<DavEntry> _parseMultistatus(List<int> bytes) {
    final XmlDocument doc;
    try {
      doc = XmlDocument.parse(utf8.decode(bytes, allowMalformed: true));
    } on XmlException catch (error) {
      throw DavException(
        '服务器返回的目录列表看不懂：$error',
        retryable: true,
      );
    }
    final entries = <DavEntry>[];
    for (final response in _local(doc, 'response')) {
      final href = _local(response, 'href').firstOrNull?.innerText.trim() ?? '';
      if (href.isEmpty) continue;
      final path = relativeHref(href);
      final collection = _local(response, 'collection').isNotEmpty;
      final lengthText =
          _local(response, 'getcontentlength').firstOrNull?.innerText.trim() ?? '';
      final etag = _local(response, 'getetag').firstOrNull?.innerText.trim() ?? '';
      entries.add(DavEntry(
        href: path,
        name: path.split('/').last,
        isDir: collection,
        size: int.tryParse(lengthText) ?? 0,
        etag: etag.replaceAll('"', ''),
      ));
    }
    return entries;
  }

  static Iterable<XmlElement> _local(XmlNode node, String name) =>
      node.descendants.whereType<XmlElement>().where(
            (element) => element.name.local == name,
          );

  @override
  Future<List<int>> get(String rel) async {
    final response = await _send('GET', url(rel));
    return response.body;
  }

  @override
  Future<void> put(
    String rel,
    List<int> data, {
    bool ifNoneMatch = false,
  }) async {
    await _send(
      'PUT',
      url(rel),
      body: data,
      headers: {
        'Content-Type': 'application/octet-stream',
        if (ifNoneMatch) 'If-None-Match': '*',
      },
    );
  }

  @override
  Future<void> move(
    String source,
    String destination, {
    bool overwrite = false,
  }) async {
    await _send(
      'MOVE',
      url(source),
      headers: {
        'Destination': url(destination).toString(),
        'Overwrite': overwrite ? 'T' : 'F',
      },
    );
  }

  @override
  Future<void> mkcol(String rel) async {
    try {
      await _send('MKCOL', url(rel, collection: true));
    } on DavException catch (error) {
      // RFC 4918：目标已存在时 MKCOL 返回 405；有的服务器返回 301。
      if (error.status == 405 || error.status == 301) return;
      rethrow;
    }
  }

  @override
  Future<void> ensureCollection(String rel) async {
    final parts = rel.split('/').where((part) => part.isNotEmpty).toList();
    for (var index = 1; index <= parts.length; index++) {
      final sub = parts.take(index).join('/');
      if (_made.contains(sub)) continue;
      await mkcol(sub);
      _made.add(sub);
    }
  }

  @override
  Future<void> delete(String rel) async {
    try {
      await _send('DELETE', url(rel));
    } on DavException catch (error) {
      if (error.status == 404) return;
      rethrow;
    }
  }

  Future<_Response> _send(
    String method,
    Uri target, {
    List<int>? body,
    Map<String, String>? headers,
  }) async {
    final request = http.Request(method, target);
    request.headers['User-Agent'] = 'StockLoc/1.1 (Flutter; WebDAV)';
    if (username.isNotEmpty || password.isNotEmpty) {
      request.headers['Authorization'] =
          'Basic ${base64Encode(utf8.encode('$username:$password'))}';
    }
    request.headers.addAll(headers ?? const {});
    if (body != null) request.bodyBytes = body;
    try {
      final streamed = await _client.send(request).timeout(timeout);
      final bytes = await streamed.stream.toBytes().timeout(timeout);
      final response = _Response(streamed.statusCode, bytes);
      if (response.status >= 200 && response.status < 300) return response;
      throw DavException(
        '$method ${target.path} → HTTP ${response.status}'
        '${response.text.isEmpty ? '' : '：${_short(response.text)}'}',
        status: response.status,
        retryable:
            response.status == 408 ||
            response.status == 425 ||
            response.status == 429 ||
            response.status >= 500,
      );
    } on DavException {
      rethrow;
    } on TimeoutException {
      throw DavException('$method ${target.path} 超时', isNetwork: true);
    } on SocketException catch (error) {
      throw DavException(
        '$method ${target.path} 连不上：${error.message}',
        isNetwork: true,
      );
    } on HandshakeException catch (error) {
      throw DavException(
        '$method ${target.path} TLS 握手失败：${error.message}',
        isNetwork: true,
      );
    } on http.ClientException catch (error) {
      throw DavException(
        '$method ${target.path} 网络错误：${error.message}',
        isNetwork: true,
      );
    } on FormatException catch (error) {
      throw DavException(
        '$method ${target.path} 地址不合法：${error.message}',
        isNetwork: true,
      );
    }
  }

  static String _short(String text) =>
      text.length <= 1000 ? text : '${text.substring(0, 1000)}…';

  void close() {
    if (_ownClient) _client.close();
  }
}

abstract class DavApi {
  String get baseUrl;

  Uri url(String rel, {bool collection = false});

  Future<List<DavEntry>> propfind(String rel, {int depth = 1});

  Future<List<int>> get(String rel);

  Future<void> put(String rel, List<int> data, {bool ifNoneMatch = false});

  Future<void> move(String source, String destination, {bool overwrite = false});

  Future<void> mkcol(String rel);

  Future<void> ensureCollection(String rel);

  Future<void> delete(String rel);
}

class DavEntry {
  const DavEntry({
    required this.href,
    required this.name,
    required this.isDir,
    this.size = 0,
    this.etag = '',
  });

  final String href;
  final String name;
  final bool isDir;
  final int size;
  final String etag;
}

/// 传输层错误。`status == 0` 表示根本没拿到 HTTP 响应（网络 / 超时 / TLS）。
class DavException implements Exception {
  DavException(
    this.message, {
    this.status = 0,
    this.isNetwork = false,
    this.retryable = false,
  });

  final String message;
  final int status;
  final bool isNetwork;
  final bool retryable;

  bool get isAuth => status == 401 || status == 403;

  @override
  String toString() => message;
}

class _Response {
  _Response(this.status, this.body);

  final int status;
  final List<int> body;

  String get text => utf8.decode(body, allowMalformed: true).trim();
}

/// 把传输错误翻成界面上的中文（登录页 / 状态条共用）。
String davFriendly(DavException error) {
  if (error.isNetwork) return '连不上坚果云，检查手机网络后重试。';
  switch (error.status) {
    case 401:
    case 403:
      return '账号或应用密码不对。请填坚果云「安全 → 第三方应用管理」里的应用密码，'
          '不是登录密码。';
    case 404:
      return '坚果云上找不到这个库，稍后会自动重建。';
    case 409:
    case 412:
      return '库里刚被别的设备改过，正在自动重试。';
    case 429:
      return '坚果云请求太频繁，请稍等一会儿再试。';
    case 507:
      return '坚果云空间不够了，清理网盘后再试。';
  }
  if (error.status >= 500) return '坚果云暂时不可用，稍后再试。';
  return '同步服务出错（HTTP ${error.status}），稍后再试。';
}
