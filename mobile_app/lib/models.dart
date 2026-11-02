/// 与 `docs/手机API契约.md` 对齐的数据模型与显示格式化。
///
/// 这个文件不依赖 Flutter，方便单测直接把服务端真实返回的 JSON 喂进来。
library;

Map<String, dynamic> _map(Object? v) =>
    v is Map ? Map<String, dynamic>.from(v) : <String, dynamic>{};

List<Map<String, dynamic>> _maps(Object? v) => v is List
    ? v.whereType<Map>().map((e) => Map<String, dynamic>.from(e)).toList()
    : const [];

String _s(Object? v) => v == null ? '' : v.toString();

int _i(Object? v) => v is num ? v.toInt() : int.tryParse(_s(v)) ?? 0;

double? _d(Object? v) => v is num ? v.toDouble() : double.tryParse(_s(v));

bool _b(Object? v) => v == true;

/// 格位编号：与服务端 `store.cell_label` 同一套规则。
///
/// 契约 §7.7 要求「永远用服务端给的 label」。本地库在离线时必须能给空格位
/// 显示编号（快照只下发有料的格位），所以这里复刻一份；这份实现只用于
/// **本地补空格位**，有料格位的 label 仍然来自服务端并原样存库。
String cellLabel(int row, int col, int cols, int blocks) {
  if (blocks > 1 && cols % blocks == 0) {
    final width = cols ~/ blocks;
    final block = col ~/ width;
    final offset = col % width;
    return '${block + 1}-${row * width + offset + 1}';
  }
  return '${row * cols + col + 1}';
}

/// 数量的显示规则（契约 §7.7）：`null` → `—`；整数去掉 `.0`；小数最多 3 位。
/// **未知数量绝不显示 0。**
String formatQty(double? qty) {
  if (qty == null) return '—';
  if (qty == qty.roundToDouble()) return qty.toStringAsFixed(0);
  var text = qty.toStringAsFixed(3);
  while (text.endsWith('0')) {
    text = text.substring(0, text.length - 1);
  }
  if (text.endsWith('.')) text = text.substring(0, text.length - 1);
  return text;
}

/// `/api/health`（公开）
class HealthInfo {
  HealthInfo({
    required this.ok,
    required this.app,
    required this.appVersion,
    required this.api,
    required this.schema,
    required this.tls,
    required this.needsPair,
    required this.paired,
    required this.serverTime,
    required this.serverId,
    required this.serverName,
    required this.port,
    required this.scheme,
  });

  final bool ok;
  final String app;
  final String appVersion;
  final int api;
  final int schema;
  final bool tls;
  final bool needsPair;
  final int paired;
  final String serverTime;

  /// 这台电脑的固定 id（16 位 hex）。手机靠它认「上次配对的是哪台」，
  /// 换了 IP / 端口也认得出。老版本服务端没有这个字段 → 空串。
  final String serverId;

  /// 电脑显示名（可能为空）。
  final String serverName;

  /// 电脑自报的监听端口与 scheme；0 / 空串 = 服务端没给。
  final int port;
  final String scheme;

  factory HealthInfo.fromJson(Map<String, dynamic> json) => HealthInfo(
        ok: _b(json['ok']),
        app: _s(json['app']),
        appVersion: _s(json['app_version']),
        api: _i(json['api']),
        schema: _i(json['schema']),
        tls: _b(json['tls']),
        needsPair: _b(json['needs_pair']),
        paired: _i(json['paired']),
        serverTime: _s(json['server_time']),
        serverId: _s(json['server_id']).trim(),
        serverName: _s(json['server_name']).trim(),
        port: _i(json['port']),
        scheme: _s(json['scheme']).trim(),
      );
}

/// `POST /api/pair` → 200
class PairResult {
  PairResult({
    required this.token,
    required this.tokenId,
    required this.serverName,
    required this.api,
    required this.appVersion,
    required this.deviceName,
  });

  final String token;
  final String tokenId;
  final String serverName;
  final int api;
  final String appVersion;
  final String deviceName;

  factory PairResult.fromJson(Map<String, dynamic> json) {
    final server = _map(json['server']);
    return PairResult(
      token: _s(json['token']),
      tokenId: _s(json['token_id']),
      serverName: _s(server['name']),
      api: _i(server['api']),
      appVersion: _s(server['app_version']),
      deviceName: _s(_map(json['device'])['name']),
    );
  }
}

