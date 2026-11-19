/// 焊接助手的本地状态：按板子存勾选与扣减记录，扣库存走本地库 + 发件箱。
///
/// 语义对齐电脑端 `stockloc/ui/weld_page.py`：
/// - 勾选 = 已焊 + 从该库位扣这一行用量（库存可为负）；
/// - 取消 = 把扣掉的量还回该库位；
/// - 未匹配的行只有「已焊」标记，不碰库存；
/// - 重开同一块板不重复扣：恢复时校验「当前数量 == 扣前值 − 已扣量」；
/// - 「开始下一块板」清空勾选，库存保持已扣。
library;

import 'dart:async';
import 'dart:convert';
import 'dart:io';

import 'package:flutter/foundation.dart';
import 'package:path/path.dart' as p;
import 'package:path_provider/path_provider.dart';

import '../data/local_database.dart';
import 'weld_bom.dart';
import 'weld_match.dart';
import 'weld_source.dart';

/// 一笔扣减记录（写入 meta，重启后据此恢复）。
class WeldPicked {
  const WeldPicked({
    required this.token,
    required this.boxUid,
    required this.row,
    required this.col,
    required this.before,
    required this.used,
  });

  final String token;
  final String boxUid;
  final int row;
  final int col;

  /// 扣之前该库位的数量；`null` = 当时数量未知，按 0 扣。
  final double? before;
  final double used;

  Map<String, Object?> toJson() => {
    'token': token,
    'box': boxUid,
    'row': row,
    'col': col,
    'before': before,
    'used': used,
  };

  static WeldPicked? fromJson(Object? raw) {
    if (raw is! Map) return null;
    final token = cleanText(raw['token']);
    final box = cleanText(raw['box']);
    final row = raw['row'];
    final col = raw['col'];
    final used = raw['used'];
    if (token.isEmpty || box.isEmpty || row is! int || col is! int) return null;
    if (used is! num) return null;
    final before = raw['before'];
    return WeldPicked(
      token: token,
      boxUid: box,
      row: row,
      col: col,
      before: before is num ? before.toDouble() : null,
      used: used.toDouble(),
    );
  }
}

/// 最近打开过的板子（「换板」用）。
class WeldRecentBoard {
  const WeldRecentBoard({
    required this.key,
    required this.title,
    required this.path,
    required this.rows,
    required this.savedAt,
  });

  final String key;
  final String title;
  final String path;
  final int rows;
  final String savedAt;

  Map<String, Object?> toJson() => {
    'key': key,
    'title': title,
    'path': path,
    'rows': rows,
    'saved_at': savedAt,
  };

  static WeldRecentBoard? fromJson(Object? raw) {
    if (raw is! Map) return null;
    final key = cleanText(raw['key']);
    final path = cleanText(raw['path']);
    if (key.isEmpty || path.isEmpty) return null;
    return WeldRecentBoard(
      key: key,
      title: cleanText(raw['title']),
      path: path,
      rows: raw['rows'] is num ? (raw['rows'] as num).toInt() : 0,
      savedAt: cleanText(raw['saved_at']),
    );
  }
}

/// 一块板子的持久化记录。
class WeldBoardRecord {
  WeldBoardRecord({
    required this.key,
    required this.title,
    required this.htmlPath,
    this.picked = const {},
    this.welded = const {},
    this.weldedAt = const {},
    this.skipped = const {},
    this.savedAt = '',
  });

  final String key;
  final String title;
  final String htmlPath;
  final Map<String, WeldPicked> picked;
  final Set<String> welded;

  /// 焊完时间（token → ISO8601），「已焊接」分组按它倒序。
  final Map<String, String> weldedAt;

  /// 手动「跳过此元件」的行（按行 token 存），不扣库存。
  final Set<String> skipped;
  final String savedAt;

  Map<String, Object?> toJson() => {
    'version': 1,
    'key': key,
    'title': title,
    'html': htmlPath,
    'saved_at': savedAt,
    'solder': [for (final item in picked.values) item.toJson()],
    'welded': welded.toList()..sort(),
    'welded_at': weldedAt,
    'skipped': skipped.toList()..sort(),
  };

