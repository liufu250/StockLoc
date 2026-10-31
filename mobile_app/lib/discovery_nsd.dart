import 'dart:async';
import 'dart:io';

import 'package:flutter/foundation.dart';
import 'package:nsd/nsd.dart' as nsd;

import 'discovery.dart';

/// 用系统 NsdManager（`nsd` 插件）发现 `_stockloc._tcp`。
///
/// 为什么选它（另一条路是 `multicast_dns` 自己解 PTR/SRV/TXT）：
/// - `nsd_android` 在 `startDiscovery` 里自己 acquire 了
///   `WifiManager.MulticastLock`（见插件的 NsdAndroidPlugin），Android 12 及以下
///   收 mDNS 回包也不会被省电策略丢包；`multicast_dns` 只有裸 UDP socket，
///   要自己补 MulticastLock 才能稳定收到；
/// - 解析交给系统的 mdnsd：拿到的是解析好的 host / port / TXT，不用自己拼 DNS 包，
///   也不用处理分片、PTR 多次返回、A 记录缺失这些坑；
/// - 代价：manifest 必须声明 `CHANGE_WIFI_MULTICAST_STATE`，否则插件直接抛
///   `securityIssue`（我们把它兜成「没找到」）。
///
/// 降级路径：如果某台机器上 NsdManager 返回不了 TXT（个别 ROM），`serverFromService`
/// 会用实例名 `StockLoc-<短id>` 兜底认人；如果连服务都发现不到（例如系统 mdnsd
/// 被禁用），把 [DiscoveryEngine] 换成基于 `multicast_dns` 的实现
/// （`MulticastDnsOneShotClient` 取 PTR → SRV → TXT），其余代码不用动。
class NsdDiscoveryEngine implements DiscoveryEngine {
  @override
  Future<List<DiscoveredServer>> discover({
    String? untilId,
    Duration? window,
  }) async {
    final collected = <DiscoveredServer>[];
    nsd.Discovery? discovery;
    void harvest() {
      for (final service in discovery?.services ?? const <nsd.Service>[]) {
        final server = _convert(service);
        if (server != null) collected.add(server);
      }
    }

    try {
      discovery = await nsd.startDiscovery(kStockLocServiceType);
    } catch (error) {
      // 系统不让用 mDNS（缺权限 / mdnsd 起不来）：当成没找到，页面会给排查提示。
      debugPrint('mDNS 发现起不来：$error');
      return const [];
    }

    discovery.addListener(harvest);
    try {
      final deadline = DateTime.now().add(window ?? kDiscoverWindow);
      while (DateTime.now().isBefore(deadline)) {
        await Future<void>.delayed(const Duration(milliseconds: 150));
        harvest();
        final want = untilId?.trim() ?? '';
        if (want.isNotEmpty && pickServer(collected, want) != null) break;
      }
    } finally {
      discovery.removeListener(harvest);
      try {
        await nsd.stopDiscovery(discovery);
      } catch (error) {
        debugPrint('停止 mDNS 发现失败：$error');
      }
    }
    return normalizeServers(collected);
  }

  DiscoveredServer? _convert(nsd.Service service) => serverFromService(
        instanceName: service.name ?? '',
        host: service.host,
        port: service.port,
        txt: service.txt ?? const {},
        addresses: [
          for (final address in service.addresses ?? const <InternetAddress>[])
            address.address,
        ],
      );
}
