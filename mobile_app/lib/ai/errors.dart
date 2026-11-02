/// AI 识图流程里的统一异常。`kind` 决定 UI 给什么提示（Key 错了 / 被限流 /
/// 网络不通 / 结果解析失败…）；`raw` 保留模型原文，解析失败时给用户查看。
enum AiErrorKind {
  /// 没填接口地址或模型
  config,

  /// 401 / 403：Key 无效或没有权限
  auth,

  /// 429 / 503：限流或接口忙
  rateLimit,

  /// 其它 HTTP 错误 / 接口自己的 error 字段
  server,

  /// 连不上、超时
  network,

  /// 用户点了取消
  cancelled,

  /// 返回的不是 JSON / JSON 结构不对
  parse,

  /// JSON 对了但一格都没读到
  empty,
}

class AiException implements Exception {
  AiException(
    this.kind,
    this.message, {
    this.raw = '',
    this.status,
  });

  final AiErrorKind kind;
  final String message;

  /// 模型返回的原文（或出错时的响应体），供「查看原文」用。
  final String raw;

  /// HTTP 状态码；没到接口时为 null。
  final int? status;

  bool get canRetry => kind == AiErrorKind.rateLimit || kind == AiErrorKind.network;

  @override
  String toString() => message;
}