  static WeldBoardRecord? fromJson(Object? raw, {String fallbackKey = ''}) {
    if (raw is! Map) return null;
    final key = cleanText(raw['key']).isEmpty
        ? fallbackKey
        : cleanText(raw['key']);
    if (key.isEmpty) return null;
    final picked = <String, WeldPicked>{};
    final solder = raw['solder'];
    if (solder is List) {
      for (final item in solder) {
        final entry = WeldPicked.fromJson(item);
        if (entry != null) picked.putIfAbsent(entry.token, () => entry);
      }
    }
    final welded = <String>{};
    final weldedRaw = raw['welded'];
    if (weldedRaw is List) {
      for (final item in weldedRaw) {
        final token = cleanText(item);
        if (token.isNotEmpty) welded.add(token);
      }
    }
    final weldedAt = <String, String>{};
    final weldedAtRaw = raw['welded_at'];
    if (weldedAtRaw is Map) {
      for (final entry in weldedAtRaw.entries) {
        final token = cleanText(entry.key);
        final at = cleanText(entry.value);
        if (token.isNotEmpty && at.isNotEmpty) weldedAt[token] = at;
      }
    }
    final skipped = <String>{};
    final skippedRaw = raw['skipped'];
    if (skippedRaw is List) {
      for (final item in skippedRaw) {
        final token = cleanText(item);
        if (token.isNotEmpty) skipped.add(token);
      }
    }
    return WeldBoardRecord(
      key: key,
      title: cleanText(raw['title']),
      htmlPath: cleanText(raw['html']),
      picked: picked,
      welded: welded,
      weldedAt: weldedAt,
      skipped: skipped,
      savedAt: cleanText(raw['saved_at']),
    );
  }
}

/// 焊接助手的内存状态 + 本地库读写。
///
/// 页面只跟这个对象打交道；纯逻辑（解析/匹配/排序）在别的文件里，方便单测。
class WeldDesk extends ChangeNotifier {
  WeldDesk({required this.db, this.storageDir, this.onStockChanged});

  final LocalDatabase db;
  final Directory? storageDir;
  final VoidCallback? onStockChanged;

  WeldBoard? board;
  List<WeldRowMatch> rows = const [];
  List<WeldRecentBoard> recent = const [];
  String? htmlPath;
  String? error;
  String? loadNote;
  bool busy = false;

  final Map<String, WeldSlot> _manual = {};
  final Map<String, WeldPicked> _picked = {};
  final Set<String> _welded = {};
  final Map<String, String> _weldedAt = {};
  final Set<String> _skipped = {};
  List<WeldSlot> _inventory = const [];

  Map<String, WeldPicked> get picked => Map.unmodifiable(_picked);
  Set<String> get welded => Set.unmodifiable(_welded);

  /// 焊完时间（token → ISO8601）；没记录的组排在「已焊接」分组最后。
  Map<String, String> get weldedAt => Map.unmodifiable(_weldedAt);

  /// 已跳过 = 用户点了「跳过此元件」的行（不扣库存，也不参与推荐）。
  Set<String> get skipped => Set.unmodifiable(_skipped);

  bool isSkipped(WeldRowMatch item) => _skipped.contains(item.row.token);

  /// 已焊 = 勾了库位的行 + 只有标记的行。
  int get done => rows.where(isDone).length;

  bool isDone(WeldRowMatch item) {
    final token = item.row.token;
    return _picked.containsKey(token) || _welded.contains(token);
  }

  WeldPicked? pickedFor(String token) => _picked[token];

  bool isManual(String token) => _manual.containsKey(token);

  /// 用户手动挑的库位（"活动库位"），没挑过就是 null。
  WeldSlot? manualSlotFor(String token) => _manual[token];

  Future<Directory> _dir() async =>
      storageDir ??
      Directory(p.join((await getApplicationSupportDirectory()).path, 'weld'));

  static String metaKey(String boardKey) => 'weld.board.$boardKey';
  static const String _recentKey = 'weld.recent';

  // ---------------- 打开 / 导入 ----------------

