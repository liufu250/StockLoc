import 'dart:async';
import 'dart:convert';
import 'dart:io';
import 'dart:math' as math;

import 'package:flutter/foundation.dart';

import '../data/local_database.dart';
import '../data/sync_engine.dart';
import 'dav_client.dart';
import 'dav_ops.dart';
import 'library.dart';

/// 坚果云 WebDAV 的双向同步。
///
/// 与桌面端同一套目录与线格式（`stockloc/<库>/devices/<设备>/000123.jsonl`）：
/// 先把自己的发件箱转成 op 发布，再按设备游标拉别人的段并重放；
/// 失败只更新状态条，按指数退避重试，绝不清本地库。
class DavSyncEngine extends ChangeNotifier implements SyncController {
  DavSyncEngine({
    required this.db,
    required this.client,
    required this.account,
    required this.library,
    required this.onDataChanged,
  }) : ops = DavOps(db.db);

  final LocalDatabase db;
  final DavApi client;

  /// 坚果云账号（邮箱），与库标识一起构成同步目标。
  final String account;
  final String library;
  final void Function() onDataChanged;
  final DavOps ops;

  String get target => DavOps.cloudTarget(account, library);

  @override
  SyncPhase phase = SyncPhase.idle;
  @override
  DateTime? lastSyncAt;
  @override
  String? lastError;
  @override
  int pendingCount = 0;
  @override
  int conflictCount = 0;

  @override
  bool get busy => phase == SyncPhase.syncing;

  Timer? _timer;
  Future<void>? _inFlight;
  bool _started = false;
  bool _disposed = false;
  bool _manifestOk = true;
  int _attempt = 0;

  String get root => libraryRoot(library);

  @override
  Future<void> start() async {
    if (_started) return;
    _started = true;
    await _refreshCounts();
    await syncNow();
  }

  @override
  void stop() {
    _started = false;
    _timer?.cancel();
    _timer = null;
  }

  @override
  void dispose() {
    _disposed = true;
    _timer?.cancel();
    if (client is DavClient) (client as DavClient).close();
    super.dispose();
  }

  @override
  Future<void> onResume() => syncNow();

  @override
  Future<void> fullSync() => syncNow(full: true);

  @override
  Future<void> syncNow({bool full = false}) {
    if (_disposed) return Future.value();
    final running = _inFlight;
    if (running != null) return running;
    final future = _run(full: full);
    _inFlight = future;
    return future.whenComplete(() => _inFlight = null);
  }

  Future<void> _run({required bool full}) async {
    if (_disposed) return;
    lastError = null;
    _setPhase(SyncPhase.syncing);
    try {
      await ops.switchLibrary(account, library);
      final device = await ops.ensureDeviceId();
      if (full) {
        await db.db.delete('meta', where: "k LIKE 'dav_cursor:%'");
      }
      await client.ensureCollection('$root/devices/$device');
      // 第一次用这个库：远端还没有任何设备时，把本机现有库存作为基线发上去。
      // 离线失败时不标记，下一轮再试。
      if (await ops.meta('dav_baseline') != target) {
        final manifest = await _readManifest();
        final devices = manifest['devices'] as Map? ?? const {};
        if (devices.isEmpty) {
          final count = await ops.baselineFromLocal(target);
          if (count > 0) {
            debugPrint('云同步：本机库存作为基线，共 $count 条 op');
          }
        } else {
          // 远端已经有设备在维护这份数据：不整表覆盖，之后只同步增量。
          await db.setMetaValue('dav_baseline', target);
        }
      }
      await ops.collectOutbox();
      // 手机上的焊接进度（勾选/扣减）也进同一条 op 流，电脑能接着焊
      await ops.publishWeldRecords();
      await ops.finishPublishedOutbox();
      await _publish(device);
      await _pull(device);
      await _writeManifest(device);
      lastSyncAt = DateTime.now();
      await db.markSyncDone(lastSyncAt!);
      _attempt = 0;
      lastError = null;
      _setPhase(SyncPhase.online);
      await _refreshCounts();
      onDataChanged();
      _schedule(ok: true);
    } on DavException catch (error) {
      lastError = davFriendly(error);
      _setPhase(SyncPhase.offline);
      await _refreshCounts();
      _schedule(ok: false);
    } catch (error) {
      lastError = '同步失败：$error';
      _setPhase(SyncPhase.offline);
      await _refreshCounts();
      _schedule(ok: false);
    }
  }

  // ---------------- 发布 ----------------

