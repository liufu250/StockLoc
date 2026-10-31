/// 汉印 BLE 传输：分片、流控、断线重连后整张重发。
///
/// 参数照搬桌面端 `stockloc/ui/ble_worker.py`：
/// - 单片 = MTU - 3，收敛在 [20, 180]；
/// - 无应答写走大部分分片，每 `flush_bytes` 字节和最后一片改成带应答写做流控；
/// - 打完等打印机的 `dithering_finish` 通知（超时 8 秒）；没有通知能力按 8 KB/s 估走纸时间；
/// - 中途掉线 → 退避 0.4/1.0/2.0 秒重连 3 次 → 整张重发（不续传偏移）。
///
/// 这个文件不依赖 Flutter / 平台插件，真机链路在 [BluePlusLink]，
/// 单测用假链路喂同样的流程。
library;

import 'dart:async';
import 'dart:math' as math;
import 'dart:typed_data';

/// 汉印 BLE 服务与特征。
const String hanmaServiceUuid = '0000ff00-0000-1000-8000-00805f9b34fb';
const String hanmaWriteUuid = '0000ff02-0000-1000-8000-00805f9b34fb';
const String hanmaNotifyUuid = '0000ff01-0000-1000-8000-00805f9b34fb';

/// 打印完成通知里的关键字。
const String ditheringFinish = 'dithering_finish';

/// ATT 默认 MTU 23 的可写载荷。
const int kMinChunk = 20;

/// 汉印模块接收缓冲最稳的分片上限，再大收益很小。
const int kMaxChunk = 180;

const Duration kProbeTimeout = Duration(milliseconds: 2500);
const Duration kWriteTimeout = Duration(milliseconds: 3000);
const Duration kReconnectTimeout = Duration(seconds: 10);

/// 没有 finish 通知时按走纸吞吐估算收尾：8 KB/s，钳在 0.3–3 秒。
const double kDrainBytesPerSec = 8000;
const double kDrainMin = 0.3;
const double kDrainMax = 3.0;

/// 一个蓝牙写入档位（界面只暴露中文名，不暴露这些数字）。
class TransferProfile {
  const TransferProfile({
    required this.key,
    required this.chunkCap,
    required this.flushBytes,
    required this.drainTimeout,
    required this.retries,
  });

  final String key;

  /// 单片字节上限。
  final int chunkCap;

  /// 每写这么多字节来一次带应答写（流控）。
  final double flushBytes;

  /// 等 dithering_finish 的上限（秒）。
  final double drainTimeout;

  /// 掉线后重连重发的次数。
  final int retries;
}

/// 20 字节一片 + 每 240 字节确认：最慢最稳。
const TransferProfile conservativeProfile = TransferProfile(
  key: 'conservative',
  chunkCap: kMinChunk,
  flushBytes: 240,
  drainTimeout: 12,
  retries: 3,
);

/// 按 MTU 分片、每 1 KB 确认一次：默认档。
const TransferProfile balancedProfile = TransferProfile(
  key: 'balanced',
  chunkCap: kMaxChunk,
  flushBytes: 1024,
  drainTimeout: 8,
  retries: 3,
);

/// 每 4 KB 确认一次，信号好时最快。
const TransferProfile fastProfile = TransferProfile(
  key: 'fast',
  chunkCap: kMaxChunk,
  flushBytes: 4096,
  drainTimeout: 8,
  retries: 2,
);

const List<TransferProfile> transferProfiles = [
  conservativeProfile,
  balancedProfile,
  fastProfile,
];

/// 按 key 取档位，认不出回落到「均衡」。
TransferProfile profileFor(String? key) {
  final name = (key ?? '').trim().toLowerCase();
  for (final profile in transferProfiles) {
    if (profile.key == name) return profile;
  }
  return balancedProfile;
}

/// 单片字节数 = MTU - 3，收敛在 [20, 档位上限]。
///
/// MTU 取不到（0/负数）时退回 20：没协商过的链路上写超过 MTU 会被栈拆包或直接报错。
int chunkSize(int? mtu, TransferProfile profile) {
  final cap = math.max(kMinChunk, profile.chunkCap);
  final value = mtu ?? 0;
  if (value <= kMinChunk) return math.min(kMinChunk, cap);
  return math.max(kMinChunk, math.min(cap, value - 3));
}

