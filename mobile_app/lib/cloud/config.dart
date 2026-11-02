/// 内置同步服务：坚果云 WebDAV。
///
/// 用户没有自己的服务器，所以地址不在界面上出现，也不让改。账号就是坚果云的
/// 登录邮箱 + 「安全 → 第三方应用管理」里生成的应用密码；库标识决定
/// `stockloc/<库>/` 这个目录，桌面端填同一个库就能同步同一份库存。
library;

/// 坚果云 WebDAV 根地址（固定，内置）。
const String kDavBase = 'https://dav.jianguoyun.com/dav/';

/// 默认库标识。
const String kDavDefaultLibrary = 'home';

/// 库里放同步数据的目录（与桌面端 `stockloc/dav/transport.py` 一致）。
const String kDavRoot = 'stockloc';

/// 界面上唯一显示的一行同步服务说明。
const String kDavServiceLabel = '同步服务：坚果云 WebDAV（内置）';

/// 坚果云网页入口（注册向导用）。桌面端同一组常量在 `stockloc/dav/config.py`。
///
/// 注册是 `/d/signup`、账户页是 `/d/account`（「账户信息 → 安全选项 → 第三方应用
/// 管理」在账户页里）。坚果云没有 `/d/register` 与 `/d/develop`，那两个地址实测
/// 返回 HTTP 501「当前无法使用此页面」，别改回去。
const String kDavSignupUrl = 'https://www.jianguoyun.com/d/signup';
const String kDavAccountUrl = 'https://www.jianguoyun.com/d/account';
const String kDavLoginUrl = 'https://www.jianguoyun.com/d/login';
const String kDavTutorialUrl = 'https://www.jianguoyun.com/s/tutorial';

/// 库标识：小写字母、数字、`-`、`_`，1–32 位。
///
/// 会直接进 URL 路径，所以不接受空格、点、中文；两台设备填得不一样就看不到
/// 对方的数据，统一小写能避免 `Home` / `home` 变成两个库。
final RegExp kLibraryPattern = RegExp(r'^[a-z0-9_-]{1,32}$');

String normalizeLibrary(String text) => text.trim().toLowerCase();

/// 空串返回一句给用户看的提示；合法返回 null。
String? validateLibrary(String text) {
  final value = normalizeLibrary(text);
  if (value.isEmpty) return '填一个库标识，例如 home';
  if (!kLibraryPattern.hasMatch(value)) {
    return '库标识只能用 1–32 位小写字母、数字、- 或 _';
  }
  return null;
}

/// 登录表单里的邮箱（只做最基本的格式检查，真正的校验由坚果云完成）。
String? validateDavUsername(String text) {
  final value = text.trim();
  if (value.isEmpty) return '填坚果云账号（邮箱）';
  if (!value.contains('@') || value.contains(' ')) return '邮箱格式不对';
  return null;
}

String? validateDavPassword(String text) {
  if (text.trim().isEmpty) return '填坚果云的应用密码';
  return null;
}
