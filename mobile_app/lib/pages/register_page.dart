import 'package:flutter/material.dart';
import 'package:flutter/services.dart';
import 'package:url_launcher/url_launcher.dart';

import '../cloud/config.dart';
import '../theme.dart';
import '../widgets.dart';

/// 向导里填好、准备去登录的一组值（只存在内存里，取消即丢）。
class RegisterInput {
  const RegisterInput({
    required this.username,
    required this.password,
    required this.library,
    required this.remember,
  });

  final String username;
  final String password;
  final String library;
  final bool remember;
}

/// 内置注册向导：三步，不保存任何凭据，只有最后一步登录成功才落盘。
///
/// 1. 说明为什么需要坚果云 + 打开注册页；
/// 2. 图解「账户信息 → 安全选项 → 第三方应用管理 → 添加应用」+ 打开账户页；
/// 3. 回填邮箱 / 应用密码 / 库标识，直接走登录校验。
class RegisterPage extends StatefulWidget {
  const RegisterPage({
    super.key,
    required this.onSubmit,
    this.launcher,
  });

  /// 返回 null = 成功；返回字符串 = 给用户看的错误。
  final Future<String?> Function(RegisterInput input) onSubmit;

  /// 测试用：替换真正打开浏览器的动作。
  final Future<bool> Function(Uri uri)? launcher;

  @override
  State<RegisterPage> createState() => _RegisterPageState();
}

class _RegisterPageState extends State<RegisterPage> {
  final PageController _pages = PageController();
  final _userCtrl = TextEditingController();
  final _passCtrl = TextEditingController(text: '');
  final _libCtrl = TextEditingController(text: kDavDefaultLibrary);
  int _step = 0;
  bool _busy = false;
  bool _obscure = true;
  bool _remember = true;
  String? _error;

  @override
  void dispose() {
    _pages.dispose();
    _userCtrl.dispose();
    _passCtrl.dispose();
    _libCtrl.dispose();
    super.dispose();
  }

  Future<void> _open(String url) async {
    final launcher = widget.launcher;
    try {
      final ok = launcher != null
          ? await launcher(Uri.parse(url))
          : await launchUrl(Uri.parse(url), mode: LaunchMode.externalApplication);
      if (!ok && mounted) _toast('没能打开浏览器，请用下面的「复制链接」粘到浏览器打开');
    } catch (_) {
      if (mounted) _toast('没能打开浏览器，请用下面的「复制链接」粘到浏览器打开');
    }
  }

  Future<void> _copy(String url) async {
    await Clipboard.setData(ClipboardData(text: url));
    if (mounted) _toast('链接已复制');
  }

  void _toast(String text) {
    ScaffoldMessenger.of(context).showSnackBar(
      SnackBar(content: Text(text), duration: const Duration(seconds: 2)),
    );
  }

  void _previous() {
    if (_step == 0) {
      Navigator.of(context).pop();
      return;
    }
    _pages.previousPage(
      duration: const Duration(milliseconds: 180),
      curve: Curves.easeOut,
    );
    setState(() => _step--);
  }

  void _next() {
    if (_step == 2) {
      _submit();
      return;
    }
    _pages.nextPage(
      duration: const Duration(milliseconds: 180),
      curve: Curves.easeOut,
    );
    setState(() => _step++);
  }

  Future<void> _submit() async {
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
    final error = await widget.onSubmit(RegisterInput(
      username: _userCtrl.text.trim(),
      password: _passCtrl.text,
      library: normalizeLibrary(_libCtrl.text),
      remember: _remember,
    ));
    if (!mounted) return;
    if (error != null) {
      setState(() {
        _busy = false;
        _error = error;
      });
      return;
    }
    setState(() => _busy = false);
    if (mounted) Navigator.of(context).pop(true);
  }