/// 每几片做一次带应答写（至少 1 片）。
int ackInterval(TransferProfile profile, int chunk) {
  final safe = chunk <= 0 ? 1 : chunk;
  return math.max(1, (profile.flushBytes / safe).round());
}

/// 没有通知能力时的收尾等待：按字节数估走纸时间。
Duration estimateDrain(int payloadLength) {
  final seconds = (payloadLength / kDrainBytesPerSec).clamp(kDrainMin, kDrainMax);
  return Duration(milliseconds: (seconds * 1000).round());
}

/// 打印机链路抽象：真机是 [BluePlusLink]，测试是假实现。
abstract class PrinterLink {
  bool get isConnected;

  /// 协商后的 ATT MTU；取不到就给 0。
  int get mtu;

  /// FF02 是否支持无应答写。
  bool get canWriteWithoutResponse;

  /// FF01 通知是否挂上了。
  bool get hasNotify;

  /// 清掉上一张残留的 finish 标记（每次开打前）。
  void resetFinish();

  /// 等 dithering_finish；超时返回 false。
  Future<bool> waitFinish(Duration timeout);

  /// 0 长度探活写：走真实通道完成一次 ATT 往返，不给打印机追加字节。
  Future<void> probe();

  Future<void> write(Uint8List data, {required bool withResponse});

  Future<void> close();
}

/// 建立链路；[onDisconnect] 在链路断开时被调用。
typedef LinkOpener = Future<PrinterLink> Function(
  String address,
  Duration timeout,
  void Function() onDisconnect,
);

/// 打印被用户取消。
class PrintCancelled implements Exception {
  const PrintCancelled();
  @override
  String toString() => '已取消打印';
}

/// 链路断了（写入前发现、写入超时、重连失败都算）。
class LinkLost implements Exception {
  const LinkLost(this.message);
  final String message;
  @override
  String toString() => message;
}

/// 一次打印的结果。
class PrintOutcome {
  const PrintOutcome({
    required this.chunks,
    required this.acked,
    required this.retries,
    required this.elapsed,
    required this.drainByNotify,
  });

  final int chunks;
  final int acked;

  /// 断线重连重发的次数（0 = 一次过）。
  final int retries;
  final Duration elapsed;

  /// 收尾是靠 finish 通知（true）还是按字节估算（false）。
  final bool drainByNotify;
}

class _SendStats {
  const _SendStats(this.chunks, this.acked);
  final int chunks;
  final int acked;
}

/// 一张（一整包）标签的发送器：一个实例同时只跑一个任务。
class LabelPrinter {
  LabelPrinter(
    this._openLink, {
    TransferProfile? profile,
    Future<void> Function(Duration delay)? sleep,
  })  : _profile = profile ?? balancedProfile,
        _sleep = sleep ?? _defaultSleep;

  final LinkOpener _openLink;
  final TransferProfile _profile;
  final Future<void> Function(Duration delay) _sleep;

  /// 重连退避（秒）：和桌面端 `BlePrinter` 的默认值一致。
  static const List<double> _backoff = [0.4, 1.0, 2.0];

  Duration _connectTimeout = const Duration(seconds: 20);
  PrinterLink? _link;
  String _address = '';
  int _mtu = 0;
  int _chunk = kMinChunk;
  int _ackEvery = 1;
  bool _probeSupported = true;
  bool _busy = false;

  bool get busy => _busy;
  bool get isConnected => _link?.isConnected ?? false;
  int get currentMtu => _mtu;
  int get currentChunk => _chunk;
  int get ackEvery => _ackEvery;
  TransferProfile get profile => _profile;

  static Future<void> _defaultSleep(Duration delay) => Future<void>.delayed(delay);

  /// 发送整包数据。中途掉线会重连并整张重发（最多 [TransferProfile.retries] 次）。
  Future<PrintOutcome> print(
    String address,
    Uint8List payload, {
    void Function(int sent, int total)? onProgress,
    bool Function()? isCancelled,
    void Function(int attempt)? onRetry,
  }) async {
    if (payload.isEmpty) throw ArgumentError('空打印数据');
    if (_busy) throw StateError('上一张还在打印，请稍候');
    _busy = true;
    final started = DateTime.now();
    var retries = 0;
    try {
      _address = address;
      _connectTimeout = const Duration(seconds: 20);
      await _ensureLink();
      while (true) {
        try {
          final link = _link!;
          link.resetFinish();
          final stats = await _sendPayload(payload, onProgress, isCancelled);
          final byNotify = await _drain(payload.length);
          return PrintOutcome(
            chunks: stats.chunks,
            acked: stats.acked,
            retries: retries,
            elapsed: DateTime.now().difference(started),
            drainByNotify: byNotify,
          );
        } catch (error) {
          if (error is PrintCancelled) rethrow;
          retries++;
          if (retries > _profile.retries) rethrow;
          onRetry?.call(retries);
          await _reconnect();
        }
      }
    } finally {
      _busy = false;
    }
  }

