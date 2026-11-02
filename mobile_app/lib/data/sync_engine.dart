import 'dart:async';
import 'dart:convert';
import 'dart:math' as math;

import 'package:flutter/foundation.dart';

import '../api.dart';
import 'local_database.dart';

/// 顶部状态条用的同步阶段。
enum SyncPhase { idle, syncing, online, offline }

class SyncException implements Exception {
  SyncException(this.message);

  final String message;

  @override
  String toString() => message;
}

/// 顶部状态条 / 设置页需要的最小同步接口。
///
/// 局域网直连（[SyncEngine]）与坚果云（`DavSyncEngine`）各实现一份，
/// [AppState.sync] 只暴露这些成员，页面不用关心后端是哪一个。
abstract class SyncController implements Listenable {
  SyncPhase get phase;
  DateTime? get lastSyncAt;
  String? get lastError;
  int get pendingCount;
  int get conflictCount;
  bool get busy;

  Future<void> start();
  void stop();
  void dispose();
  Future<void> onResume();
  Future<void> syncNow({bool full = false});
  Future<void> fullSync();
}

/// 本地库 ←→ 这台电脑 的双向同步。
///
/// 顺序固定（契约 §4.8）：鉴权探活 → 没快照就全量 → 按 FIFO 推发件箱 →
/// 拉 `/api/changes` 到 `has_more=false`。先推后拉，避免「刚改的值被旧状态
/// 盖一下又弹回来」。
///
/// 失败不弹框：只把 [phase] / [lastError] 交给顶部状态条，按指数退避重试。
class SyncEngine extends ChangeNotifier implements SyncController {
  SyncEngine({
    required this.db,
    required this.api,
    required this.onUnauthorized,
    required this.onDataChanged,
    this.serverId,
  });

  final LocalDatabase db;
  final ApiClient? Function() api;
  final void Function() onUnauthorized;
  final void Function() onDataChanged;

  /// 上次配对时记下的电脑 id；非空时每次同步前先核对，绝不把改动推到另一台电脑。
  final String? Function()? serverId;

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

  Timer? _timer;
  Future<void>? _inFlight;
  bool _started = false;
  bool _disposed = false;
  int _attempt = 0;

