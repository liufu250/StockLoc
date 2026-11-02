import 'package:flutter/material.dart';

import '../cloud/config.dart';
import '../cloud/dav_client.dart';
import '../theme.dart';
import '../widgets.dart';
import 'pair_page.dart';
import 'register_page.dart';

/// 启动页 / 登录页。
///
/// 主入口是内置的坚果云 WebDAV：地址不可改，用户只填邮箱、应用密码和库标识。
/// 下面保留「连接局域网里的电脑」的旧配对模式，以及「仅本机使用」。
class LoginPage extends StatefulWidget {
  const LoginPage({super.key, this.fromSettings = false});

  /// 从设置页「登录并同步」推进来时，右上角给一个关闭按钮。
  final bool fromSettings;

  @override
  State<LoginPage> createState() => _LoginPageState();
}

class _LoginPageState extends State<LoginPage> {
  late final TextEditingController _userCtrl;
  late final TextEditingController _passCtrl;
  late final TextEditingController _libCtrl;
  bool _remember = true;
  bool _obscure = true;
  bool _busy = false;
  String? _error;

  @override
  void initState() {
    super.initState();
    final saved = AppScope.read(context).cloud;
    _userCtrl = TextEditingController(text: saved?.username ?? '');
    _passCtrl = TextEditingController(text: saved?.password ?? '');
    _libCtrl = TextEditingController(text: saved?.library ?? kDavDefaultLibrary);
  }

  @override
  void dispose() {
    _userCtrl.dispose();
    _passCtrl.dispose();
    _libCtrl.dispose();
    super.dispose();
  }

  Future<void> _login() async {
    final app = AppScope.read(context);
    final invalid = validateDavUsername(_userCtrl.text) ??
        validateDavPassword(_passCtrl.text) ??
        validateLibrary(_libCtrl.text);
    if (invalid != null) {
      setState(() => _error = invalid);
      return;
    }
    setState(() {
      _busy = true;
      _error = null;
    });
    try {
      await app.davLogin(
        username: _userCtrl.text,
        password: _passCtrl.text,
        library: _libCtrl.text,
        remember: _remember,
      );
    } on DavException catch (error) {
      if (mounted) setState(() => _error = davFriendly(error));
    } on ArgumentError catch (error) {
      if (mounted) setState(() => _error = '${error.message}');
    } catch (error) {
      if (mounted) setState(() => _error = '登录失败：$error');
    } finally {
      if (mounted) setState(() => _busy = false);
    }
  }

  Future<void> _register() async {
    final app = AppScope.read(context);
    await Navigator.of(context).push<bool>(
      MaterialPageRoute(
        builder: (_) => RegisterPage(
          onSubmit: (input) async {
            try {
              await app.davLogin(
                username: input.username,
                password: input.password,
                library: input.library,
                remember: input.remember,
              );
              return null;
            } on DavException catch (error) {
              return davFriendly(error);
            } on ArgumentError catch (error) {
              return '${error.message}';
            } catch (error) {
              return '登录失败：$error';
            }
          },
        ),
        fullscreenDialog: true,
      ),
    );
  }

  Future<void> _localOnly() async {
    final app = AppScope.read(context);
    await app.useLocalOnly();
  }

  Future<void> _lan() async {
    await Navigator.of(context).push<void>(
      MaterialPageRoute(builder: (_) => const PairPage()),
    );
  }

