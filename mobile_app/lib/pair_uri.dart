/// 配对二维码的载荷（两端约定，PC 面板负责生成）：
///
/// ```
/// stockloc://pair?host=<url-encoded origin>&code=<6 位数字>&v=1
/// ```
///
/// 例：`stockloc://pair?host=http%3A%2F%2Fstockloc.local%3A8760&code=482913&v=1`
///
/// 这里是纯 Dart（不依赖 Flutter / 插件），扫码页和测试共用。
library;

/// 一张能直接用来配对的二维码：电脑地址 + 6 位码。
class PairTarget {
  const PairTarget({required this.baseUrl, required this.code});

  /// 电脑的 origin：`scheme://host[:port]`，没有路径、没有结尾斜杠。
  final String baseUrl;

  /// 6 位数字配对码。
  final String code;

  @override
  bool operator ==(Object other) =>
      other is PairTarget && other.baseUrl == baseUrl && other.code == code;

  @override
  int get hashCode => Object.hash(baseUrl, code);

  @override
  String toString() => 'PairTarget($baseUrl, $code)';
}

/// 解析不了的原因。
enum PairProblem {
  /// 和配对无关的二维码（别的 App、普通网址……）：继续扫，不提示。
  notPair,

  /// `v` 不是 1（或没带 `v`）：这张码是别的格式版本。
  version,

  /// `code` 不是 6 位数字。
  code,

  /// `host` 不是 http/https 的 origin。
  host,
}

/// [parsePairUri] 的结果：成功时 [target] 非空，失败时 [problem] 说明原因。
class PairUriResult {
  const PairUriResult.pair(PairTarget this.target) : problem = null;
  const PairUriResult.invalid(PairProblem this.problem) : target = null;

  final PairTarget? target;
  final PairProblem? problem;

  bool get isPair => target != null;

  /// 扫码页底部给用户的一句话；[PairProblem.notPair] 没有话（静默继续扫）。
  String? get message => switch (problem) {
        PairProblem.version => '二维码版本不支持，请升级 App',
        PairProblem.code => '二维码里的配对码不是 6 位数字，请在电脑上重新显示二维码',
        PairProblem.host => '二维码里的地址不完整，请在电脑上重新显示二维码',
        _ => null,
      };
}

/// 真实载荷不到 100 字符；留够余量，免得一段长文本被当成二维码慢慢解析。
const int kMaxPairUriLength = 2048;

final RegExp _codeRe = RegExp(r'^[0-9]{6}$');

/// 解析配对二维码。任何输入都不会抛异常：不合法的返回带原因的失败结果。
PairUriResult parsePairUri(String raw) {
  const notPair = PairUriResult.invalid(PairProblem.notPair);
  final text = raw.trim();
  if (text.isEmpty || text.length > kMaxPairUriLength) return notPair;

  final uri = Uri.tryParse(text);
  if (uri == null) return notPair;
  if (uri.scheme.toLowerCase() != 'stockloc') return notPair;
  if (uri.host.toLowerCase() != 'pair') return notPair;

  final Map<String, String> params;
  try {
    params = uri.queryParameters;
  } on Object {
    // 坏的百分号转义之类：当作无关的码，别让扫码循环崩掉。
    return notPair;
  }

  // 两端约定必须带 v=1；缺 v 说明不是这一版面板出的码。
  if (params['v'] != '1') return const PairUriResult.invalid(PairProblem.version);

  final code = params['code'] ?? '';
  if (!_codeRe.hasMatch(code)) {
    return const PairUriResult.invalid(PairProblem.code);
  }

  final host = params['host'] ?? '';
  final origin = _origin(host);
  if (origin == null) return const PairUriResult.invalid(PairProblem.host);

  return PairUriResult.pair(PairTarget(baseUrl: origin, code: code));
}

/// `host` 参数 → `scheme://host[:port]`。
///
/// 多出来的路径 / 查询串直接丢掉（配对只需要 origin），非法返回 null。
String? _origin(String value) {
  final uri = Uri.tryParse(value.trim());
  if (uri == null) return null;
  final scheme = uri.scheme.toLowerCase();
  if (scheme != 'http' && scheme != 'https') return null;
  if (uri.host.isEmpty) return null;
  return Uri(
    scheme: scheme,
    host: uri.host,
    port: uri.hasPort ? uri.port : null,
  ).toString();
}