  Future<void> _publish(String device) async {
    final rows = await ops.unpublished(device);
    if (rows.isEmpty) return;
    for (final (first, chunk) in ops.chunk(rows)) {
      if (_disposed) return;
      final name = ops.segmentName(first);
      final rel = '$root/devices/$device/$name';
      final tmp =
          '$root/devices/$device/.$name.tmp-'
          '${DateTime.now().microsecondsSinceEpoch.toRadixString(16)}';
      final data = ops.encodeSegment(chunk);
      try {
        await client.put(tmp, data);
        try {
          await client.move(tmp, rel, overwrite: false);
        } on DavException catch (error) {
          if (error.status != 409 && error.status != 412) rethrow;
          // 上次发完没来得及标记 published：内容一致就当已发布。
          final existing = await client.get(rel);
          if (!_sameBytes(existing, data)) rethrow;
        }
      } finally {
        try {
          await client.delete(tmp);
        } on DavException {
          // 临时文件删不掉不影响这次发布。
        }
      }
      await ops.markPublished(chunk);
      await ops.finishOutbox(chunk);
      await _rememberSegments(name, first, chunk.length);
    }
  }

  static bool _sameBytes(List<int> left, List<int> right) {
    if (left.length != right.length) return false;
    for (var index = 0; index < left.length; index++) {
      if (left[index] != right[index]) return false;
    }
    return true;
  }

  /// 记下自己发布过的段，写进 manifest 让别的设备少下载。
  Future<void> _rememberSegments(String name, int first, int count) async {
    final raw = await ops.meta('dav_segments');
    final list = <Map<String, dynamic>>[];
    if (raw != null && raw.isNotEmpty) {
      try {
        for (final item in jsonDecode(raw) as List) {
          if (item is Map) list.add(Map<String, dynamic>.from(item));
        }
      } catch (_) {
        list.clear();
      }
    }
    list.add({'name': name, 'first': first, 'last': first + count - 1});
    await db.setMetaValue('dav_segments', jsonEncode(list));
  }

  // ---------------- 拉取 ----------------

  Future<void> _pull(String device) async {
    List<DavEntry> devices;
    try {
      devices = await client.propfind('$root/devices', depth: 1);
    } on DavException catch (error) {
      if (error.status == 404) return;
      rethrow;
    }
    final manifest = await _readManifest();
    for (final entry in devices) {
      if (!entry.isDir || entry.name == device) continue;
      if (!RegExp(r'^[0-9a-f]{12}$').hasMatch(entry.name)) continue;
      await _pullDevice(entry.name, manifest);
    }
  }

  Future<void> _pullDevice(String device, Map<String, dynamic> manifest) async {
    final dir = '$root/devices/$device';
    List<DavEntry> entries;
    try {
      entries = await client.propfind(dir, depth: 1);
    } on DavException catch (error) {
      if (error.status == 404) return;
      rethrow;
    }

    final files = <int, (String, bool)>{};
    for (final entry in entries) {
      if (entry.isDir) continue;
      final match = RegExp(r'^(\d{6,})\.jsonl(\.gz)?$').firstMatch(entry.name);
      if (match == null) continue;
      final first = int.tryParse(match.group(1)!) ?? 0;
      final gz = match.group(2) != null;
      final previous = files[first];
      if (previous == null || (previous.$2 && !gz)) {
        files[first] = (entry.name, gz);
      }
    }

    final known = <String, int>{};
    final info = (manifest['devices'] as Map?)?[device];
    if (info is Map) {
      for (final item in (info['segments'] as List?) ?? const []) {
        if (item is! Map || item['name'] == null) continue;
        final last = int.tryParse('${item['last'] ?? ''}') ?? 0;
        if (last > 0) known['${item['name']}'] = last;
      }
    }

    var cursor = int.tryParse(await ops.cursor(device)) ?? 0;
    for (final first in files.keys.toList()..sort()) {
      if (_disposed) return;
      final (name, gz) = files[first]!;
      if (known[name] != null && known[name]! <= cursor) continue;
      if (first > cursor + 1) break; // 缺段：等对方补上，别跳过
      List<int> bytes;
      try {
        bytes = await client.get('$dir/$name');
      } on DavException catch (error) {
        if (error.status == 404) break;
        rethrow;
      }
      if (gz) {
        try {
          bytes = gzip.decode(bytes);
        } catch (_) {
          break;
        }
      }
      final parsed = _parseSegment(device, first, bytes);
      if (parsed == null) break; // 不完整 / 版本更新：游标不动
      if (parsed.rows.isNotEmpty) {
        await ops.applyRemote(parsed.rows);
      }
      if (parsed.last > cursor) {
        cursor = parsed.last;
        await ops.setCursor(device, cursor);
      }
    }
  }