  /// 打开一份离线 HTML（[sourcePath] 是用户选的文件）。
  ///
  /// 文件会复制到应用私有目录（`weld/<板子 hash>.html`），
  /// 原文件被系统清掉、换个位置也不影响下次打开。
  ///
  /// 19 MB 的导出不整读成字符串：读字节 → 只解 BOM 那一小段（见
  /// [parseWeldHtmlBytes]）→ 立刻丢掉字节引用；复制用 [File.copy]（流式）。
  Future<bool> openHtml(String sourcePath, {String? sourceName}) async {
    busy = true;
    error = null;
    loadNote = null;
    notifyListeners();
    try {
      await _openHtml(sourcePath, sourceName);
      busy = false;
      notifyListeners();
      return true;
    } catch (problem) {
      busy = false;
      error = describeWeldOpenError(problem);
      notifyListeners();
      return false;
    }
  }

  Future<void> _openHtml(String sourcePath, String? sourceName) async {
    final file = File(sourcePath);
    if (!await file.exists()) {
      throw WeldStageError('打开', '文件已经不在了：$sourcePath');
    }
    final length = await file.length();
    if (length == 0) {
      throw WeldParseException('文件是空的。请确认导出的是「焊接辅助工具 → 导出 → 离线 Html」。');
    }
    final stat = await file.stat();
    final cached = _openBoard;
    final cachedPath = _openHtmlPath;
    if (cached != null &&
        cachedPath != null &&
        _openSourcePath == sourcePath &&
        _openLength == length &&
        _openModified == stat.modified) {
      await _adopt(cached, cachedPath);
      await _remember(cached, cachedPath);
      return;
    }

    final WeldBoard parsed;
    try {
      // 只在解析这一小段作用域里持有字节；解析完就被回收
      final bytes = await file.readAsBytes();
      parsed = parseWeldHtmlBytes(
        bytes,
        sourceName: sourceName ?? p.basename(sourcePath),
      );
    } on WeldParseException {
      rethrow;
    } on FileSystemException catch (problem) {
      throw WeldStageError(
        '打开',
        '读不了这份文件（${problem.osError?.message ?? problem.message}）',
      );
    }

    final dir = await _dir();
    final target = File(p.join(dir.path, '${parsed.key}.html'));
    try {
      await dir.create(recursive: true);
      final same = p.equals(target.path, file.path);
      if (!same &&
          (!await target.exists() || await target.length() != length)) {
        await file.copy(target.path);
      }
    } on FileSystemException catch (problem) {
      throw WeldStageError(
        '保存',
        '复制到应用目录失败（${problem.osError?.message ?? problem.message}），'
            '可能是手机存储空间不够',
      );
    }

    _openSourcePath = sourcePath;
    _openLength = length;
    _openModified = stat.modified;
    _openBoard = parsed;
    _openHtmlPath = target.path;
    await _adopt(parsed, target.path);
    await _remember(parsed, target.path);
  }

  // 上次解析过的板子：同一文件（路径 + 大小 + mtime 都没变）再打开时
  // 直接复用，不再读 19MB、不再解析（这是「第二次打开慢」的大头）。
  String? _openSourcePath;
  int _openLength = -1;
  DateTime? _openModified;
  WeldBoard? _openBoard;
  String? _openHtmlPath;

  /// 打开最近记录里的板子（文件还在才能打开）。
  Future<bool> openRecent(WeldRecentBoard item) async {
    if (!await File(item.path).exists()) {
      error = '这份 HTML 已经不在了：${item.path}';
      notifyListeners();
      return false;
    }
    return openHtml(item.path);
  }

  Future<void> _adopt(WeldBoard parsed, String path) async {
    board = parsed;
    htmlPath = path;
    _manual.clear();
    _picked.clear();
    _welded.clear();
    _weldedAt.clear();
    _skipped.clear();
    rows = const [];
    _inventory = await inventorySlots();
    final record = await _readRecord(parsed.key);
    final skipped = record == null ? 0 : _restore(record);
    _rematch();
    _syncWelded();
    final parts = <String>[];
    if (_picked.isNotEmpty) {
      parts.add('已恢复 ${_picked.length} 项库位勾选（库存没有再扣）');
    }
    if (_welded.isNotEmpty) parts.add('已恢复 ${_welded.length} 项「已焊接」');
    if (skipped > 0) parts.add('$skipped 项记录与当前库存对不上，已跳过');
    loadNote = parts.isEmpty ? null : parts.join('；');
  }

