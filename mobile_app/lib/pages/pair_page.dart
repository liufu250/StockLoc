import 'package:flutter/material.dart';
import 'package:flutter/services.dart';

import '../api.dart';
import '../discovery.dart';
import '../pair_uri.dart';
import '../theme.dart';
import '../widgets.dart';
import 'scan_page.dart';

/// 首次启动 / 被吊销 / 主动换电脑时的配对页（契约 §2.1、§2.2）。
///
/// 同一个网段里可能有好几台电脑跑 StockLoc，所以这一页既能扫码、能手输，
/// 也能「发现附近的电脑」直接挑一台 —— 名字 + 地址 + 短 id 三样都露出来。
class PairPage extends StatefulWidget {
  const PairPage({super.key, this.initialBaseUrl, this.initialNotice});

  /// 从离线页「换一台电脑」进来时预填的地址。
  final String? initialBaseUrl;

  /// 进来时顶上要显示的说明（例如「这是另一台电脑，需要它的配对码」）。
  final String? initialNotice;

  @override
  State<PairPage> createState() => _PairPageState();
}

class _PairPageState extends State<PairPage> {
  late final TextEditingController _baseCtrl;
  final _codeCtrl = TextEditingController();
  final _nameCtrl = TextEditingController(text: '我的手机');

  bool _busy = false;
  String? _error;
  String? _healthLine;

  /// 最近一次「发现附近的电脑」的结果；null = 还没点过。
  List<DiscoveredServer>? _found;

  @override
  void initState() {
    super.initState();
    _baseCtrl = TextEditingController(
      text: (widget.initialBaseUrl ?? '').trim().isEmpty
          ? 'http://stockloc.local:8760'
          : widget.initialBaseUrl!.trim(),
    );
  }

  @override
  void dispose() {
    _baseCtrl.dispose();
    _codeCtrl.dispose();
    _nameCtrl.dispose();
    super.dispose();
  }

  /// `GET /api/health`（公开，2 秒超时）——先确认地址对了，再浪费配对码。
  Future<void> _test() async {
    if (_baseCtrl.text.trim().isEmpty) {
      setState(() => _error = '先填服务器地址');
      return;
    }
    final app = AppScope.read(context);
    setState(() {
      _busy = true;
      _error = null;
      _healthLine = null;
    });
    try {
      final result = await app.probe(_baseCtrl.text.trim());
      if (!mounted) return;
      final health = result.health;
      setState(() {
        _baseCtrl.text = result.baseUrl;
        final who = health.serverName.isEmpty ? health.app : health.serverName;
        _healthLine = '已连上「$who」 · ${health.tls ? 'HTTPS' : '明文 HTTP'}'
            ' · ${health.needsPair ? '这台电脑还没有配对设备' : '已配对 ${health.paired} 台'}';
      });
    } on ApiException catch (e) {
      if (!mounted) return;
      setState(() => _error = friendlyError(e));
    } finally {
      if (mounted) setState(() => _busy = false);
    }
  }

  /// 发现附近的电脑（mDNS `_stockloc._tcp`）。发现不到时给排查清单。
  Future<void> _discover() async {
    if (_busy) return;
    final app = AppScope.read(context);
    setState(() => _error = null);
    final found = await app.discover();
    if (!mounted) return;
    setState(() => _found = found);
  }

  /// 点了列表里的一台：地址填好，顺手测一下连通性。
  Future<void> _useServer(DiscoveredServer server) async {
    setState(() {
      _baseCtrl.text = server.origin;
      _error = null;
      _healthLine = null;
    });
    await _test();
  }

  /// `POST /api/pair` → token + server_id 存 secure storage → 进主界面
  ///
  /// [fromScan]：地址与码是扫码填进来的。此时配对码相关的失败（过期 / 不对 /
  /// 试错锁住）统一提示「去电脑上换一个再扫」，因为用户手上没有码可核对。
  Future<void> _pair({bool fromScan = false}) async {
    final app = AppScope.read(context);
    final code = _codeCtrl.text.replaceAll(RegExp(r'\D'), '');
    if (code.length != 6) {
      setState(() => _error = '配对码是电脑上显示的 6 位数字');
      return;
    }
    if (_baseCtrl.text.trim().isEmpty) {
      setState(() => _error = '先填服务器地址');
      return;
    }
    setState(() {
      _busy = true;
      _error = null;
    });
    try {
      await app.pair(
        baseUrl: _baseCtrl.text.trim(),
        code: code,
        deviceName: _nameCtrl.text,
      );
    } on ApiException catch (e) {
      if (!mounted) return;
      setState(() => _error = fromScan ? _scanPairError(e) : friendlyError(e));
    } catch (e) {
      if (!mounted) return;
      setState(() => _error = '配对失败：$e');
    } finally {
      if (mounted) setState(() => _busy = false);
    }
  }