  /// 主动断开（离开打印页时调）。
  Future<void> close() async {
    final link = _link;
    _link = null;
    if (link != null) {
      try {
        await link.close();
      } catch (_) {
        // 已经断了就没什么可断的
      }
    }
  }

  // ---------------- 内部 ----------------

  Future<PrinterLink> _connect(String address) async {
    final link = await _openLink(address, _connectTimeout, _onLinkLost);
    _link = link;
    _mtu = link.mtu;
    _chunk = chunkSize(_mtu, _profile);
    _ackEvery = link.canWriteWithoutResponse ? ackInterval(_profile, _chunk) : 1;
    return link;
  }

  void _onLinkLost() {
    // 只做记录：真正的判定在每片写入前的 isConnected 检查里。
  }

  Future<void> _ensureLink() async {
    if (_link == null) {
      // 首次连接不用退避等：用户按了打印就该马上连。
      await _connect(_address);
    }
    final link = _link!;
    if (link.isConnected && await _probe(link)) return;
    await _reconnect();
  }

  Future<bool> _probe(PrinterLink link) async {
    if (!_probeSupported) return link.isConnected;
    try {
      await link.probe().timeout(kProbeTimeout);
      return true;
    } on TimeoutException {
      return false;
    } catch (_) {
      // 设备/栈不接受空写，不代表链路断了
      _probeSupported = false;
      return link.isConnected;
    }
  }

  Future<void> _reconnect() async {
    final attempts = math.max(1, _backoff.length);
    await close();
    // 重连不必等满首次连接的 20 秒：试几次连不上就让用户早点看到结果。
    if (_connectTimeout > kReconnectTimeout) _connectTimeout = kReconnectTimeout;
    Object? last;
    for (var attempt = 1; attempt <= attempts; attempt++) {
      final delay = _backoff[attempt - 1];
      if (delay > 0) {
        await _sleep(Duration(milliseconds: (delay * 1000).round()));
      }
      try {
        await _connect(_address);
        return;
      } catch (error) {
        last = error;
      }
    }
    throw LinkLost('重连失败（$attempts 次）：$last');
  }

  Future<_SendStats> _sendPayload(
    Uint8List payload,
    void Function(int sent, int total)? onProgress,
    bool Function()? isCancelled,
  ) async {
    final chunk = _chunk;
    final total = math.max(1, (payload.length + chunk - 1) ~/ chunk);
    var acked = 0;
    for (var index = 0; index * chunk < payload.length; index++) {
      if (isCancelled?.call() ?? false) throw const PrintCancelled();
      final link = _link;
      if (link == null || !link.isConnected) {
        throw LinkLost('第 $index/$total 片写入前发现链路已断');
      }
      final start = index * chunk;
      final end = math.min(start + chunk, payload.length);
      final last = end >= payload.length;
      final ack = last || (index + 1) % _ackEvery == 0;
      try {
        await link
            .write(Uint8List.sublistView(payload, start, end), withResponse: ack)
            .timeout(kWriteTimeout);
      } on TimeoutException {
        throw LinkLost('第 $index/$total 片写入超时');
      } catch (error) {
        throw LinkLost('第 $index/$total 片写入失败：$error');
      }
      if (ack) acked++;
      onProgress?.call(index + 1, total);
    }
    return _SendStats(total, acked);
  }

  /// 收尾：有通知就等 dithering_finish，没有就按字节数估走纸时间。
  ///
  /// 超时不算失败（桌面端也只是记一条诊断），打印机可能只是慢一点。
  Future<bool> _drain(int payloadLength) async {
    final link = _link;
    if (link == null || !link.hasNotify) {
      await _sleep(estimateDrain(payloadLength));
      return false;
    }
    return link.waitFinish(Duration(milliseconds: (_profile.drainTimeout * 1000).round()));
  }
}
