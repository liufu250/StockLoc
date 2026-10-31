import 'dart:async';
import 'dart:typed_data';

import 'package:flutter_test/flutter_test.dart';
import 'package:stockloc_mobile/label/printer_ble.dart';

/// 假链路：记录每片写入和是否带应答，能模拟掉线与 finish 通知。
class FakeLink implements PrinterLink {
  FakeLink({this.mtuValue = 185, this.fastWrites = true, this.notify = false});

  int mtuValue;
  bool fastWrites;
  bool notify;

  bool connected = true;

  @override
  bool get isConnected => connected;

  /// 累计写到这么多字节后掉线（null = 不掉线）。
  int? dropAfter;

  /// 累计写到这么多字节时发一次 dithering_finish。
  int? finishAt;

  /// 写入前的闸门（测「同时只跑一个任务」用）。
  Completer<void>? gate;

  int written = 0;
  int probes = 0;

  /// (片长, 是否带应答)
  final List<(int, bool)> writes = [];

  bool _finishSeen = false;
  Completer<void> _waiting = Completer<void>();

  @override
  int get mtu => mtuValue;

  @override
  bool get canWriteWithoutResponse => fastWrites;

  @override
  bool get hasNotify => notify;

  @override
  void resetFinish() {
    _finishSeen = false;
    _waiting = Completer<void>();
  }

  @override
  Future<bool> waitFinish(Duration timeout) async {
    if (!notify) return false;
    if (_finishSeen) return true;
    try {
      await _waiting.future.timeout(timeout);
      return true;
    } on TimeoutException {
      return false;
    }
  }

  @override
  Future<void> probe() async {
    probes++;
    if (!connected) throw StateError('链路已断');
  }

  @override
  Future<void> write(Uint8List data, {required bool withResponse}) async {
    final gate = this.gate;
    if (gate != null) await gate.future;
    if (!connected) throw StateError('链路已断');
    if (dropAfter != null && written >= dropAfter!) {
      connected = false;
      throw StateError('远端关闭链路');
    }
    writes.add((data.length, withResponse));
    written += data.length;
    if (notify && finishAt != null && written >= finishAt! && !_finishSeen) {
      _finishSeen = true;
      if (!_waiting.isCompleted) _waiting.complete();
    }
  }

  @override
  Future<void> close() async {
    connected = false;
  }
}

/// 按顺序发假链路，并记录每次建立的链路。
class ScriptedOpener {
  ScriptedOpener(this._factory);

  final FakeLink Function(int index) _factory;
  final List<FakeLink> links = [];
  int calls = 0;

  Future<PrinterLink> call(
    String address,
    Duration timeout,
    void Function() onDisconnect,
  ) async {
    final link = _factory(calls);
    calls++;
    links.add(link);
    return link;
  }
}

class Sleeper {
  final List<Duration> calls = [];

  Future<void> call(Duration delay) async {
    calls.add(delay);
  }

  double get totalSeconds =>
      calls.fold(0, (sum, item) => sum + item.inMilliseconds / 1000);
}

Uint8List payloadOf(int length) =>
    Uint8List.fromList(List<int>.generate(length, (i) => (i * 37 + 11) & 0xff));

