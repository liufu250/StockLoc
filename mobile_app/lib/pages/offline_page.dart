import 'package:flutter/material.dart';

import '../theme.dart';
import '../widgets.dart';
import 'pair_page.dart';

/// 配过对、但这会儿连不上电脑（电脑关机 / 换了 Wi-Fi / 不在同一网段）。
///
/// 关键：**token 留着**。这一页只是「暂时连不上」，点「重试」会先用记下的
/// 地址再试一次，不行再 mDNS 找一轮同一台电脑；找不到也不会把配对冲掉。
class OfflinePage extends StatefulWidget {
  const OfflinePage({super.key});

  @override
  State<OfflinePage> createState() => _OfflinePageState();
}

class _OfflinePageState extends State<OfflinePage> {
  bool _busy = false;

  Future<void> _retry() async {
    if (_busy) return;
    final app = AppScope.read(context);
    setState(() => _busy = true);
    await app.retryConnect();
    if (!mounted) return;
    setState(() => _busy = false);
  }

  /// 明确换一台电脑：配对页预填当前地址，并说清楚会换掉旧配对。
  void _repair({String? baseUrl, String? notice}) {
    Navigator.of(context).push(
      MaterialPageRoute(
        builder: (_) => PairPage(
          initialBaseUrl: baseUrl,
          initialNotice: notice ??
              '重新配对会换掉这台手机原来的配对（电脑上那条旧设备记录还在，之后可以在电脑上吊销）。',
        ),
      ),
    );
  }

  @override
  Widget build(BuildContext context) {
    final app = AppScope.of(context);
    final session = app.session;
    final found = app.discovered;
    final reason =
        app.offlineReason ?? '电脑不在线（没在同一 Wi-Fi / StockLoc 没开手机访问）';

    return Scaffold(
      body: SafeArea(
        child: Center(
          child: SingleChildScrollView(
            padding: const EdgeInsets.fromLTRB(18, 26, 18, 26),
            child: ConstrainedBox(
              constraints: const BoxConstraints(maxWidth: 460),
              child: Column(
                crossAxisAlignment: CrossAxisAlignment.stretch,
                children: [
                  const BrandHeader(subtitle: '手机端 · 已配对，暂时连不上'),
                  const SizedBox(height: 20),
                  SectionCard(
                    title: '连不上电脑',
                    trailing: ConnBadge(conn: app.conn),
                    child: Column(
                      crossAxisAlignment: CrossAxisAlignment.start,
                      children: [
                        Row(
                          crossAxisAlignment: CrossAxisAlignment.start,
                          children: [
                            const Icon(Icons.wifi_off_rounded,
                                size: 17, color: AppColors.warn),
                            const SizedBox(width: 8),
                            Expanded(
                              child: Text(
                                reason,
                                style: const TextStyle(
                                  fontSize: 13,
                                  height: 1.5,
                                  fontWeight: FontWeight.w600,
                                  color: AppColors.warn,
                                ),
                              ),
                            ),
                          ],
                        ),
                        const SizedBox(height: 10),
                        if (session != null) ...[
                          KvRow(
                            label: '上次配对的',
                            value: session.serverName.isEmpty
                                ? '这台电脑'
                                : session.serverName,
                          ),
                          KvRow(label: '地址', value: session.baseUrl),
                          if (session.verified)
                            KvRow(
                              label: '电脑 ID',
                              value: session.serverId,
                              mono: true,
                            ),
                        ],
                        const SizedBox(height: 12),
                        Row(
                          children: [
                            Expanded(
                              child: OutlinedButton(
                                onPressed: _busy ? null : _retry,
                                child: Text(_busy ? '正在找…' : '重试'),
                              ),
                            ),
                            const SizedBox(width: 10),
                            Expanded(
                              child: FilledButton(
                                onPressed: _busy
                                    ? null
                                    : () => _repair(baseUrl: session?.baseUrl),
                                child: const Text('重新配对'),
                              ),
                            ),
                          ],
                        ),
                        const SizedBox(height: 6),
                        const Text(
                          '重试会先用记下的地址连一次，不行再用 mDNS 找一圈：'
                          '同一台电脑换了 IP 也能自己连回来，不用重新配对。',
                          style: TextStyle(
                              fontSize: 11.5,
                              height: 1.5,
                              color: AppColors.placeholder),
                        ),
                      ],
                    ),
                  ),
                  if (found.isNotEmpty) ...[
                    const SizedBox(height: 12),
                    SectionCard(
                      title: '同一网段的电脑（${found.length} 台）',
                      child: Column(
                        crossAxisAlignment: CrossAxisAlignment.start,
                        children: [
                          const Text(
                            '这些都不是你上次配对的那台。要连其中一台，得用它自己的配对码重新配对。',
                            style: TextStyle(
                                fontSize: 11.5,
                                height: 1.5,
                                color: AppColors.muted),
                          ),
                          const SizedBox(height: 10),
                          for (final server in found)
                            ServerTile(
                              server: server,
                              onTap: () => _repair(
                                baseUrl: server.origin,
                                notice: '「${server.name}」是另一台电脑：'
                                    '它不认你上次的 token，需要它自己的 6 位配对码。',
                              ),
                            ),
                        ],
                      ),
                    ),
                  ],
                  const SizedBox(height: 12),
                  const SectionCard(
                    title: '排查',
                    child: Text(
                      kDiscoveryHints,
                      style: TextStyle(
                          fontSize: 11.5, height: 1.7, color: AppColors.muted),
                    ),
                  ),
                ],
              ),
            ),
          ),
        ),
      ),
    );
  }
}