  /// 重新读本地库存并重算匹配（同步完成后、下拉刷新时调）。
  Future<void> reloadInventory() async {
    if (board == null) return;
    _inventory = await inventorySlots();
    _rematch();
    await _adoptSyncedProgress();
    notifyListeners();
  }

  /// 电脑/另一台手机焊了一半的板子：本机这块板**还没勾选**时把进度接过来。
  ///
  /// 保守的理由同电脑端：正在焊的进度不能被后台同步换掉；扣减记录要满足
  /// 「当前数量 == 扣前值 − 已扣量」才认（`_restore` 同一条校验），对不上就跳过，
  /// 绝不再扣一次库存。
  Future<void> _adoptSyncedProgress() async {
    final current = board;
    if (current == null) return;
    if (_picked.isNotEmpty || _welded.isNotEmpty) return;
    final WeldBoardRecord? record;
    try {
      final raw = await db.weldRecord(current.key);
      record = raw == null
          ? null
          : WeldBoardRecord.fromJson(raw, fallbackKey: current.key);
    } catch (_) {
      return;
    }
    if (record == null) return;
    final skipped = _restore(record);
    if (_picked.isEmpty && _welded.isEmpty) return;
    loadNote = '已接上同步过来的焊接进度'
        '${_picked.isNotEmpty ? '（${_picked.length} 项库位）' : ''}'
        '${skipped > 0 ? '，$skipped 项与当前库存对不上已跳过' : ''}';
  }

  void _rematch() {
    final current = board;
    if (current == null) return;
    final index = WeldInventoryIndex(_inventory);
    final next = <WeldRowMatch>[];
    for (final row in current.rows) {
      final token = row.token;
      final manual = _manual[token];
      if (manual != null && _alive(manual)) {
        next.add(
          WeldRowMatch(
            row: row,
            slots: [manual],
            note: '手动确认的库位',
            manual: true,
          ),
        );
        continue;
      }
      if (manual != null) _manual.remove(token);
      final result = index.match(row);
      if (result.slots.isNotEmpty) {
        next.add(
          WeldRowMatch(row: row, slots: result.slots, note: result.note),
        );
        continue;
      }
      final suggestions = index.suggest(row);
      next.add(
        WeldRowMatch(
          row: row,
          note: suggestions.isEmpty
              ? result.note
              : '候选 ${suggestions.length} 个（仅供参考，点一下确认）',
          suggestions: suggestions,
        ),
      );
    }
    rows = next;
  }

  bool _alive(WeldSlot slot) => _inventory.any((item) => item.samePlace(slot));

  // ---------------- 勾选 / 扣库存 ----------------

  /// 勾选或取消「已焊接」。
  ///
  /// [slot] 为空 = 没匹配上的行：只记标记，不扣库存。
  Future<String> toggle(
    WeldRowMatch item, {
    WeldSlot? slot,
    required bool checked,
  }) async {
    final token = item.row.token;
    final target = slot ?? (item.slots.isNotEmpty ? item.slots.first : null);
    if (checked) _skipped.remove(token);
    if (target == null) {
      if (checked) {
        _welded.add(token);
        _weldedAt[token] = DateTime.now().toUtc().toIso8601String();
      } else {
        _welded.remove(token);
        _weldedAt.remove(token);
      }
      await _save();
      notifyListeners();
      return '';
    }

    if (checked) {
      final existing = _picked[token];
      if (existing != null &&
          existing.boxUid == target.boxUid &&
          existing.row == target.row &&
          existing.col == target.col) {
        return '这一行已经从这个库位扣过库存了';
      }
      final need = item.row.need;
      if (need <= 0) return '这一行没有用量，未扣库存';
      if (!await slotExists(target)) {
        return '这个库位已经不在库存里了，未扣库存';
      }
      // 同一行只认一个库位：先把它之前勾的恢复，再扣这个
      final restored = existing == null ? 0.0 : await _restorePick(existing);
      final before = await _slotQty(target);
      final base = before ?? 0.0;
      await _writeQty(
        target,
        base - need,
        action: '焊接扣减（${item.row.refs.join(',')}）',
      );
      _picked[token] = WeldPicked(
        token: token,
        boxUid: target.boxUid,
        row: target.row,
        col: target.col,
        before: before,
        used: need.toDouble(),
      );
      _syncWelded();
      _weldedAt[token] = DateTime.now().toUtc().toIso8601String();
      await _save();
      notifyListeners();
      onStockChanged?.call();
      return '已从 ${target.locationText} 扣库存 $need'
          '${restored > 0 ? '（并恢复 ${formatQtyNumber(restored)}）' : ''}';
    }

    final saved = _picked.remove(token);
    if (saved == null) {
      _welded.remove(token);
      _weldedAt.remove(token);
      await _save();
      notifyListeners();
      return '';
    }
    final amount = await _restorePick(saved);
    _weldedAt.remove(token);
    _syncWelded();
    await _save();
    notifyListeners();
    onStockChanged?.call();
    return '已恢复 ${target.locationText} 库存 ${formatQtyNumber(amount)}';
  }