  @override
  bool get busy => phase == SyncPhase.syncing;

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
    super.dispose();
  }

  /// App 回前台 / 手动点状态条：立刻同步，不等定时器。
  @override
  Future<void> onResume() => syncNow();

  /// 全量重灌（设置页「重新同步」/ 游标失效）。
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
    final client = api();
    if (client == null) {
      _setPhase(SyncPhase.offline);
      return;
    }
    _setPhase(SyncPhase.syncing);
    try {
      // 0. 先核对「还是不是上次那台电脑」。server_id 对不上就什么都不发，
      //    交给 AppState 的 mDNS 找回逻辑处理。
      final expected = serverId?.call() ?? '';
      if (expected.isNotEmpty) {
        final health = await client.health();
        if (health.serverId.isNotEmpty && health.serverId != expected) {
          throw ApiException(
            status: 409,
            code: 'wrong_server',
            message: '这个地址上现在是另一台电脑',
          );
        }
      }

      // 1. 鉴权探活（401 会走 onUnauthorized，回配对页）。
      await client.meta();

      // 2. 首次 / 被清 / 手动全量 → snapshot。
      final needSnapshot = full ||
          !(await db.hasSnapshot) ||
          (await db.syncedCursor).isEmpty;
      if (needSnapshot) {
        final snapshot = await client.snapshot();
        await db.applySnapshot(snapshot);
      }

      // 3. 推发件箱（严格 FIFO）。
      await _push(client);

      // 4. 拉增量。
      await _pull(client);

      lastSyncAt = DateTime.now();
      await db.markSyncDone(lastSyncAt!);
      _attempt = 0;
      lastError = null;
      _setPhase(SyncPhase.online);
      await _refreshCounts();
      onDataChanged();
      _schedule(ok: true);
    } on _RetryLater catch (error) {
      lastError = error.message;
      _setPhase(SyncPhase.offline);
      await _refreshCounts();
      _schedule(ok: false);
    } on ApiException catch (error) {
      if (error.status == 401) {
        onUnauthorized();
        _setPhase(SyncPhase.offline);
        return;
      }
      if (error.code == 'cursor_ahead') {
        // App 连到了另一个库：丢游标，下一次走全量。
        await db.setMetaValue('synced_cursor', '');
        await db.setMetaValue('initial_synced', '0');
        _attempt = 0;
        _schedule(ok: false);
      } else {
        lastError = friendlyError(error);
        _schedule(ok: false);
      }
      _setPhase(SyncPhase.offline);
      await _refreshCounts();
    } catch (error) {
      lastError = '同步失败：$error';
      _setPhase(SyncPhase.offline);
      await _refreshCounts();
      _schedule(ok: false);
    }
  }

  // ---------------- 推 ----------------

  Future<void> _push(ApiClient client) async {
    final entries = await db.outbox(pendingOnly: true, limit: 200);
    for (final entry in entries) {
      if (_disposed) return;
      if (entry.status == 'conflict') continue;
      await db.markOutbox(entry.intentId, 'sending');
      try {
        final response = await _send(client, entry);
        await _applySuccess(entry, response);
        await db.markOutbox(entry.intentId, 'done');
      } on ApiException catch (error) {
        if (error.status == 401) rethrow;
        if (error.status == 409) {
          await _markConflict(entry, error);
          continue;
        }
        if (error.status == 412) {
          final retried = await _retryAfter412(client, entry);
          if (retried) continue;
          await db.markOutbox(entry.intentId, 'rejected',
              lastError: friendlyError(error),
              errorDetail: jsonEncode(error.detail ?? const {}),
              bumpTries: true);
          continue;
        }
        if (error.status == 404 ||
            error.status == 422 ||
            error.status == 403 ||
            error.status == 400) {
          await db.markOutbox(entry.intentId, 'rejected',
              lastError: friendlyError(error),
              errorDetail: jsonEncode(error.detail ?? const {}),
              bumpTries: true);
          continue;
        }
        // 429 / 503 / 网络：本条可能已生效，必须用同一个 intent_id 重发。
        await db.markOutbox(entry.intentId, 'pending',
            lastError: friendlyError(error), bumpTries: true);
        throw _RetryLater(error.isNetwork
            ? '连不上电脑，改动先留在本机'
            : '电脑正忙，稍后自动重试');
      } catch (_) {
        await db.markOutbox(entry.intentId, 'pending',
            lastError: '同步中断，稍后重试', bumpTries: true);
        throw _RetryLater('同步中断，稍后自动重试');
      }
    }
    await _refreshCounts();
  }

  Future<Map<String, dynamic>> _send(ApiClient client, OutboxEntry entry) {
    final body = entry.body;
    switch (entry.kind) {
      case 'cell_patch':
        return client.patchSlot(entry.boxUid, entry.row!, entry.col!, body);
      case 'cell_delete':
        return client.deleteSlot(entry.boxUid, entry.row!, entry.col!, body);
      case 'pending_add':
        return client.addPending(body);
      case 'pending_patch':
        return client.patchPending(entry.target, body);
      case 'pending_delete':
        return client.deletePending(entry.target, body);
      case 'stock_in':
        return client.stockInCommit(body);
      default:
        throw ApiException(
          status: 400,
          code: 'bad_request',
          message: '未知的同步动作（${entry.kind}）',
        );
    }
  }

  Future<void> _applySuccess(
    OutboxEntry entry,
    Map<String, dynamic> response,
  ) async {
    final cursor = (response['cursor'] ?? '').toString();
    switch (entry.kind) {
      case 'cell_patch':
      case 'cell_delete':
        final stillPending = await db.hasPendingForCell(
          entry.boxUid,
          entry.row!,
          entry.col!,
          exceptIntent: entry.intentId,
        );
        await db.applyWriteResponse(
          boxUid: entry.boxUid,
          row: entry.row!,
          col: entry.col!,
          response: response,
          keepDirtyIfPending: stillPending,
        );
        break;
      case 'pending_add':
        final items = response['items'];
        if (items is List) {
          for (final item in items.whereType<Map>()) {
            await db.acceptPendingItem(
              Map<String, dynamic>.from(item),
              replacePn: entry.target,
              cursor: cursor,
            );
          }
        }
        break;
      case 'pending_patch':
        final item = response['item'];
        if (item is Map) {
          await db.acceptPendingItem(
            Map<String, dynamic>.from(item),
            replacePn: entry.target,
            cursor: cursor,
          );
        }
        break;
      case 'pending_delete':
        await db.removePendingLocal(entry.target);
        break;
      case 'stock_in':
        final results = response['results'];
        if (results is List) {
          for (final item in results.whereType<Map>()) {
            await db.applyStockInResult(
              Map<String, dynamic>.from(item),
              cursor: cursor,
            );
          }
        }
        break;
    }
    onDataChanged();
  }

  Future<void> _markConflict(OutboxEntry entry, ApiException error) async {
    final detail = error.detail ?? const <String, dynamic>{};
    await db.markOutbox(
      entry.intentId,
      'conflict',
      lastError: friendlyError(error),
      errorDetail: jsonEncode(detail),
      bumpTries: true,
    );
    if (entry.isCell) {
      await db.markCellConflict(entry.boxUid, entry.row!, entry.col!);
    } else if (entry.kind == 'pending_patch') {
      await db.markPendingConflict(entry.target);
    }
    onDataChanged();
  }

  /// 412 = 缺 base（客户端没缓存过前置 HLC）。重新读该格，补上 base 再试一次。
  Future<bool> _retryAfter412(ApiClient client, OutboxEntry entry) async {
    if (!entry.isCell) return false;
    final Map<String, dynamic> detail;
    try {
      detail = await client.slotJson(entry.boxUid, entry.row!, entry.col!);
    } on ApiException {
      return false;
    }
    await _cacheSlotDetail(entry.boxUid, entry.row!, entry.col!, detail);

    final body = entry.body;
    final set = body['set'];
    final fields = <String>[
      if (set is Map) ...set.keys.map((key) => key.toString()),
      if (set is! Map || set.isEmpty) 'pn',
    ];
    final hlc = detail['base'] is Map
        ? (detail['base'] as Map)['hlc']
        : null;
    if (hlc is! Map) return false;
    body['base'] = {
      'hlc': {
        for (final field in fields) field: hlc[field],
        'pn': hlc['pn'],
        '*': hlc['*'],
      }
    };
    await db.markOutbox(
      entry.intentId,
      'sending',
      payload: jsonEncode(body),
      bumpTries: true,
    );
    final fresh = await db.outboxEntry(entry.intentId);
    if (fresh == null) return false;
    try {
      final response = await _send(client, fresh);
      await _applySuccess(fresh, response);
      await db.markOutbox(fresh.intentId, 'done');
      return true;
    } on ApiException catch (error) {
      if (error.status == 409) {
        await _markConflict(fresh, error);
        return true; // 已按冲突处理，不再 rejected
      }
      return false;
    }
  }

  // ---------------- 拉 ----------------

  Future<void> _pull(ApiClient client) async {
    var cursor = await db.syncedCursor;
    if (cursor.isEmpty) return;
    for (var page = 0; page < 100; page++) {
      final body = await client.changes(since: cursor);
      final applied = await db.applyChanges(body);
      if (applied.resetRequired) {
        final snapshot = await client.snapshot();
        await db.applySnapshot(snapshot);
        return;
      }
      if (!applied.hasMore) return;
      cursor = applied.cursor;
    }
  }

  // ---------------- 冲突处理 ----------------

  /// 「用我的覆盖」：重新读服务端拿新 base，再用**新的** intent_id 提交。
  Future<void> resolveMine(OutboxEntry entry) async {
    final client = api();
    if (client == null) throw SyncException('连不上电脑，先恢复连接再处理冲突。');
    try {
      final detail = await client.slotJson(entry.boxUid, entry.row!, entry.col!);
      await _cacheSlotDetail(entry.boxUid, entry.row!, entry.col!, detail);
      final hlc = detail['base'] is Map
          ? (detail['base'] as Map)['hlc']
          : null;
      if (hlc is! Map) throw SyncException('电脑没有给出这一格的版本信息。');

      final body = entry.body;
      if (entry.kind == 'cell_delete') {
        body['base'] = {
          'hlc': {'pn': hlc['pn'], '*': hlc['*']}
        };
      } else {
        final set = body['set'];
        final fields = set is Map
            ? set.keys.map((key) => key.toString()).toList()
            : <String>['pn'];
        body['base'] = {
          'hlc': {
            for (final field in fields) field: hlc[field],
            'pn': hlc['pn'],
            '*': hlc['*'],
          }
        };
      }
      await db.enqueueConflictRetry(entry, body);
      onDataChanged();
      await syncNow();
    } on ApiException catch (error) {
      throw SyncException(friendlyError(error));
    }
  }

  /// 「用对方的」：把 409 里的当前值写回本地，丢掉我这条修改。
  Future<void> resolveTheirs(OutboxEntry entry) async {
    var current = entry.detail['current'];
    Map<String, dynamic>? baseHlc;
    if (current is! Map) {
      final client = api();
      if (client == null) throw SyncException('连不上电脑，先恢复连接再处理冲突。');
      try {
        final detail =
            await client.slotJson(entry.boxUid, entry.row!, entry.col!);
        await _cacheSlotDetail(entry.boxUid, entry.row!, entry.col!, detail);
        current = detail['cell'];
        final hlc = detail['base'] is Map
            ? (detail['base'] as Map)['hlc']
            : null;
        if (hlc is Map) {
          baseHlc = hlc.map(
            (key, value) => MapEntry(key.toString(), value?.toString()),
          );
        }
      } on ApiException catch (error) {
        throw SyncException(friendlyError(error));
      }
    }
    await db.applyServerCell(
      boxUid: entry.boxUid,
      row: entry.row!,
      col: entry.col!,
      cell: current is Map ? Map<String, dynamic>.from(current) : null,
      baseHlc: baseHlc,
    );
    await db.markOutbox(entry.intentId, 'discarded');
    onDataChanged();
    await syncNow();
  }

  /// 打开格位详情时顺手把 `base.hlc` 缓存下来（离线编辑要用它当前置条件）。
  Future<void> refreshSlotBase(String boxUid, int row, int col) async {
    final client = api();
    if (client == null) return;
    try {
      final detail = await client.slotJson(boxUid, row, col);
      await _cacheSlotDetail(boxUid, row, col, detail);
      onDataChanged();
    } on ApiException {
      // 离线 / 401：保持本地缓存，编辑照样能进发件箱。
    }
  }

  Future<void> _cacheSlotDetail(
    String boxUid,
    int row,
    int col,
    Map<String, dynamic> detail,
  ) async {
    final base = detail['base'];
    final hlc = base is Map ? base['hlc'] : null;
    final cell = detail['cell'];
    final part = detail['part'];
    await db.cacheSlotBase(
      boxUid,
      row,
      col,
      hlc is Map
          ? hlc.map(
              (key, value) => MapEntry(key.toString(), value?.toString()),
            )
          : const {},
      cell: cell is Map ? Map<String, dynamic>.from(cell) : null,
      part: part is Map ? Map<String, dynamic>.from(part) : null,
      boxRev: (detail['box_rev'] ?? '').toString(),
    );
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

class _RetryLater implements Exception {
  _RetryLater(this.message);

  final String message;
}
