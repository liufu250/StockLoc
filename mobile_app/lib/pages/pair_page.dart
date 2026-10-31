import 'package:flutter/material.dart';
import 'package:flutter/services.dart';

import '../api.dart';
import '../theme.dart';
import '../widgets.dart';

/// 首次启动 / 被吊销后的配对页（契约 §2.1、§2.2）。
class PairPage extends StatefulWidget {
  const PairPage({super.key});

  @override
  State<PairPage> createState() => _PairPageState();
}

class _PairPageState extends State<PairPage> {
  final _baseCtrl = TextEditingController(text: 'http://stockloc.local:8760');
  final _codeCtrl = TextEditingController();
  final _nameCtrl = TextEditingController(text: '我的手机');

  bool _busy = false;
  String? _error;
  String? _healthLine;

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
    setState(() {
      _busy = true;
      _error = null;
      _healthLine = null;
    });
    try {
      final client = ApiClient(baseUrl: _baseCtrl.text.trim());
      final health = await client.health();
      if (!mounted) return;
      setState(() {
        _baseCtrl.text = client.baseUrl;
        _healthLine = '已连上 ${health.app} ${health.appVersion}'
            ' · ${health.tls ? 'HTTPS' : '明文 HTTP'}'
            ' · ${health.needsPair ? '这台电脑还没有配对设备' : '已配对 ${health.paired} 台'}';
      });
    } on ApiException catch (e) {
      if (!mounted) return;
      setState(() => _error = friendlyError(e));
    } finally {
      if (mounted) setState(() => _busy = false);
    }
  }

  /// `POST /api/pair` → token 存 secure storage → 进主界面
  Future<void> _pair() async {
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
      setState(() => _error = friendlyError(e));
    } catch (e) {
      if (!mounted) return;
      setState(() => _error = '配对失败：$e');
    } finally {
      if (mounted) setState(() => _busy = false);
    }
  }

  @override
  Widget build(BuildContext context) {
    final app = AppScope.of(context);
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
                  const _Brand(),
                  const SizedBox(height: 20),
                  if (app.notice != null) ...[
                    _Notice(text: app.notice!),
                    const SizedBox(height: 12),
                  ],
                  SectionCard(
                    title: '连接电脑',
                    child: Column(
                      children: [
                        LabeledField(
                          label: '服务器地址',
                          hint: '电脑上「设置 → 手机访问…」显示的地址与端口；也可以手输 IP:端口。',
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
                        const SizedBox(height: 14),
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
                    '· 配对码在电脑上生成，180 秒内有效，用过一次就失效\n'
                    '· 地址走明文 HTTP：电脑面板上显示什么就填什么\n'
                    '· 配对后 token 加密存在本机，下次打开直接进主界面',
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

class _Brand extends StatelessWidget {
  const _Brand();

  @override
  Widget build(BuildContext context) {
    return Row(
      children: [
        Container(
          width: 46,
          height: 46,
          decoration: BoxDecoration(
            color: AppColors.accent,
            borderRadius: BorderRadius.circular(12),
          ),
          child: const Icon(Icons.inventory_2_outlined,
              color: Colors.white, size: 24),
        ),
        const SizedBox(width: 12),
        Column(
          crossAxisAlignment: CrossAxisAlignment.start,
          children: const [
            Text(
              '库位管家 StockLoc',
              style: TextStyle(
                  fontSize: 18,
                  fontWeight: FontWeight.w700,
                  color: AppColors.text),
            ),
            SizedBox(height: 2),
            Text(
              '手机端 · 只读查询',
              style: TextStyle(fontSize: 12.5, color: AppColors.muted),
            ),
          ],
        ),
      ],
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