  /// 跳过这一颗：不扣库存、不标记已焊，只是不参与推荐（可随时点回来焊）。
  Future<void> skip(WeldRowMatch item) async {
    final token = item.row.token;
    if (_welded.contains(token) || _picked.containsKey(token)) return;
    _skipped.add(token);
    await _save();
    notifyListeners();
  }

  /// 取消跳过（点「完成」时也会走到）。
  Future<void> unskip(WeldRowMatch item) async {
    if (!_skipped.remove(item.row.token)) return;
    await _save();
    notifyListeners();
  }

  /// 候选库位：只改这一行去哪拿料，不动库存。
  ///
  /// 只是换「活动库位」，候选列表原样留着（推荐卡要把所有库位都列出来）。
  Future<void> chooseSlot(WeldRowMatch item, WeldSlot slot) async {
    _manual[item.row.token] = slot;
    rows = [
      for (final current in rows)
        if (current.row.token == item.row.token)
          current.copyWith(manual: true)
        else
          current,
    ];
    notifyListeners();
  }

  Future<double> _restorePick(WeldPicked saved) async {
    final slot = await slotAt(saved.boxUid, saved.row, saved.col);
    final current = slot?.qty;
    final double? target;
    if (saved.before != null) {
      target = (current ?? 0) + saved.used;
    } else if (current == null || current == -saved.used) {
      // 扣之前数量未知：恢复成未知，而不是编一个 0 出来
      target = null;
    } else {
      // 扣完以后别人又改过：别拿旧记录把别人的数覆盖掉
      target = current;
    }
    if (slot != null) {
      await _writeQty(slot, target, action: '焊接恢复');
    }
    return saved.used;
  }

  /// 开始下一块板：清空本板勾选，库存保持已扣（同电脑端）。
  Future<double> startNextBoard() async {
    final used = _picked.values.fold<double>(0, (sum, item) => sum + item.used);
    final key = board?.key;
    _picked.clear();
    _welded.clear();
    _weldedAt.clear();
    _skipped.clear();
    if (key != null) {
      await db.saveWeldRecord(key, null);
      await db.db.delete('meta', where: 'k = ?', whereArgs: [metaKey(key)]);
    }
    loadNote = null;
    notifyListeners();
    return used;
  }

  // ---------------- 持久化 ----------------

  Future<void> _save() async {
    final current = board;
    if (current == null) return;
    if (_picked.isEmpty && _welded.isEmpty && _skipped.isEmpty) {
      // 清空：同步时发 del，另一台设备也跟着清掉这块板的进度
      await db.saveWeldRecord(current.key, null);
      return;
    }
    final record = WeldBoardRecord(
      key: current.key,
      title: current.title,
      htmlPath: htmlPath ?? '',
      picked: Map.of(_picked),
      welded: Set.of(_welded),
      weldedAt: Map.of(_weldedAt),
      skipped: Set.of(_skipped),
      savedAt: DateTime.now().toUtc().toIso8601String(),
    );
    // 进本地库 weld_marks（dirty=1）：先本地生效，下次坚果云同步转成 op 发出去，
    // 电脑上打开同一块板也能接着焊。旧的 meta 键只当老版本迁移来源。
    await db.saveWeldRecord(current.key, record.toJson());
    await db.db.delete('meta', where: 'k = ?', whereArgs: [metaKey(current.key)]);
  }

