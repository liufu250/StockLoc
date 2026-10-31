/// flutter_blue_plus 版的打印机链路（真机用；单测走 [PrinterLink] 的假实现）。
///
/// 汉印 HM-T260L：服务 `FF00`，写 `FF02`，通知 `FF01`。
/// 连接后读协商到的 MTU（`device.mtuNow`）；Android 上顺手请求 185，
/// 失败就不管——分片会按实际 MTU 收敛在 [20, 180]。
library;

import 'dart:async';
import 'dart:convert';
import 'dart:typed_data';

import 'package:flutter_blue_plus/flutter_blue_plus.dart';

import 'printer_ble.dart';

/// 已连接的一条 BLE 链路。
class BluePlusLink implements PrinterLink {
  BluePlusLink._(this._device, this._writeChar, this._notifyChar, this._hasNotify);

  final BluetoothDevice _device;
  final BluetoothCharacteristic _writeChar;
  final BluetoothCharacteristic? _notifyChar;
  bool _hasNotify;
  StreamSubscription<List<int>>? _notifySub;
  StreamSubscription<BluetoothConnectionState>? _stateSub;
  Completer<void> _waiting = Completer<void>();
  bool _finishedSeen = false;

  /// 连接 + 发现服务 + 挂通知；失败时抛出的异常交给 [friendlyBleError] 翻译。
  static Future<BluePlusLink> connect(
    String address,
    Duration timeout,
    void Function() onDisconnect,
  ) async {
    final device = BluetoothDevice.fromId(address);
    // mtu 传 null：自己请求，避免 MTU 协商失败连带着整个连接失败。
    await device.connect(timeout: timeout, mtu: null);
    try {
      await device.requestMtu(185);
    } catch (_) {
      // 有些机型 / 打印机不接受，按实际协商值走
    }

    final services = await device.discoverServices(timeout: 15);
    BluetoothService? service;
    for (final item in services) {
      if (item.uuid.toString().toLowerCase() == hanmaServiceUuid) {
        service = item;
        break;
      }
    }
    if (service == null) {
      await device.disconnect();
      throw StateError('这台设备没有汉印的 FF00 服务，可能不是 HM-T260L 标签机。');
    }

    BluetoothCharacteristic? writeChar;
    BluetoothCharacteristic? notifyChar;
    for (final char in service.characteristics) {
      final uuid = char.uuid.toString().toLowerCase();
      if (uuid == hanmaWriteUuid) writeChar = char;
      if (uuid == hanmaNotifyUuid) notifyChar = char;
    }
    if (writeChar == null) {
      await device.disconnect();
      throw StateError('打印机没有 FF02 写入特征，无法打印。');
    }

    final link = BluePlusLink._(device, writeChar, notifyChar, false);
    link._stateSub = device.connectionState.listen((state) {
      if (state == BluetoothConnectionState.disconnected) onDisconnect();
    });
    if (notifyChar != null) {
      try {
        await notifyChar.setNotifyValue(true);
        link._hasNotify = true;
        link._notifySub = notifyChar.onValueReceived.listen(link._onNotify);
      } catch (_) {
        // 没有通知也能打印，只是收尾靠估算
        link._hasNotify = false;
      }
    }
    return link;
  }

  void _onNotify(List<int> value) {
    if (utf8.decode(value, allowMalformed: true).contains(ditheringFinish)) {
      _finishedSeen = true;
      if (!_waiting.isCompleted) _waiting.complete();
    }
  }

  @override
  bool get isConnected => _device.isConnected;

  @override
  int get mtu {
    try {
      final value = _device.mtuNow;
      return value >= 23 && value <= 517 ? value : 0;
    } catch (_) {
      return 0;
    }
  }

  @override
  bool get canWriteWithoutResponse => _writeChar.properties.writeWithoutResponse;

  @override
  bool get hasNotify => _hasNotify;

  @override
  void resetFinish() {
    _finishedSeen = false;
    _waiting = Completer<void>();
  }

  @override
  Future<bool> waitFinish(Duration timeout) async {
    if (!_hasNotify) return false;
    if (_finishedSeen) return true;
    try {
      await _waiting.future.timeout(timeout);
      return true;
    } on TimeoutException {
      return false;
    }
  }

  @override
  Future<void> probe() => _writeChar.write(const <int>[], withoutResponse: false, timeout: 3);

  @override
  Future<void> write(Uint8List data, {required bool withResponse}) =>
      _writeChar.write(data, withoutResponse: !withResponse, timeout: 5);

  @override
  Future<void> close() async {
    await _notifySub?.cancel();
    _notifySub = null;
    await _stateSub?.cancel();
    _stateSub = null;
    if (_notifyChar != null && _hasNotify) {
      try {
        await _notifyChar.setNotifyValue(false);
      } catch (_) {
        // 已经断了
      }
    }
    _hasNotify = false;
    try {
      await _device.disconnect();
    } catch (_) {
      // 已经断了
    }
  }
}