  @override
  Widget build(BuildContext context) {
    return Scaffold(
      appBar: AppBar(
        title: const Text('注册坚果云账号'),
        leading: IconButton(
          tooltip: '取消',
          onPressed: _busy ? null : () => Navigator.of(context).pop(),
          icon: const Icon(Icons.close_rounded, size: 20),
        ),
        centerTitle: false,
      ),
      body: SafeArea(
        child: Center(
          child: ConstrainedBox(
            constraints: const BoxConstraints(maxWidth: 460),
            child: Column(
              crossAxisAlignment: CrossAxisAlignment.stretch,
              children: [
                Padding(
                  padding: const EdgeInsets.fromLTRB(18, 4, 18, 0),
                  child: _Steps(step: _step),
                ),
                Expanded(
                  child: PageView(
                    controller: _pages,
                    physics: const NeverScrollableScrollPhysics(),
                    children: [
                      _welcomeStep(),
                      _passwordStep(),
                      _finishStep(),
                    ],
                  ),
                ),
                Padding(
                  padding: const EdgeInsets.fromLTRB(18, 6, 18, 14),
                  child: Row(
                    children: [
                      Expanded(
                        child: OutlinedButton(
                          key: const Key('register_back'),
                          onPressed: _busy ? null : _previous,
                          child: Text(_step == 0 ? '取消' : '上一步'),
                        ),
                      ),
                      const SizedBox(width: 10),
                      Expanded(
                        flex: 2,
                        child: FilledButton(
                          key: const Key('register_next'),
                          onPressed: _busy ? null : _next,
                          child: _busy
                              ? const SizedBox(
                                  width: 18,
                                  height: 18,
                                  child: CircularProgressIndicator(
                                    strokeWidth: 2,
                                    color: Colors.white,
                                  ),
                                )
                              : Text(_step == 2 ? '完成并登录' : '下一步'),
                        ),
                      ),
                    ],
                  ),
                ),
              ],
            ),
          ),
        ),
      ),
    );
  }

  Widget _welcomeStep() {
    return ListView(
      padding: const EdgeInsets.fromLTRB(18, 12, 18, 10),
      children: [
        SectionCard(
          title: '为什么要坚果云账号',
          child: Column(
            crossAxisAlignment: CrossAxisAlignment.start,
            children: [
              const Text(
                '库位管家的手机端不租用服务器：库存直接存在你自己的坚果云网盘里。'
                '手机和电脑填同一个库标识，就同步同一份数据。',
                style: TextStyle(fontSize: 13, height: 1.65, color: AppColors.text),
              ),
              const SizedBox(height: 8),
              const Text(
                '坚果云免费版就够用（每月上传/下载各 1 GB），库存文件很小。',
                style: TextStyle(
                    fontSize: 12, height: 1.55, color: AppColors.muted),
              ),
              const SizedBox(height: 12),
              FilledButton.icon(
                key: const Key('register_open_register'),
                onPressed: () => _open(kDavSignupUrl),
                icon: const Icon(Icons.open_in_new_rounded, size: 17),
                label: const Text('打开坚果云注册页'),
              ),
              const SizedBox(height: 6),
              TextButton.icon(
                onPressed: () => _copy(kDavSignupUrl),
                icon: const Icon(Icons.copy_rounded, size: 16),
                label: const Text('复制注册链接'),
              ),
              const SizedBox(height: 4),
              SelectableText(
                kDavSignupUrl,
                style: const TextStyle(
                    fontSize: 11.5,
                    fontFamily: 'monospace',
                    color: AppColors.placeholder),
              ),
              const SizedBox(height: 8),
              const Text(
                '注册好以后回到这里，下一步去生成应用密码。',
                style: TextStyle(
                    fontSize: 11.5, height: 1.5, color: AppColors.placeholder),
              ),
            ],
          ),
        ),
      ],
    );
  }