  /// 扫码进来的配对失败：码不对/过期/锁住都当成「码过期了，重扫一张」。
  /// 设备上限、连不上电脑照旧给各自的说明。
  String _scanPairError(ApiException e) {
    const expiredCodes = {'pair_invalid', 'pair_expired', 'pair_locked'};
    const expiredStatuses = {401, 410, 423, 429};
    final expired = expiredCodes.contains(e.code) ||
        (e.status != null && expiredStatuses.contains(e.status));
    if (expired) return '配对码可能已过期，请在电脑上点「换一个」再扫。';
    return friendlyError(e);
  }

  /// 扫码 → 解析成功就填表单并直接配对；失败留在本页，已填内容不清。
  Future<void> _scan() async {
    if (_busy) return;
    final target = await Navigator.of(context).push<PairTarget>(
      MaterialPageRoute(
        builder: (_) => const ScanPage(),
        fullscreenDialog: true,
      ),
    );
    if (target == null || !mounted) return;
    _baseCtrl.text = target.baseUrl;
    _codeCtrl.text = target.code;
    await _pair(fromScan: true);
  }

  @override
  Widget build(BuildContext context) {
    final app = AppScope.of(context);
    final found = _found;
    final notice = widget.initialNotice ?? app.notice;
    return Scaffold(
      body: SafeArea(
        child: Center(
          child: SingleChildScrollView(
            padding: const EdgeInsets.fromLTRB(18, 8, 18, 26),
            child: ConstrainedBox(
              constraints: const BoxConstraints(maxWidth: 460),
              child: Column(
                crossAxisAlignment: CrossAxisAlignment.stretch,
                children: [
                  Row(
                    children: [
                      IconButton(
                        tooltip: '返回',
                        onPressed: () => Navigator.of(context).maybePop(),
                        icon: const Icon(Icons.arrow_back_rounded, size: 20),
                      ),
                    ],
                  ),
                  const BrandHeader(),
                  const SizedBox(height: 20),
                  if (notice != null) ...[
                    _Notice(text: notice),
                    const SizedBox(height: 12),
                  ],
                  SectionCard(
                    title: '连接电脑',
                    child: Column(
                      children: [
                        LabeledField(
                          label: '服务器地址',
                          hint: '电脑上「设置 → 手机访问…」显示的地址与端口；点「扫码配对」会自动填好，'
                              '也可以从下面「发现附近的电脑」里挑一台。',
                          child: TextField(
                            controller: _baseCtrl,
                            keyboardType: TextInputType.url,
                            autocorrect: false,
                            enableSuggestions: false,
                            style: const TextStyle(fontSize: 14),
                            decoration: const InputDecoration(
                              hintText: 'http://192.168.1.5:8760',
                            ),
                          ),
                        ),
                        const SizedBox(height: 10),
                        OutlinedButton.icon(
                          onPressed: _busy || app.discovering ? null : _discover,
                          style: OutlinedButton.styleFrom(
                            minimumSize: const Size.fromHeight(40),
                            foregroundColor: AppColors.accent,
                            side: const BorderSide(color: AppColors.accentLine),
                            textStyle: const TextStyle(
                                fontSize: 13.5, fontWeight: FontWeight.w600),
                          ),
                          icon: app.discovering
                              ? const SizedBox(
                                  width: 14,
                                  height: 14,
                                  child: CircularProgressIndicator(
                                    strokeWidth: 2,
                                    color: AppColors.accent,
                                  ),
                                )
                              : const Icon(Icons.wifi_find_rounded, size: 18),
                          label: Text(
                              app.discovering ? '正在找附近的电脑…' : '发现附近的电脑'),
                        ),
                        if (found != null) ...[
                          const SizedBox(height: 10),
                          if (found.isEmpty)
                            const Text(
                              kDiscoveryHints,
                              style: TextStyle(
                                  fontSize: 11.5,
                                  height: 1.6,
                                  color: AppColors.muted),
                            )
                          else ...[
                            const Text(
                              '点一台电脑，地址自动填好',
                              style: TextStyle(
                                  fontSize: 11.5, color: AppColors.placeholder),
                            ),
                            const SizedBox(height: 8),
                            for (final server in found)
                              ServerTile(
                                server: server,
                                highlight: server.id.isNotEmpty &&
                                    server.id == app.session?.serverId,
                                onTap:
                                    _busy ? null : () => _useServer(server),
                              ),
                          ],
                        ],
                        const SizedBox(height: 6),
                        LabeledField(
                          label: '配对码',
                          child: TextField(
                            controller: _codeCtrl,
                            keyboardType: TextInputType.number,
                            maxLength: 6,
                            inputFormatters: [
                              FilteringTextInputFormatter.digitsOnly,
                            ],
                            textAlign: TextAlign.center,
                            style: const TextStyle(
                              fontSize: 22,
                              fontWeight: FontWeight.w700,
                              letterSpacing: 8,
                            ),
                            decoration: const InputDecoration(
                              counterText: '',
                              hintText: '6 位数字',
                              hintStyle: TextStyle(
                                fontSize: 15,
                                fontWeight: FontWeight.w400,
                                color: AppColors.placeholder,
                              ),
                            ),
                          ),
                        ),
                        const SizedBox(height: 8),
                        LabeledField(
                          label: '本机名字',
                          hint: '电脑面板用它区分不同的手机。',
                          child: TextField(
                            controller: _nameCtrl,
                            maxLength: 32,
                            style: const TextStyle(fontSize: 14),
                            decoration: const InputDecoration(
                              counterText: '',
                              hintText: '我的手机',
                            ),
                          ),
                        ),
                        const SizedBox(height: 6),
                        OutlinedButton.icon(
                          onPressed: _busy ? null : _scan,
                          style: OutlinedButton.styleFrom(
                            foregroundColor: AppColors.accent,
                            side: const BorderSide(color: AppColors.accentLine),
                          ),
                          icon: const Icon(Icons.qr_code_scanner_rounded,
                              size: 18),
                          label: const Text('扫码配对'),
                        ),
                      ],
                    ),
                  ),
                  const SizedBox(height: 16),
                  Row(
                    children: [
                      Expanded(
                        child: OutlinedButton(
                          onPressed: _busy ? null : _test,
                          child: const Text('测试连接'),
                        ),
                      ),
                      const SizedBox(width: 10),
                      Expanded(
                        child: FilledButton(
                          onPressed: _busy ? null : _pair,
                          child: _busy
                              ? const SizedBox(
                                  width: 18,
                                  height: 18,
                                  child: CircularProgressIndicator(
                                    strokeWidth: 2,
                                    color: Colors.white,
                                  ),
                                )
                              : const Text('配对'),
                        ),
                      ),
                    ],
                  ),
                  if (_healthLine != null) ...[
                    const SizedBox(height: 12),
                    Row(
                      children: [
                        const Icon(Icons.check_circle_rounded,
                            size: 15, color: AppColors.ok),
                        const SizedBox(width: 6),
                        Expanded(
                          child: Text(
                            _healthLine!,
                            style: const TextStyle(
                                fontSize: 12.5, color: AppColors.ok),
                          ),
                        ),
                      ],
                    ),
                  ],
                  if (_error != null) ...[
                    const SizedBox(height: 12),
                    Text(
                      _error!,
                      style: const TextStyle(fontSize: 12.5, color: AppColors.danger),
                    ),
                  ],
                  const SizedBox(height: 22),
                  const Text(
                    '配对说明\n'
                    '· 手机与电脑要连同一个 Wi-Fi（访客网络通常不行）\n'
                    '· 扫一次就够了：token 与电脑的 id 都存在本机，下次打开自动连回同一台\n'
                    '· 电脑换了 IP 也不要紧，App 会自己找到它\n'
                    '· 扫不了就手打：配对码在电脑上生成，180 秒内有效，用过一次就失效\n'
                    '· 地址走明文 HTTP：电脑面板上显示什么就填什么',
                    style: TextStyle(
                        fontSize: 12, height: 1.7, color: AppColors.muted),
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

class _Notice extends StatelessWidget {
  const _Notice({required this.text});

  final String text;

  @override
  Widget build(BuildContext context) {
    return Container(
      padding: const EdgeInsets.all(12),
      decoration: BoxDecoration(
        color: AppColors.warnBg,
        borderRadius: BorderRadius.circular(kRadiusSmall),
      ),
      child: Row(
        crossAxisAlignment: CrossAxisAlignment.start,
        children: [
          const Icon(Icons.info_outline_rounded, size: 16, color: AppColors.warn),
          const SizedBox(width: 8),
          Expanded(
            child: Text(
              text,
              style: const TextStyle(
                  fontSize: 12.5, height: 1.5, color: AppColors.warn),
            ),
          ),
        ],
      ),
    );
  }
}