/// `/api/inventory/search` 的一条
class SearchItem {
  SearchItem({
    required this.pn,
    required this.name,
    required this.nameText,
    required this.qty,
    required this.unit,
    required this.spec,
    required this.voltage,
    required this.lcsc,
    required this.note,
    required this.boxUid,
    required this.boxName,
    required this.row,
    required this.col,
    required this.label,
    required this.cellNumber,
    this.conflict = false,
  });

  final String pn;
  final String name;
  final String nameText;
  final double? qty;
  final String unit;
  final String spec;
  final String voltage;
  final String lcsc;
  final String note;
  final String boxUid;
  final String boxName;
  final int row;
  final int col;
  final String label;
  final int cellNumber;

  /// 本地库里的这一行有「同步冲突」（服务端拒绝覆盖），列表/库位图上要标出来。
  final bool conflict;

  factory SearchItem.fromJson(Map<String, dynamic> json) => SearchItem(
        pn: _s(json['pn']),
        name: _s(json['name']),
        nameText: _s(json['name_text']),
        qty: _d(json['qty']),
        unit: _s(json['unit']),
        spec: _s(json['spec']),
        voltage: _s(json['voltage']),
        lcsc: _s(json['lcsc']),
        note: _s(json['note']),
        boxUid: _s(json['box_uid']),
        boxName: _s(json['box_name']),
        row: _i(json['row']),
        col: _i(json['col']),
        label: _s(json['label']),
        cellNumber: _i(json['cell_number']),
        conflict: _b(json['conflict']),
      );
}

class SearchResult {
  SearchResult({
    required this.items,
    required this.cursor,
    required this.hasMore,
    required this.totalEstimate,
  });

  final List<SearchItem> items;
  final String cursor;
  final bool hasMore;
  final int totalEstimate;

  factory SearchResult.fromJson(Map<String, dynamic> json) => SearchResult(
        items: _maps(json['items']).map(SearchItem.fromJson).toList(),
        cursor: _s(json['cursor']),
        hasMore: _b(json['has_more']),
        totalEstimate: _i(json['total_estimate']),
      );
}

/// `/api/boxes` 的一项
class BoxSummary {
  BoxSummary({
    required this.uid,
    required this.name,
    required this.rows,
    required this.cols,
    required this.blocks,
    required this.blockWidth,
    required this.cellW,
    required this.cellH,
    required this.note,
    required this.filled,
    required this.empty,
    required this.cells,
    required this.hasPhoto,
    required this.thumbUrl,
    required this.photoUrl,
    required this.boxRev,
  });

  final String uid;
  final String name;
  final int rows;
  final int cols;
  final int blocks;
  final int blockWidth;
  final double cellW;
  final double cellH;
  final String note;
  final int filled;
  final int empty;
  final int cells;
  final bool hasPhoto;

  /// 服务端给的相对路径（可能自带查询串）。**拼 URL 时不要丢查询串**。
  final String thumbUrl;
  final String photoUrl;
  final String boxRev;

  factory BoxSummary.fromJson(Map<String, dynamic> json) => BoxSummary(
        uid: _s(json['uid']),
        name: _s(json['name']),
        rows: _i(json['rows']),
        cols: _i(json['cols']),
        blocks: _i(json['blocks']),
        blockWidth: _i(json['block_width']),
        cellW: _d(json['cell_w']) ?? 25,
        cellH: _d(json['cell_h']) ?? 22,
        note: _s(json['note']),
        filled: _i(json['filled']),
        empty: _i(json['empty']),
        cells: _i(json['cells']),
        hasPhoto: _b(json['has_photo']),
        thumbUrl: _s(json['thumb_url']),
        photoUrl: _s(json['photo_url']),
        boxRev: _s(json['box_rev']),
      );
}

class BoxList {
  BoxList({required this.boxes});

  final List<BoxSummary> boxes;

  factory BoxList.fromJson(Map<String, dynamic> json) =>
      BoxList(boxes: _maps(json['boxes']).map(BoxSummary.fromJson).toList());
}

/// `/api/boxes/{uid}/grid` 的一格
class GridCell {
  GridCell({
    required this.row,
    required this.col,
    required this.label,
    required this.cellNumber,
    required this.has,
    required this.pn,
    required this.qty,
    required this.unit,
    required this.note,
    this.conflict = false,
  });

  final int row;
  final int col;
  final String label;
  final int cellNumber;
  final bool has;
  final String pn;
  final double? qty;
  final String unit;
  final String note;
  final bool conflict;

  factory GridCell.fromJson(Map<String, dynamic> json) => GridCell(
        row: _i(json['row']),
        col: _i(json['col']),
        label: _s(json['label']),
        cellNumber: _i(json['cell_number']),
        has: _b(json['has']),
        pn: _s(json['pn']),
        qty: _d(json['qty']),
        unit: _s(json['unit']),
        note: _s(json['note']),
        conflict: _b(json['conflict']),
      );
}