  Widget _passwordStep() {
    return ListView(
      padding: const EdgeInsets.fromLTRB(18, 12, 18, 10),
      children: [
        SectionCard(
          title: '生成应用密码',
          child: Column(
            crossAxisAlignment: CrossAxisAlignment.start,
            children: [
              const Text(
                '点下面的按钮登录坚果云（没登录会先跳到登录页），然后按这个路径操作：',
                style: TextStyle(fontSize: 12.5, color: AppColors.muted),
              ),
              const SizedBox(height: 10),
              const _PathRow(index: '1', text: '账户信息'),
              const _PathRow(index: '2', text: '安全选项'),
              const _PathRow(index: '3', text: '第三方应用管理'),
              const _PathRow(index: '4', text: '添加应用'),
              const SizedBox(height: 8),
              const Text(
                '应用名随便填（例如「库位管家手机」）。生成后会得到一串'
                '「应用密码」，把它复制下来 —— 下一步要填的是它，不是坚果云登录密码。',
                style: TextStyle(fontSize: 12.5, height: 1.6, color: AppColors.text),
              ),
              const SizedBox(height: 12),
              FilledButton.icon(
                key: const Key('register_open_account'),
                onPressed: () => _open(kDavAccountUrl),
                icon: const Icon(Icons.open_in_new_rounded, size: 17),
                label: const Text('打开账户页（安全选项）'),
              ),
              const SizedBox(height: 6),
              TextButton.icon(
                onPressed: () => _copy(kDavAccountUrl),
                icon: const Icon(Icons.copy_rounded, size: 16),
                label: const Text('复制链接'),
              ),
              const SizedBox(height: 4),
              SelectableText(
                kDavAccountUrl,
                style: const TextStyle(
                    fontSize: 11.5,
                    fontFamily: 'monospace',
                    color: AppColors.placeholder),
              ),
            ],
          ),
        ),
        SectionCard(
          title: '打不开浏览器 / 想自己找',
          child: Column(
            crossAxisAlignment: CrossAxisAlignment.start,
            children: [
              const Text(
                '先复制链接，再粘到手机或电脑的浏览器里打开。',
                style: TextStyle(fontSize: 12.5, height: 1.6, color: AppColors.muted),
              ),
              const SizedBox(height: 8),
              TextButton.icon(
                key: const Key('register_copy_login'),
                onPressed: () => _copy(kDavLoginUrl),
                icon: const Icon(Icons.copy_rounded, size: 16),
                label: const Text('复制登录页链接'),
              ),
              SelectableText(
                kDavLoginUrl,
                style: const TextStyle(
                    fontSize: 11.5,
                    fontFamily: 'monospace',
                    color: AppColors.placeholder),
              ),
              const SizedBox(height: 4),
              TextButton.icon(
                key: const Key('register_copy_tutorial'),
                onPressed: () => _copy(kDavTutorialUrl),
                icon: const Icon(Icons.copy_rounded, size: 16),
                label: const Text('复制图文教程链接'),
              ),
              SelectableText(
                kDavTutorialUrl,
                style: const TextStyle(
                    fontSize: 11.5,
                    fontFamily: 'monospace',
                    color: AppColors.placeholder),
              ),
            ],
          ),
        ),
      ],
    );
  }

