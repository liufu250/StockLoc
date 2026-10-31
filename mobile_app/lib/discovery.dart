/// mDNS 发现同一网段里跑 StockLoc 的电脑（`_stockloc._tcp`）。
///
/// 这个文件是纯 Dart（不 import 插件）：模型、TXT 解析、以及「哪台是我那台」
/// 的判断都能直接单测；真正调 NsdManager 的实现在 `discovery_nsd.dart`。
///
/// 服务端广播的形态（见服务端契约）：
/// - 类型 `_stockloc._tcp.local.`，实例名 `StockLoc-<短id>`
/// - TXT：`id=<server_id 16位hex>`、`name=<电脑显示名>`、`scheme=http|https`、
///   `ver=1`、`path=/`
/// - SRV 端口就是实际端口；主机名随电脑的 IP 变化
library;

import 'dart:convert';

/// 服务类型（两端约定）。
const String kStockLocServiceType = '_stockloc._tcp';

/// 一次发现的收集窗口：mDNS 一轮查询 + 逐条解析，2.5 秒在局域网里够用。
const Duration kDiscoverWindow = Duration(milliseconds: 2500);

/// 一台在局域网里广播自己的 StockLoc 电脑。
///
/// 同一台电脑换 IP / 换端口后，`origin` 会变，但 [id]（= 服务端 `server_id`）
/// 不变 —— 认人只看 [id]，[origin] 只当“现在该往哪儿连”。
class DiscoveredServer {
  const DiscoveredServer({
    required this.id,
    required this.name,
    required this.host,
    required this.port,
    this.scheme = 'http',
    this.path = '/',
    this.addresses = const [],
    this.instanceId = '',
  });

  /// TXT `id`：16 位 hex，与服务端 `/api/health` 的 `server_id` 相同。
  /// 空 = 没读到 TXT（个别机型 NsdManager 不返回属性）。
  final String id;

  /// 给人看的电脑名：TXT `name`，没有就用实例名。
  final String name;

  /// 连接用的主机（优先 IPv4 地址，其次 SRV 里的主机名）。
  final String host;

  final int port;

  /// TXT `scheme`，只认 `https`，其余一律 `http`。
  final String scheme;

  /// TXT `path`，默认 `/`。拼接口路径时用不上，只是留着对齐契约。
  final String path;

  /// mDNS 解析出来的所有地址（可能为空）。
  final List<String> addresses;

  /// 实例名 `StockLoc-<短id>` 里的短 id；不是这个形状就是空串。
  final String instanceId;

  /// 写进 `session.baseUrl` 的 origin：`scheme://host:port`。
  String get origin => Uri(scheme: scheme, host: host, port: port).toString();

  /// `host:port`，列表里显示用。
  String get hostLabel => '$host:$port';

  /// 列表里显示的短 id：前 6 位足够区分同一网段的两三台。
  String get shortId {
    if (id.isEmpty) return instanceId.isEmpty ? '未知 id' : instanceId;
    return id.length <= 6 ? id : id.substring(0, 6);
  }

  /// 是不是 [serverId] 那台电脑。
  ///
  /// TXT 没读到 id 时用实例名里的短 id 兜底（只在短 id 是 server_id 前缀时认），
  /// 这样老机型少一条 TXT 也能认回自己那台，且不会认错成别人的。
  bool matches(String serverId) {
    final want = serverId.trim().toLowerCase();
    if (want.isEmpty) return false;
    if (id.isNotEmpty) return id.trim().toLowerCase() == want;
    final short = instanceId.trim().toLowerCase();
    return short.isNotEmpty && want.startsWith(short);
  }

  @override
  String toString() => 'DiscoveredServer($name, $origin, id=$id)';
}

/// TXT 记录：`{key: 原始字节}` → `{key: 文本}`。
///
/// 值不是合法 UTF-8 时按可读字符兜底，绝不抛：发现流程不该因为一台设备的
/// 脏 TXT 整个失败。
Map<String, String> decodeTxtRecords(Map<String, List<int>?> raw) {
  final out = <String, String>{};
  raw.forEach((key, value) {
    if (value == null) {
      out[key] = '';
      return;
    }
    out[key] = utf8.decode(value, allowMalformed: true).trim();
  });
  return out;
}