  @override
  Widget build(BuildContext context) {
    final app = AppScope.of(context);
    return Scaffold(
      body: SafeArea(
        child: Stack(
          children: [
            Center(
              child: SingleChildScrollView(
                padding: const EdgeInsets.fromLTRB(18, 26, 18, 26),
                child: ConstrainedBox(
                  constraints: const BoxConstraints(maxWidth: 460),
                  child: Column(
                    crossAxisAlignment: CrossAxisAlignment.stretch,
                    children: [
                      const BrandHeader(subtitle: '手机端 · 多设备同步库存'),
                      const SizedBox(height: 16),
                      if (app.notice != null) ...[
                        _Notice(text: app.notice!),
                        const SizedBox(height: 10),
                      ],
                      SectionCard(
                        title: '登录坚果云账号',
                        child: Column(
                          crossAxisAlignment: CrossAxisAlignment.start,
                          children: [
                            Container(
                              width: double.infinity,
                              padding: const EdgeInsets.symmetric(
                                  horizontal: 10, vertical: 8),
                              decoration: BoxDecoration(
                                color: AppColors.empty,
                                borderRadius:
                                    BorderRadius.circular(kRadiusSmall),
                              ),
                              child: const Row(
                                children: [
                                  Icon(Icons.cloud_done_outlined,
                                      size: 16, color: AppColors.accent),
                                  SizedBox(width: 8),
                                  Expanded(
                                    child: Text(
                                      kDavServiceLabel,
                                      style: TextStyle(
                                        fontSize: 12.5,
                                        fontWeight: FontWeight.w600,
                                        color: AppColors.text,
                                      ),
                                    ),
                                  ),
                                ],
                              ),
                            ),
                            const SizedBox(height: 10),
                            const Text(
                              '库存存在你自己的坚果云网盘里。电脑和手机填同一个库标识，'
                              '就能看到同一份数据；换手机也不用重新导数据。',
                              style: TextStyle(
                                  fontSize: 12,
                                  height: 1.55,
                                  color: AppColors.muted),
                            ),
                            const SizedBox(height: 10),
                            LabeledField(
                              label: '坚果云账号',
                              child: TextField(
                                key: const Key('login_email'),
                                controller: _userCtrl,
                                keyboardType: TextInputType.emailAddress,
                                autocorrect: false,
                                enableSuggestions: false,
                                style: const TextStyle(fontSize: 14),
                                decoration: const InputDecoration(
                                  hintText: '你在坚果云注册的邮箱',
                                ),
                              ),
                            ),
                            const SizedBox(height: 8),
                            LabeledField(
                              label: '应用密码',
                              hint: '坚果云「安全 → 第三方应用管理」里生成，'
                                  '不是登录密码。',
                              child: TextField(
                                key: const Key('login_password'),
                                controller: _passCtrl,
                                obscureText: _obscure,
                                autocorrect: false,
                                enableSuggestions: false,
                                style: const TextStyle(fontSize: 14),
                                decoration: InputDecoration(
                                  hintText: '应用密码',
                                  suffixIcon: IconButton(
                                    tooltip: _obscure ? '显示' : '隐藏',
                                    onPressed: () =>
                                        setState(() => _obscure = !_obscure),
                                    icon: Icon(
                                      _obscure
                                          ? Icons.visibility_outlined
                                          : Icons.visibility_off_outlined,
                                      size: 18,
                                    ),
                                  ),
                                ),
                              ),
                            ),
                            const SizedBox(height: 8),
                            LabeledField(
                              label: '库标识',
                              hint: '默认 home。电脑端填同一个；只能用 1–32 位'
                                  '小写字母、数字、- 或 _。',
                              child: TextField(
                                key: const Key('login_library'),
                                controller: _libCtrl,
                                autocorrect: false,
                                enableSuggestions: false,
                                style: const TextStyle(fontSize: 14),
                                decoration: const InputDecoration(
                                  hintText: kDavDefaultLibrary,
                                ),
                              ),
                            ),
                            const SizedBox(height: 2),
                            Material(
                              type: MaterialType.transparency,
                              child: CheckboxListTile(
                                key: const Key('login_remember'),
                                value: _remember,
                                onChanged: _busy
                                    ? null
                                    : (value) => setState(
                                        () => _remember = value ?? false),
                                dense: true,
                                contentPadding: EdgeInsets.zero,
                                controlAffinity:
                                    ListTileControlAffinity.leading,
                                title: const Text(
                                  '记住我（下次打开自动登录）',
                                  style: TextStyle(fontSize: 12.5),
                                ),
                                subtitle: const Text(
                                  '不勾选时不会保存应用密码，下次要重新登录。',
                                  style: TextStyle(
                                      fontSize: 11,
                                      color: AppColors.placeholder),
                                ),
                              ),
                            ),
                            const SizedBox(height: 4),
                            FilledButton(
                              key: const Key('login_submit'),
                              onPressed: _busy ? null : _login,
                              style: FilledButton.styleFrom(
                                minimumSize: const Size.fromHeight(44),
                              ),
                              child: _busy
                                  ? const SizedBox(
                                      width: 18,
                                      height: 18,
                                      child: CircularProgressIndicator(
                                        strokeWidth: 2,
                                        color: Colors.white,
                                      ),
                                    )
                                  : const Text('登录并同步'),
                            ),
                            if (_error != null) ...[
                              const SizedBox(height: 10),
                              Text(
                                _error!,
                                style: const TextStyle(
                                    fontSize: 12.5,
                                    height: 1.5,
                                    color: AppColors.danger),
                              ),
                            ],
                          ],
                        ),
                      ),
                      const SizedBox(height: 10),
                      Row(
                        children: [
                          Expanded(
                            child: OutlinedButton.icon(
                              key: const Key('login_register'),
                              onPressed: _busy ? null : _register,
                              icon: const Icon(Icons.person_add_alt_1_rounded,
                                  size: 17),
                              label: const Text('注册账号'),
                            ),
                          ),
                          const SizedBox(width: 10),
                          Expanded(
                            child: TextButton(
                              key: const Key('login_local'),
                              onPressed: _busy ? null : _localOnly,
                              child: const Text('仅本机使用，暂不同步'),
                            ),
                          ),
                        ],
                      ),
                      const SizedBox(height: 2),
                      const Text(
                        '还没有坚果云账号？点「注册账号」，向导会带你注册、'
                        '生成应用密码，再回来登录。',
                        textAlign: TextAlign.center,
                        style: TextStyle(
                            fontSize: 11, height: 1.5, color: AppColors.placeholder),
                      ),
                      const SizedBox(height: 18),
                      Row(
                        children: const [
                          Expanded(child: Divider(color: AppColors.line)),
                          Padding(
                            padding: EdgeInsets.symmetric(horizontal: 10),
                            child: Text(
                              '或者',
                              style: TextStyle(
                                  fontSize: 11.5, color: AppColors.placeholder),
                            ),
                          ),
                          Expanded(child: Divider(color: AppColors.line)),
                        ],
                      ),
                      const SizedBox(height: 10),
                      OutlinedButton.icon(
                        key: const Key('login_lan'),
                        onPressed: _busy ? null : _lan,
                        icon: const Icon(Icons.lan_rounded, size: 17),
                        label: const Text('连接局域网里的电脑'),
                      ),
                      const SizedBox(height: 6),
                      const Text(
                        '手机和电脑在同一个 Wi-Fi 时，可以扫码直接连电脑，'
                        '不经过网盘。两种方式互斥，切换时本地库存保留。',
                        textAlign: TextAlign.center,
                        style: TextStyle(
                            fontSize: 11, height: 1.5, color: AppColors.placeholder),
                      ),
                    ],
                  ),
                ),
              ),
            ),
            if (widget.fromSettings)
              Positioned(
                right: 8,
                top: 4,
                child: IconButton(
                  tooltip: '关闭',
                  onPressed: () => Navigator.of(context).maybePop(),
                  icon: const Icon(Icons.close_rounded, size: 20),
                ),
              ),
          ],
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