  Future<WeldBoardRecord?> _readRecord(String key) async {
    Map<String, dynamic>? raw = await db.weldRecord(key);
    if (raw == null) {
      // 老版本把记录放在 meta 里：读出来并顺手迁进 weld_marks
      final text = await db.metaValue(metaKey(key));
      if (text == null || text.isEmpty) return null;
      try {
        final decoded = jsonDecode(text);
        if (decoded is Map) {
          raw = Map<String, dynamic>.from(decoded);
          await db.saveWeldRecord(key, raw);
          await db.db.delete('meta', where: 'k = ?', whereArgs: [metaKey(key)]);
        }
      } catch (_) {
        return null;
      }
    }
    if (raw == null) return null;
    return WeldBoardRecord.fromJson(raw, fallbackKey: key);
  }

  /// 把记录装回内存；数量对不上的跳过，绝不因为恢复再写库存。
  int _restore(WeldBoardRecord record) {
    final byToken = {
      for (final item in board?.rows ?? const <WeldBomRow>[]) item.token: item,
    };
    var skipped = 0;
    for (final entry in record.picked.values) {
      if (!byToken.containsKey(entry.token)) {
        skipped++;
        continue;
      }
      final slot = _inventory
          .where(
            (item) =>
                item.boxUid == entry.boxUid &&
                item.row == entry.row &&
                item.col == entry.col,
          )
          .firstOrNull;
      if (slot == null) {
        skipped++;
        continue;
      }
      final expect = (entry.before ?? 0) - entry.used;
      final qty = slot.qty;
      if (qty == null || (qty - expect).abs() > 1e-6) {
        skipped++;
        continue;
      }
      _picked[entry.token] = entry;
      _manual[entry.token] = slot;
    }
    for (final token in record.welded) {
      if (!byToken.containsKey(token)) continue;
      _welded.add(token);
      final at = record.weldedAt[token];
      if (at != null && at.isNotEmpty) _weldedAt[token] = at;
    }
    for (final token in record.skipped) {
      if (byToken.containsKey(token) && !_welded.contains(token)) {
        _skipped.add(token);
      }
    }
    return skipped;
  }

  void _syncWelded() {
    // 匹配行的「已焊接」跟着库位勾选走：有勾选就算焊了，最后一个取消就不算。
    final matched = {
      for (final item in rows)
        if (item.matched) item.row.token,
    };
    _welded.removeAll(matched);
    _welded.addAll(_picked.keys);
    _weldedAt.removeWhere((token, _) => !_welded.contains(token));
  }

  // ---------------- 最近打开的板子 ----------------

  Future<void> loadRecent() async {
    final text = await db.metaValue(_recentKey);
    if (text == null || text.isEmpty) {
      recent = const [];
      notifyListeners();
      return;
    }
    try {
      final decoded = jsonDecode(text);
      if (decoded is List) {
        recent = [
          for (final item in decoded)
            if (WeldRecentBoard.fromJson(item) != null)
              WeldRecentBoard.fromJson(item)!,
        ];
      }
    } catch (_) {
      recent = const [];
    }
    notifyListeners();
  }

  Future<void> _remember(WeldBoard parsed, String path) async {
    final entry = WeldRecentBoard(
      key: parsed.key,
      title: parsed.title,
      path: path,
      rows: parsed.total,
      savedAt: DateTime.now().toUtc().toIso8601String(),
    );
    final next = [
      entry,
      ...recent.where((item) => item.key != parsed.key),
    ].take(8).toList();
    recent = next;
    await db.setMetaValue(
      _recentKey,
      jsonEncode([for (final item in next) item.toJson()]),
    );
  }

  // ---------------- 本地库 ----------------