  Widget _finishStep() {
    return ListView(
      padding: const EdgeInsets.fromLTRB(18, 12, 18, 10),
      children: [
        SectionCard(
          title: '回到 App 登录',
          child: Column(
            crossAxisAlignment: CrossAxisAlignment.start,
            children: [
              const Text(
                '填刚注册的邮箱和刚生成的应用密码。登录成功会自动建好库并进入主界面；'
                '校验不通过不会保存任何东西。',
                style: TextStyle(fontSize: 12.5, height: 1.6, color: AppColors.muted),
              ),
              const SizedBox(height: 10),
              LabeledField(
                label: '坚果云账号',
                child: TextField(
                  key: const Key('register_email'),
                  controller: _userCtrl,
                  keyboardType: TextInputType.emailAddress,
                  autocorrect: false,
                  enableSuggestions: false,
                  style: const TextStyle(fontSize: 14),
                  decoration: const InputDecoration(hintText: '注册邮箱'),
                ),
              ),
              const SizedBox(height: 8),
              LabeledField(
                label: '应用密码',
                child: TextField(
                  key: const Key('register_password'),
                  controller: _passCtrl,
                  obscureText: _obscure,
                  autocorrect: false,
                  enableSuggestions: false,
                  style: const TextStyle(fontSize: 14),
                  decoration: InputDecoration(
                    hintText: '第三方应用管理里生成的那一串',
                    suffixIcon: IconButton(
                      tooltip: _obscure ? '显示' : '隐藏',
                      onPressed: () => setState(() => _obscure = !_obscure),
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
                hint: '默认 home；电脑端填同一个。',
                child: TextField(
                  key: const Key('register_library'),
                  controller: _libCtrl,
                  autocorrect: false,
                  enableSuggestions: false,
                  style: const TextStyle(fontSize: 14),
                  decoration: const InputDecoration(hintText: kDavDefaultLibrary),
                ),
              ),
              Material(
                type: MaterialType.transparency,
                child: CheckboxListTile(
                  value: _remember,
                  onChanged: _busy
                      ? null
                      : (value) => setState(() => _remember = value ?? false),
                  dense: true,
                  contentPadding: EdgeInsets.zero,
                  controlAffinity: ListTileControlAffinity.leading,
                  title: const Text(
                    '记住我（下次打开自动登录）',
                    style: TextStyle(fontSize: 12.5),
                  ),
                ),
              ),
              if (_error != null) ...[
                const SizedBox(height: 6),
                Text(
                  _error!,
                  style: const TextStyle(
                      fontSize: 12.5, height: 1.5, color: AppColors.danger),
                ),
              ],
            ],
          ),
        ),
      ],
    );
  }
}

class _Steps extends StatelessWidget {
  const _Steps({required this.step});

  final int step;

  @override
  Widget build(BuildContext context) {
    return Row(
      children: [
        for (var index = 0; index < 3; index++) ...[
          if (index > 0)
            Expanded(
              child: Container(
                height: 2,
                margin: const EdgeInsets.symmetric(horizontal: 6),
                color: index <= step ? AppColors.accent : AppColors.line,
              ),
            ),
          Container(
            width: 24,
            height: 24,
            alignment: Alignment.center,
            decoration: BoxDecoration(
              color: index <= step ? AppColors.accent : AppColors.empty,
              shape: BoxShape.circle,
            ),
            child: Text(
              '${index + 1}',
              style: TextStyle(
                fontSize: 12,
                fontWeight: FontWeight.w700,
                color: index <= step ? Colors.white : AppColors.placeholder,
              ),
            ),
          ),
        ],
        const SizedBox(width: 10),
        Text(
          '第 ${step + 1} / 3 步',
          key: const Key('register_step'),
          style: const TextStyle(
              fontSize: 11.5, color: AppColors.muted),
        ),
      ],
    );
  }
}

class _PathRow extends StatelessWidget {
  const _PathRow({required this.index, required this.text});

  final String index;
  final String text;

  @override
  Widget build(BuildContext context) {
    return Padding(
      padding: const EdgeInsets.only(bottom: 6),
      child: Row(
        children: [
          Container(
            width: 22,
            height: 22,
            alignment: Alignment.center,
            decoration: BoxDecoration(
              color: AppColors.accentSoft,
              borderRadius: BorderRadius.circular(6),
            ),
            child: Text(
              index,
              style: const TextStyle(
                  fontSize: 11.5,
                  fontWeight: FontWeight.w700,
                  color: AppColors.accent),
            ),
          ),
          const SizedBox(width: 8),
          Text(
            text,
            style: const TextStyle(
                fontSize: 13.5, fontWeight: FontWeight.w600, color: AppColors.text),
          ),
        ],
      ),
    );
  }
}