/// 连接用的主机：优先 IPv4（Android 的 NsdManager 直接给 IP），
/// 其次不带 zone 的 IPv6，最后才是 SRV 里的主机名。
String pickHost({required List<String> addresses, String? fallback}) {
  for (final address in addresses) {
    if (_ipv4Re.hasMatch(address)) return address;
  }
  for (final address in addresses) {
    if (address.contains(':') && !address.contains('%')) return address;
  }
  return (fallback ?? '').trim();
}

final RegExp _ipv4Re = RegExp(r'^\d{1,3}(\.\d{1,3}){3}$');

/// 把一条已解析的 mDNS 服务变成 [DiscoveredServer]。
///
/// [port] 为空或非法、拿不到主机时返回 null —— 连不上的条目不该进列表，
/// 否则用户点了只会得到一句「连不上电脑」。
DiscoveredServer? serverFromService({
  required String instanceName,
  required String? host,
  required int? port,
  Map<String, List<int>?> txt = const {},
  List<String> addresses = const [],
}) {
  if (port == null || port <= 0 || port > 65535) return null;
  final connectHost = pickHost(addresses: addresses, fallback: host);
  if (connectHost.isEmpty) return null;
  final record = decodeTxtRecords(txt);
  final scheme = (record['scheme'] ?? '').toLowerCase() == 'https'
      ? 'https'
      : 'http';
  final path = (record['path'] ?? '').isEmpty ? '/' : record['path']!;
  final name = (record['name'] ?? '').isEmpty
      ? (instanceName.trim().isEmpty ? connectHost : instanceName.trim())
      : record['name']!;
  return DiscoveredServer(
    id: (record['id'] ?? '').trim(),
    name: name,
    host: connectHost,
    port: port,
    scheme: scheme,
    path: path.startsWith('/') ? path : '/$path',
    addresses: List<String>.unmodifiable(addresses),
    instanceId: instanceShortId(instanceName),
  );
}

/// 实例名 `StockLoc-<短id>` → 短 id；不是这个形状返回空串。
String instanceShortId(String instanceName) {
  final match =
      RegExp(r'^stockloc-([0-9a-f]+)$', caseSensitive: false).firstMatch(
    instanceName.trim(),
  );
  return match?.group(1)?.toLowerCase() ?? '';
}

/// 去掉重复条目：Android 的 NsdManager 会把同一台报好几次，同一台电脑也可能
/// 通过两个地址（有线 + 无线）同时出现。
///
/// 有 id 的按 id 合并，没 id 的按 origin 合并，顺序保持发现顺序。
List<DiscoveredServer> normalizeServers(Iterable<DiscoveredServer> raw) {
  final seen = <String>{};
  final out = <DiscoveredServer>[];
  for (final server in raw) {
    final key = server.id.isNotEmpty
        ? 'id:${server.id.toLowerCase()}'
        : 'origin:${server.origin}';
    if (seen.add(key)) out.add(server);
  }
  return out;
}

/// 在发现结果里挑出 [serverId] 那台电脑。
///
/// [serverId] 为空说明是 1.0.2 及更早配对的老会话（当时没存 server_id）：
/// 只有网段里**唯一**一台时才敢认，连上之后再用 `/api/health` 把 id 补上；
/// 多台就没法判断，交给用户选（也就等于要重新配对）。
DiscoveredServer? pickServer(
  Iterable<DiscoveredServer> servers,
  String serverId,
) {
  final list = servers.toList();
  final want = serverId.trim();
  if (want.isNotEmpty) {
    for (final server in list) {
      if (server.matches(want)) return server;
    }
    return null;
  }
  return list.length == 1 ? list.first : null;
}

/// 找局域网里的 StockLoc 电脑。
///
/// 实现可换（`NsdDiscoveryEngine` 走系统 NsdManager，测试里用假实现），
/// 上层只依赖这个接口。
abstract class DiscoveryEngine {
  /// 在 [window] 内收集广播；一旦看到 [untilId] 那台就提前收工。
  /// [window] 为空用 [kDiscoverWindow]。
  ///
  /// 发现不到就返回空列表，不抛异常：调用方按「电脑不在线」处理，
  /// 这是常态（电脑关机、没开手机访问、不在同一 Wi-Fi），不是错误。
  Future<List<DiscoveredServer>> discover({
    String? untilId,
    Duration? window,
  });
}