  /// 本地库里所有有料的格位（匹配索引的输入）。
  Future<List<WeldSlot>> inventorySlots() async {
    final rows = await db.db.rawQuery('''
      SELECT s.box_uid, b.name AS box_name, s.row, s.col, s.label, s.pn, s.qty,
             s.spec, s.note, s.voltage,
             COALESCE(p.name, '') AS part_name, COALESCE(p.unit, '') AS unit
      FROM slots s
      JOIN boxes b ON b.uid = s.box_uid
      LEFT JOIN parts p ON p.pn = s.pn
      WHERE s.pn IS NOT NULL AND s.pn <> '' AND b.deleted = 0
      ORDER BY b.name COLLATE NOCASE, s.row, s.col
    ''');
    return [
      for (final row in rows)
        WeldSlot(
          boxUid: cleanText(row['box_uid']),
          boxName: cleanText(row['box_name']),
          row: row['row'] is int ? row['row'] as int : 0,
          col: row['col'] is int ? row['col'] as int : 0,
          label: cleanText(row['label']),
          pn: cleanText(row['pn']),
          qty: row['qty'] is num ? (row['qty'] as num).toDouble() : null,
          spec: cleanText(row['spec']),
          name: cleanText(row['part_name']),
          unit: cleanText(row['unit']),
          note: cleanText(row['note']),
          voltage: cleanText(row['voltage']),
        ),
    ];
  }

  Future<WeldSlot?> slotAt(String boxUid, int row, int col) async {
    final hit = await db.db.query(
      'slots',
      where: 'box_uid = ? AND row = ? AND col = ?',
      whereArgs: [boxUid, row, col],
      limit: 1,
    );
    if (hit.isEmpty) return null;
    final name = await db.db.query(
      'parts',
      columns: ['name', 'unit'],
      where: 'pn = ?',
      whereArgs: [cleanText(hit.first['pn'])],
      limit: 1,
    );
    return WeldSlot(
      boxUid: boxUid,
      boxName: '',
      row: row,
      col: col,
      label: cleanText(hit.first['label']),
      pn: cleanText(hit.first['pn']),
      qty: hit.first['qty'] is num
          ? (hit.first['qty'] as num).toDouble()
          : null,
      spec: cleanText(hit.first['spec']),
      name: name.isEmpty ? '' : cleanText(name.first['name']),
      unit: name.isEmpty ? '' : cleanText(name.first['unit']),
    );
  }

  Future<bool> slotExists(WeldSlot slot) async =>
      await slotAt(slot.boxUid, slot.row, slot.col) != null;

  Future<double?> _slotQty(WeldSlot slot) async =>
      (await slotAt(slot.boxUid, slot.row, slot.col))?.qty;

  /// 写库位数量：走 `saveSlot`（本地立刻生效 + 发件箱，允许负库存）。
  Future<void> _writeQty(
    WeldSlot slot,
    double? qty, {
    required String action,
  }) async {
    await db.saveSlot(
      boxUid: slot.boxUid,
      row: slot.row,
      col: slot.col,
      set: {'qty': qty},
      action: action,
    );
  }
}

extension _FirstOrNull<T> on Iterable<T> {
  T? get firstOrNull => isEmpty ? null : first;
}

/// 打开失败的文案：带阶段名，别把所有情况都说成「打不开这份 HTML」。
///
/// 用户截图时能直接看出是解析、复制保存还是读文件这一步。
String describeWeldOpenError(Object problem) {
  if (problem is WeldStageError) return problem.userMessage;
  if (problem is WeldParseException) return '解析失败：${problem.message}';
  if (problem is FileSystemException) {
    final path = problem.path ?? '';
    final why = problem.osError?.message ?? problem.message;
    return '打开失败：读写不了${path.isEmpty ? '' : ' $path'}（$why）';
  }
  return '打开失败：$problem';
}

String formatQtyNumber(double value) {
  if (value == value.roundToDouble()) return value.toStringAsFixed(0);
  var text = value.toStringAsFixed(3);
  while (text.endsWith('0')) {
    text = text.substring(0, text.length - 1);
  }
  if (text.endsWith('.')) text = text.substring(0, text.length - 1);
  return text;
}