  /// 解析一个段；不完整返回 null（本轮跳过）。
  ///
  /// 坏行只跳过那一行；末行没有换行说明还在上传，整段不用。
  _Segment? _parseSegment(String device, int first, List<int> bytes) {
    if (bytes.isEmpty || bytes.last != 0x0A) return null;
    final text = utf8.decode(bytes, allowMalformed: true);
    final lines = text.split('\n')..removeLast();
    final rows = <Map<String, dynamic>>[];
    var last = first - 1;
    for (final line in lines) {
      if (line.trim().isEmpty) continue;
      Object? decoded;
      try {
        decoded = jsonDecode(line);
      } catch (_) {
        continue;
      }
      if (decoded is! Map) continue;
      final raw = Map<String, dynamic>.from(decoded);
      // 比本机新的 op 版本：不应用、也不越过它（读端保守，等升级）。
      final version = raw['v'];
      if (version is int && version > kDavSchemaVersion) return null;
      final validated = _validate(raw, device, first);
      if (validated == null) {
        final seq = raw['seq'];
        if (seq is int && seq >= first) last = math.max(last, seq);
        continue;
      }
      rows.add(validated);
      last = math.max(last, (validated['seq'] as int));
    }
    return _Segment(rows, last);
  }

  Map<String, dynamic>? _validate(
    Map<String, dynamic> raw,
    String device,
    int first,
  ) {
    final version = raw['v'];
    // v2 = 板子库 / 焊接进度；v3 = 盒子存储方式字段。手机支持到 3。
    // 更老的手机（只认 1）遇到 2 会停在原地提示升级，不会跳过并推进游标。
    if (version is! int || version < 1 || version > kDavSchemaVersion) {
      return null;
    }
    final seq = raw['seq'];
    if (seq is! int || seq < first || seq >= first + kDavSegmentMaxOps) {
      return null;
    }
    if (raw['dev'] != device) return null;
    if (raw['op_id'] != '$device-${seq.toString().padLeft(8, '0')}') {
      return null;
    }
    final hlc = raw['hlc'];
    if (hlc is! String ||
        !RegExp(r'^\d{13}-\d{4}-[0-9a-f]{12}$').hasMatch(hlc) ||
        !hlc.endsWith(device)) {
      return null;
    }
    final tbl = raw['tbl'];
    final fields = switch (tbl) {
      'boxes' => kDavBoxFields,
      'slots' => kDavSlotFields,
      'parts' => kDavPartFields,
      'bom' => const {'qty'},
      'pending' => const {'qty'},
      'boards' => kDavBoardFields,
      'weld' => kDavWeldFields,
      _ => null,
    };
    if (fields == null) return null;
    final field = (raw['field'] ?? '').toString();
    if (field.isNotEmpty && !fields.contains(field)) return null;
    final kind = (raw['kind'] ?? 'set').toString();
    if (!kDavKinds.contains(kind)) return null;

    final key = raw['key'];
    if (key is! Map) return null;
    final keyMap = Map<String, dynamic>.from(key);
    final required = switch (tbl) {
      'boxes' => const ['uid'],
      'slots' => const ['box', 'row', 'col'],
      'parts' => const ['pn'],
      'bom' => const ['parent', 'child'],
      'boards' => const ['uid'],
      'weld' => const ['board'],
      _ => const ['pn'],
    };
    for (final name in required) {
      if (!keyMap.containsKey(name)) return null;
      if ((name == 'row' || name == 'col') && keyMap[name] is! int) return null;
      if (name != 'row' && name != 'col' && keyMap[name] is! String) {
        return null;
      }
    }
    if (field == 'qty' && raw.containsKey('new')) {
      final value = raw['new'];
      if (value != null && value is! num) return null;
    }
    if ((kind == 'create' || kind == 'adopt' || kind == 'baseline') &&
        (tbl == 'boxes' || tbl == 'slots' || tbl == 'parts') &&
        raw['new'] is! Map) {
      return null;
    }
    if (kind == 'delta' && tbl == 'slots' && field == 'qty') {
      if (raw['delta'] is! num) return null;
    }
    if ((tbl == 'boards' || tbl == 'weld') &&
        (kind == 'create' ||
            kind == 'adopt' ||
            kind == 'set' ||
            kind == 'baseline') &&
        raw['new'] is! Map) {
      return null;
    }

    return {
      'v': version,
      'op_id': raw['op_id'],
      'dev': device,
      'seq': seq,
      'hlc': hlc,
      'ts': (raw['ts'] ?? '').toString(),
      'batch': (raw['batch'] ?? '').toString(),
      'action': (raw['action'] ?? '').toString(),
      'tbl': tbl,
      'key': keyMap,
      'field': field,
      'kind': kind,
      if (raw.containsKey('old')) 'old': raw['old'],
      if (raw.containsKey('new')) 'new': raw['new'],
      if (raw['delta'] is num) 'delta': (raw['delta'] as num).toDouble(),
    };
  }