class BoxGrid {
  BoxGrid({
    required this.boxUid,
    required this.rows,
    required this.cols,
    required this.blocks,
    required this.boxRev,
    required this.cells,
  });

  final String boxUid;
  final int rows;
  final int cols;
  final int blocks;
  final String boxRev;
  final List<GridCell> cells;

  /// `(row, col) → cell`，绘制时按 `rows*cols` 取。
  Map<int, GridCell> get byIndex =>
      {for (final c in cells) c.row * cols + c.col: c};

  factory BoxGrid.fromJson(Map<String, dynamic> json) => BoxGrid(
        boxUid: _s(json['box_uid']),
        rows: _i(json['rows']),
        cols: _i(json['cols']),
        blocks: _i(json['blocks']),
        boxRev: _s(json['box_rev']),
        cells: _maps(json['cells']).map(GridCell.fromJson).toList(),
      );
}

/// `/api/slots/{box_uid}/{row}/{col}` 的 `cell`
class SlotCell {
  SlotCell({
    required this.pn,
    required this.qty,
    required this.note,
    required this.spec,
    required this.voltage,
  });

  final String pn;
  final double? qty;
  final String note;
  final String spec;
  final String voltage;

  factory SlotCell.fromJson(Map<String, dynamic> json) => SlotCell(
        pn: _s(json['pn']),
        qty: _d(json['qty']),
        note: _s(json['note']),
        spec: _s(json['spec']),
        voltage: _s(json['voltage']),
      );
}

/// `/api/slots/...` 的 `part`（料号档案）
class PartInfo {
  PartInfo({
    required this.pn,
    required this.name,
    required this.nameText,
    required this.unit,
    required this.spec,
    required this.voltage,
    required this.note,
    required this.lcsc,
    required this.dielectric,
    required this.tolerance,
    required this.link,
  });

  final String pn;
  final String name;
  final String nameText;
  final String unit;
  final String spec;
  final String voltage;
  final String note;
  final String lcsc;
  final String dielectric;
  final String tolerance;
  final String link;

  factory PartInfo.fromJson(Map<String, dynamic> json) => PartInfo(
        pn: _s(json['pn']),
        name: _s(json['name']),
        nameText: _s(json['name_text']),
        unit: _s(json['unit']),
        spec: _s(json['spec']),
        voltage: _s(json['voltage']),
        note: _s(json['note']),
        lcsc: _s(json['lcsc']),
        dielectric: _s(json['dielectric']),
        tolerance: _s(json['tolerance']),
        link: _s(json['link']),
      );
}

class SameLocation {
  SameLocation({
    required this.boxUid,
    required this.boxName,
    required this.row,
    required this.col,
    required this.label,
    required this.qty,
  });

  final String boxUid;
  final String boxName;
  final int row;
  final int col;
  final String label;
  final double? qty;

  factory SameLocation.fromJson(Map<String, dynamic> json) => SameLocation(
        boxUid: _s(json['box_uid']),
        boxName: _s(json['box_name']),
        row: _i(json['row']),
        col: _i(json['col']),
        label: _s(json['label']),
        qty: _d(json['qty']),
      );
}

class PendingItem {
  PendingItem({
    required this.pn,
    required this.basePn,
    required this.spec,
    required this.name,
    required this.qty,
    required this.voltage,
    required this.lcsc,
    this.conflict = false,
  });

  final String pn;
  final String basePn;
  final String spec;
  final String name;
  final double? qty;
  final String voltage;
  final String lcsc;
  final bool conflict;

  factory PendingItem.fromJson(Map<String, dynamic> json) => PendingItem(
        pn: _s(json['pn']),
        basePn: _s(json['base_pn']),
        spec: _s(json['spec']),
        name: _s(json['name']),
        qty: _d(json['qty']),
        voltage: _s(json['voltage']),
        lcsc: _s(json['lcsc']),
        conflict: _b(json['conflict']),
      );
}

class SlotDetail {
  SlotDetail({
    required this.boxUid,
    required this.row,
    required this.col,
    required this.label,
    required this.cellNumber,
    required this.boxRev,
    required this.writable,
    required this.cell,
    required this.part,
    required this.samePn,
    required this.samePnTruncated,
    required this.pending,
    this.conflict = false,
    this.baseHlc = const {},
  });

  final String boxUid;
  final int row;
  final int col;
  final String label;
  final int cellNumber;
  final String boxRev;
  final bool writable;

  /// `null` = 空格位
  final SlotCell? cell;