void main() {
  group('分片计划', () {
    test('MTU 23 / 185 / 247 → 20 / 180 / 180', () {
      expect(chunkSize(23, balancedProfile), 20);
      expect(chunkSize(185, balancedProfile), 180);
      expect(chunkSize(247, balancedProfile), 180);
      expect(chunkSize(100, balancedProfile), 97);
    });

    test('MTU 取不到就退回 20', () {
      for (final mtu in [null, 0, -8]) {
        expect(chunkSize(mtu, balancedProfile), 20);
      }
    });

    test('保守档不看 MTU', () {
      expect(chunkSize(247, conservativeProfile), 20);
    });

    test('档位认不出回落到均衡', () {
      expect(profileFor('fast').key, 'fast');
      expect(profileFor('没这个档').key, 'balanced');
      expect(profileFor(null).key, 'balanced');
    });

    test('收尾估算钳在 0.3–3 秒', () {
      expect(estimateDrain(0), const Duration(milliseconds: 300));
      expect(estimateDrain(4000), const Duration(milliseconds: 500));
      expect(estimateDrain(1000000), const Duration(milliseconds: 3000));
    });
  });

  group('流控', () {
    test('每 1 KB 来一次带应答写', () {
      expect(ackInterval(conservativeProfile, 20), 12);
      expect(ackInterval(balancedProfile, 180), 6);
      expect(ackInterval(balancedProfile, 20), 51);
      expect(ackInterval(fastProfile, 180), 23);
    });

    test('2000 字节 / 180 一片：只在第 6、12 片带应答', () async {
      final opener = ScriptedOpener((_) => FakeLink());
      final printer = LabelPrinter(opener.call, sleep: Sleeper().call);
      final outcome = await printer.print('AA:BB', payloadOf(2000));

      final link = opener.links.single;
      expect(link.writes.length, 12);
      expect(outcome.chunks, 12);
      final acked = <int>[
        for (var i = 0; i < link.writes.length; i++)
          if (link.writes[i].$2) i + 1,
      ];
      expect(acked, [6, 12]);
      expect(outcome.acked, 2);
      // 最后一片一定要带应答（流控的兜底）
      expect(link.writes.last.$2, isTrue);
    });

    test('打印机不支持无应答写时每片都确认', () async {
      final opener = ScriptedOpener((_) => FakeLink(fastWrites: false));
      final printer = LabelPrinter(opener.call, sleep: Sleeper().call);
      await printer.print('AA:BB', payloadOf(400));
      expect(opener.links.single.writes.every((item) => item.$2), isTrue);
    });

    test('MTU 23 时按 20 字节一片', () async {
      final opener = ScriptedOpener((_) => FakeLink(mtuValue: 23));
      final printer = LabelPrinter(opener.call, sleep: Sleeper().call);
      final outcome = await printer.print('AA:BB', payloadOf(100));
      expect(opener.links.single.writes.length, 5);
      expect(opener.links.single.writes.first.$1, 20);
      expect(outcome.chunks, 5);
    });
  });

  group('掉线重连重发', () {
    test('写一半断链：重连后整张从 0 重发', () async {
      final sleeper = Sleeper();
      final opener = ScriptedOpener(
        (index) => FakeLink()..dropAfter = index == 0 ? 200 : null,
      );
      final printer = LabelPrinter(opener.call, sleep: sleeper.call);
      final payload = payloadOf(500);

      final outcome = await printer.print('AA:BB', payload);

      expect(opener.calls, 2);
      expect(outcome.retries, 1);
      // 第二条链路收到的是整包，从第 0 片开始
      expect(opener.links[1].written, 500);
      expect(opener.links[1].writes.first.$1, 180);
      // 断线后先退避 0.4 秒再重连
      expect(sleeper.calls.first, const Duration(milliseconds: 400));
    });

    test('写失败会重试用尽后报错（连接本身正常，退避每次 0.4 秒）', () async {
      final sleeper = Sleeper();
      final opener = ScriptedOpener((_) => FakeLink()..dropAfter = 0);
      final printer = LabelPrinter(opener.call, sleep: sleeper.call);

      await expectLater(
        printer.print('AA:BB', payloadOf(500)),
        throwsA(
          isA<LinkLost>().having((e) => e.message, 'message', contains('写入失败')),
        ),
      );
      expect(opener.calls, 4); // 首次 + 3 次重连
      // 每次重连的第一下就连上了，所以退避都停在第一档
      expect(sleeper.calls, const [
        Duration(milliseconds: 400),
        Duration(milliseconds: 400),
        Duration(milliseconds: 400),
      ]);
    });

    test('连不上时按 0.4 / 1.0 / 2.0 退避，最后报重连失败', () async {
      final sleeper = Sleeper();
      var calls = 0;
      Future<PrinterLink> opener(
        String address,
        Duration timeout,
        void Function() onDisconnect,
      ) async {
        calls++;
        if (calls == 1) return FakeLink()..dropAfter = 0;
        throw StateError('连不上');
      }

      final printer = LabelPrinter(opener, sleep: sleeper.call);
      await expectLater(
        printer.print('AA:BB', payloadOf(300)),
        throwsA(
          isA<LinkLost>().having((e) => e.message, 'message', contains('重连失败（3 次）')),
        ),
      );
      expect(sleeper.calls, const [
        Duration(milliseconds: 400),
        Duration(milliseconds: 1000),
        Duration(milliseconds: 2000),
      ]);
    });

    test('逐片检查链路：断在写入前也能发现', () async {
      final opener = ScriptedOpener((index) => FakeLink());
      final printer = LabelPrinter(opener.call, sleep: Sleeper().call);
      final payload = payloadOf(400);
      await printer.print('AA:BB', payload);

      final link = opener.links.single;
      expect(link.probes, 1, reason: '开打前先做 0 长度探活写');
      expect(link.written, payload.length);
    });
  });

  group('收尾等待', () {
    test('有 dithering_finish 通知就等通知', () async {
      final sleeper = Sleeper();
      final opener = ScriptedOpener((_) => FakeLink(notify: true)..finishAt = 100);
      final printer = LabelPrinter(opener.call, sleep: sleeper.call);
      final outcome = await printer.print('AA:BB', payloadOf(300));
      expect(outcome.drainByNotify, isTrue);
      expect(sleeper.calls, isEmpty);
    });

    test('没有通知能力按 8 KB/s 估走纸时间', () async {
      final sleeper = Sleeper();
      final opener = ScriptedOpener((_) => FakeLink(notify: false));
      final printer = LabelPrinter(opener.call, sleep: sleeper.call);
      final outcome = await printer.print('AA:BB', payloadOf(4000));
      expect(outcome.drainByNotify, isFalse);
      expect(sleeper.calls, [const Duration(milliseconds: 500)]);
    });
  });

  group('取消与串行', () {
    test('点取消后不再发剩下的分片', () async {
      final opener = ScriptedOpener((_) => FakeLink());
      final printer = LabelPrinter(opener.call, sleep: Sleeper().call);
      var cancelled = false;
      await expectLater(
        printer.print(
          'AA:BB',
          payloadOf(2000),
          onProgress: (sent, total) {
            if (sent == 2) cancelled = true;
          },
          isCancelled: () => cancelled,
        ),
        throwsA(isA<PrintCancelled>()),
      );
      expect(opener.links.single.writes.length, 2);
    });

    test('一张没打完时再点打印会被挡住', () async {
      final gate = Completer<void>();
      final opener = ScriptedOpener((_) => FakeLink()..gate = gate);
      final printer = LabelPrinter(opener.call, sleep: Sleeper().call);

      final first = printer.print('AA:BB', payloadOf(400));
      await Future<void>.delayed(Duration.zero);
      expect(printer.busy, isTrue);
      await expectLater(
        printer.print('AA:BB', payloadOf(400)),
        throwsA(isA<StateError>()),
      );

      gate.complete();
      await first;
      expect(printer.busy, isFalse);
    });
  });
}