  // ---------------- manifest ----------------

  Future<Map<String, dynamic>> _readManifest() async {
    _manifestOk = true;
    try {
      final bytes = await client.get(manifestPath(library));
      final data = jsonDecode(utf8.decode(bytes, allowMalformed: true));
      if (data is Map) {
        final map = Map<String, dynamic>.from(data);
        if (map['devices'] is! Map) map['devices'] = <String, dynamic>{};
        return map;
      }
      _manifestOk = false;
    } on DavException catch (error) {
      if (error.status != 404) {
        // 读不到就别覆盖别人的 ack / 吊销标记。
        _manifestOk = false;
      }
    } catch (_) {
      _manifestOk = false;
    }
    return {'v': 1, 'devices': <String, dynamic>{}};
  }

  Future<void> _writeManifest(String device) async {
    if (!_manifestOk) return;
    final manifest = await _readManifest();
    if (!_manifestOk) return;
    final devices = Map<String, dynamic>.from(
      manifest['devices'] as Map? ?? const {},
    );
    final previous = devices[device] is Map
        ? Map<String, dynamic>.from(devices[device] as Map)
        : {};
    final cursors = <String, int>{};
    final rows = await db.db.query(
      'meta',
      columns: ['k', 'v'],
      where: "k LIKE 'dav_cursor:%'",
    );
    for (final row in rows) {
      final key = '${row['k']}'.substring('dav_cursor:'.length);
      cursors[key] = int.tryParse('${row['v']}') ?? 0;
    }
    final maxSeq = (await db.db.rawQuery(
      'SELECT MAX(seq) AS m FROM dav_ops WHERE device = ?',
      [device],
    )).firstOrNull?['m'];
    final segments = <Map<String, dynamic>>[];
    final rawSegments = await ops.meta('dav_segments');
    if (rawSegments != null && rawSegments.isNotEmpty) {
      try {
        for (final item in jsonDecode(rawSegments) as List) {
          if (item is Map) segments.add(Map<String, dynamic>.from(item));
        }
      } catch (_) {
        segments.clear();
      }
    }
    devices[device] = {
      ...previous,
      'name': '手机',
      'platform': Platform.isAndroid
          ? 'Android'
          : (Platform.isIOS ? 'iOS' : 'Flutter'),
      'published_seq': maxSeq is num ? maxSeq.toInt() : 0,
      'last_seen': utcStamp(),
      'acked': cursors,
      'segments': segments,
      'schema': 1,
      'revoked': previous['revoked'] == true,
      'updated':
          '${utcStamp()}-${DateTime.now().microsecond.toString().padLeft(6, '0')}',
    };
    final body = utf8.encode(
      jsonEncode({'v': 1, ...manifest, 'devices': devices}),
    );
    final tmp = '$root/manifest.$device.tmp';
    try {
      await client.put(tmp, body);
      await client.move(tmp, manifestPath(library), overwrite: true);
    } on DavException {
      // manifest 只是优化（ack / 段列表）；写不进去不影响数据同步。
      try {
        await client.delete(tmp);
      } on DavException {
        // 忽略
      }
    }
  }

  // ---------------- 状态 ----------------

  Future<void> _refreshCounts() async {
    final stats = await db.stats();
    pendingCount = stats['outbox'] ?? 0;
    conflictCount = stats['conflicts'] ?? 0;
    lastSyncAt ??= await db.lastSyncAt;
  }

  void _setPhase(SyncPhase next) {
    if (_disposed) return;
    phase = next;
    notifyListeners();
  }

  void _schedule({required bool ok}) {
    if (!_started || _disposed) return;
    _timer?.cancel();
    final Duration delay;
    if (ok) {
      delay = const Duration(seconds: 60);
    } else {
      final seconds = math.min(60, 1 << math.min(_attempt, 6));
      _attempt++;
      delay = Duration(seconds: seconds);
    }
    _timer = Timer(delay, () {
      if (!_disposed) syncNow();
    });
  }
}

class _Segment {
  _Segment(this.rows, this.last);

  final List<Map<String, dynamic>> rows;
  final int last;
}