  /// `null` = 这个料号还没建档
  final PartInfo? part;
  final List<SameLocation> samePn;
  final bool samePnTruncated;
  final List<PendingItem> pending;

  /// 本地这一行被服务端 409 拒绝过（还没选「用我的 / 用对方的」）。
  final bool conflict;

  /// 逐字段的写入前置 HLC（契约 §3.9 的 `base.hlc`）。
  /// 离线编辑时原样带回；没有缓存过就是空 map（服务端会按 412/409 处理）。
  final Map<String, String?> baseHlc;

  bool get isEmpty => cell == null || cell!.pn.isEmpty;

  /// 与本格料号相关的待入库项（同料号、或其 `base_pn` 相同）。
  List<PendingItem> get matchingPending {
    final pn = cell?.pn ?? '';
    if (pn.isEmpty) return const [];
    return pending
        .where((p) =>
            p.pn == pn ||
            p.basePn == pn ||
            p.pn.startsWith('$pn ') ||
            (p.basePn.isNotEmpty && pn.startsWith('${p.basePn} ')))
        .toList();
  }

  factory SlotDetail.fromJson(Map<String, dynamic> json) {
    final cell = json['cell'];
    final part = json['part'];
    final base = json['base'];
    final hlc = base is Map ? base['hlc'] : null;
    return SlotDetail(
      boxUid: _s(json['box_uid']),
      row: _i(json['row']),
      col: _i(json['col']),
      label: _s(json['label']),
      cellNumber: _i(json['cell_number']),
      boxRev: _s(json['box_rev']),
      writable: _b(json['writable']),
      cell: cell is Map ? SlotCell.fromJson(_map(cell)) : null,
      part: part is Map ? PartInfo.fromJson(_map(part)) : null,
      samePn: _maps(json['same_pn']).map(SameLocation.fromJson).toList(),
      samePnTruncated: _b(json['same_pn_truncated']),
      pending: _maps(json['pending']).map(PendingItem.fromJson).toList(),
      conflict: _b(json['conflict']),
      baseHlc: hlc is Map
          ? hlc.map((key, value) =>
              MapEntry(key.toString(), value?.toString()))
          : const {},
    );
  }
}

/// 字节数给人看：APK 动辄几十 MB，统一按 MB 显示（1 位小数）。
String formatBytes(int bytes) {
  if (bytes <= 0) return '—';
  const kb = 1024;
  const mb = kb * 1024;
  const gb = mb * 1024;
  if (bytes >= gb) return '${(bytes / gb).toStringAsFixed(2)} GB';
  if (bytes >= mb) return '${(bytes / mb).toStringAsFixed(1)} MB';
  if (bytes >= kb) return '${(bytes / kb).toStringAsFixed(0)} KB';
  return '$bytes B';
}

/// `GET /api/bom/rows` 的一行（BOM 原始行）。
class BomRow {
  BomRow({required this.parent, required this.child, required this.qty});

  final String parent;
  final String child;
  final double qty;

  factory BomRow.fromJson(Map<String, dynamic> json) => BomRow(
        parent: _s(json['parent']),
        child: _s(json['child']),
        qty: _d(json['qty']) ?? 0,
      );
}

/// `GET /api/app/latest`（带 token）：电脑上发布的最新 Android 包。
///
/// 没有发布包时只有 `has_update_meta = false`，其余字段可能是空的。
class AppRelease {
  AppRelease({
    required this.hasUpdateMeta,
    required this.versionName,
    required this.versionCode,
    required this.size,
    required this.sha256,
    required this.notes,
    required this.publishedAt,
    required this.downloadUrl,
  });

  final bool hasUpdateMeta;
  final String versionName;
  final int versionCode;
  final int size;
  final String sha256;
  final String notes;
  final String publishedAt;

  /// 相对路径（`/api/app/download/2`），下载前用 `ApiClient.downloadUrl` 拼成绝对地址。
  final String downloadUrl;

  /// 只有 `version_code` 变大才算更新；同 code 不同 name 视为同一版。
  bool isNewerThan(int currentVersionCode) => versionCode > currentVersionCode;

  String get sizeText => formatBytes(size);

  factory AppRelease.fromJson(Map<String, dynamic> json) => AppRelease(
        hasUpdateMeta: _b(json['has_update_meta']),
        versionName: _s(json['version_name']),
        versionCode: _i(json['version_code']),
        size: _i(json['size']),
        sha256: _s(json['sha256']),
        notes: _s(json['notes']),
        publishedAt: _s(json['published_at']),
        downloadUrl: _s(json['download_url']),
      );
}
