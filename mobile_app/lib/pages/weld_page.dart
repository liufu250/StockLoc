import 'dart:async';
import 'dart:io';

import 'package:flutter/cupertino.dart';
import 'package:flutter/material.dart';
import 'package:flutter/services.dart';
import 'package:path/path.dart' as p;
import 'package:path_provider/path_provider.dart';

import '../haptics.dart';
import '../models.dart';
import '../session.dart';
import '../theme.dart';
import '../weld/weld_bom.dart';
import '../weld/weld_match.dart';
import '../weld/weld_search.dart';
import '../weld/weld_source.dart';
import '../weld/weld_store.dart';
import '../weld/weld_web.dart';
import '../widgets.dart';
import 'search_page.dart';

/// 测试用：页面发起「3D 聚焦」的次数和最近一次的位号。
@visibleForTesting
int weldFocusCount = 0;
@visibleForTesting
List<String> weldFocusRefs = const [];

/// 测试用：页面发起「清除 3D 高亮」的次数。
///
/// 真机上这一步是 `WeldBoardView.clearFocus()` → 页面 JS，测试里板图是假 widget，
/// 观察不到副作用，所以在这里记账。推荐模式下点空白应该一次都不加。
@visibleForTesting
int weldClearFocusCount = 0;

/// 测试用：假板图的「已就绪」标记（真机由 `onReady` 置位）。
@visibleForTesting
bool weldTestBoardReady = false;

/// 测试用：假板图的高亮计数 / 置亮 / 清空。真机走 `WeldBoardView`。
@visibleForTesting
Future<int> Function(List<String> refs)? weldTestHighlightCount;
@visibleForTesting
Future<void> Function(List<String> refs)? weldTestFocusRefs;
@visibleForTesting
Future<void> Function()? weldTestClearHighlight;

/// 测试里替换板图（WebView 在 `flutter test` 里跑不起来）。
typedef WeldBoardBuilder = Widget Function(
  BuildContext context,
  String htmlPath,
  void Function(List<String> refs) onRowTapped,
);

/// 焊接辅助（手机布局）：**3D 在上、分段控件 + 内容区在下**。
///
/// 3D 只负责显示与互相选中：立创自己的界面全部藏掉，只留画布；清单是自己的，
/// 库位匹配和扣库存都在手机本地完成（和电脑端相反，电脑端是左列表右板图）。
class WeldPage extends StatefulWidget {
  const WeldPage({super.key, this.boardBuilder, this.initialBoardPath});

  final WeldBoardBuilder? boardBuilder;

  /// 启动时直接打开这份 HTML（测试、以及将来从最近记录/深链进来时用）。
  final String? initialBoardPath;

  @override
  State<WeldPage> createState() => _WeldPageState();
}

/// 内容区的两种模式：推荐 / 搜索。分段控件常驻，不参与页面切换。
enum WeldMode { recommend, search }

class _WeldPageState extends State<WeldPage> with WidgetsBindingObserver {
  /// 「已焊接」分组展开状态（默认折叠，记在 meta 里）。
  static const String _weldedOpenKey = 'weld.welded.open';

  /// 手机布局：3D 在上，竖屏固定占可用高度的 45%。
  static const double _boardFraction = 0.45;

  /// 横屏信息区最小宽度（dp）。
  static const double _minInfoWidth = 360;

  /// 横屏信息区外/内的统一横向留白（竖屏仍用 16）。
  double get _pad => _side ? 8 : 16;

  /// 当前是横屏侧栏布局（3D 左、信息区右）。
  bool get _side {
    final size = MediaQuery.sizeOf(context);
    return size.width > size.height;
  }

  /// 搜索防抖（输入停下来再过滤）。
  static const Duration _debounceDelay = Duration(milliseconds: 150);

  final _search = TextEditingController();
  final _scroll = ScrollController();
  final _boardKey = GlobalKey<WeldBoardViewState>();

  AppState? _app;
  WeldDesk? _desk;
  bool _started = false;
  int _seenVersion = -1;

  WeldMode _mode = WeldMode.recommend;
  String? _selectedToken;

  /// 二级详情：按行 token 记住，数据变了还能取到最新的一份。
  String? _detailToken;

  /// 防抖之后的查询串（列表按它过滤）。
  String _query = '';
  Timer? _debounceTimer;

  /// 输入查询前记下的滚动位置：清空查询后回到这里。
  double _restoreOffset = 0;

  bool _boardFull = false;
  bool _mode3d = false;
  bool _boardReady = false;
  bool _importing = false;

  /// 推荐模式最近一次高亮的组：同一个组不重复下发 focus。
  String? _focusedToken;

  /// 推荐模式「应该亮着」的位号：**唯一真值**。
  ///
  /// 推进、切模式、页面重载都先改这里，再把它推到页面；出问题只看这一份。
  List<String> _recommendRefs = const [];

  /// 断言重试后仍失败：3D 顶部显示「高亮失败，点此重试」。
  bool _highlightFailed = false;

  /// 断言序号：新的一次断言/换组会让旧的 await 结果作废（不许两条链互相覆盖）。
  int _assertSeq = 0;

  /// 屏幕旋转 / WebView 尺寸变化后延迟重断言。
  Timer? _highlightTimer;

  /// 最近一次 3D 区域的尺寸（LayoutBuilder 里比对，变了就重断言）。
  Size? _boardSize;

  /// 列表末尾「已焊接 N 组」是否展开。
  bool _weldedOpen = false;

  /// 是否由页面主动锁了横屏。
  ///
  /// 只跟右上角那个按钮走，**不记忆、进页面不自动转**：进页就转屏会让
  /// 用户按原来的坐标点哪里都没反应（看起来像整个界面点不动）。
  bool _visible = true;

  /// 屏幕方向：自动（跟随系统）/ 锁定横屏 / 锁定竖屏。
  _Orient _orient = _Orient.auto;

  /// 反向联动（3D → 清单）期间为真：只更新清单，不再把选中推回页面。
  /// 不复位就是「所有高亮都失效」，所以只在 finally 里复位。
  bool _syncFromBoard = false;

  /// 点击打点：t0 = 手指抬起进 onTap。
  DateTime? _tapT0;
  DateTime? _focusT2;

  /// 3D 画质 = `devicePixelRatio` 上限，设置页里改（默认流畅 1.5）。
  /// 探针基线包用 0 = 不封顶。
  double _quality = kWeldBaseline ? 0 : 2.0;
  static const String _qualityKey = 'weld.quality';

  // 「从电脑取导出文件」的进度：阶段名 + 已收 / 总字节（见 _fetchBanner）
  String? _fetchStage;
  int _fetchReceived = 0;
  int? _fetchTotal;

  @override
  void initState() {
    super.initState();
    WidgetsBinding.instance.addObserver(this);
  }

  @override
  void didChangeDependencies() {
    super.didChangeDependencies();
    // HomeShell 用 IndexedStack 保活所有页签：切走时不会 dispose，只能靠
    // Visibility.of 知道「这一页被藏起来了」，否则整个 App 会一直卡在横屏。
    final visible = Visibility.of(context);
    if (visible != _visible) {
      _visible = visible;
      if (!visible) {
        _releaseOrient();
      } else {
        // 从别的页签切回来：页面可能在这期间丢了选中，稍后断言一次
        _scheduleHighlightAssert(const Duration(milliseconds: 300));
      }
    }
    if (_started) return;
    _started = true;
    _app = AppScope.read(context);
    _app!.addListener(_onAppChanged);
    _boot();
  }

  /// 屏幕旋转 / 窗口尺寸变化：WebView 会重新布局，选中态可能丢。
  @override
  void didChangeMetrics() {
    _scheduleHighlightAssert(const Duration(milliseconds: 300));
  }

  /// App 从后台回到前台：页面渲染循环可能被系统挂起过。
  @override
  void didChangeAppLifecycleState(AppLifecycleState state) {
    if (state == AppLifecycleState.resumed) {
      _scheduleHighlightAssert(const Duration(milliseconds: 300));
    }
  }


  /// 设置页改了画质：重新读一次，值变了就让板图重建（会重新起本地服务）。
  Future<void> _refreshQuality() async {
    if (kWeldBaseline) return;
    final raw = await _app?.database?.metaValue(_qualityKey);
    final value = double.tryParse((raw ?? '').trim());
    if (value == null || value <= 0 || value == _quality) return;
    if (!mounted) return;
    setState(() => _quality = value);
  }

  Future<void> _boot() async {
    final db = _app?.database;
    if (db == null) return;
    final weldedOpen = (await db.metaValue(_weldedOpenKey) ?? '') == '1';
    final storedQuality = double.tryParse(
      (await db.metaValue(_qualityKey) ?? '').trim(),
    );
    final desk = WeldDesk(
      db: db,
      onStockChanged: () => _app?.notifyLocalChange(),
    );
    desk.addListener(_onDeskChanged);
    await desk.loadRecent();
    if (!mounted) return;
    setState(() {
      _desk = desk;
      _weldedOpen = weldedOpen;
      if (!kWeldBaseline && storedQuality != null && storedQuality > 0) {
        _quality = storedQuality;
      }
    });
    final initial = widget.initialBoardPath;
    if (initial != null) await _open(initial);
  }

  void _onDeskChanged() {
    if (!mounted) return;
    setState(() {});
    _syncRecommendFocus();
  }

  void _onAppChanged() {
    final version = _app?.dataVersion ?? 0;
    if (version == _seenVersion) return;
    _seenVersion = version;
    _desk?.reloadInventory();
    unawaited(_refreshQuality());
  }

  @override
  void dispose() {
    WidgetsBinding.instance.removeObserver(this);
    _highlightTimer?.cancel();
    // 离开焊接页交还方向（系统自动旋转），别把整个 App 卡在某个方向
    if (_orient != _Orient.auto) {
      SystemChrome.setPreferredOrientations(const []);
    }
    _debounceTimer?.cancel();
    _app?.removeListener(_onAppChanged);
    _desk?.removeListener(_onDeskChanged);
    _desk?.dispose();
    _search.dispose();
    _scroll.dispose();
    super.dispose();
  }

  // ---------------- 屏幕方向：自动 / 锁定横屏 / 锁定竖屏 ----------------
  //
  // 默认「自动」= 空数组，交还给系统自动旋转开关；进页面不强制任何方向。
  // 离开页面也回到自动，别的页面一律跟随系统。

  /// 顶面 / 底面：页面自带按钮优先，手机版没有这排按钮时整体翻转（见 `__weldView`）。
  DateTime? _lastViewAt;

  Future<void> _setBoardView(String label) async {
    // 300ms 内的重复点击忽略：连点会把 WebView 翻来翻去，也容易和高亮断言打架
    final now = DateTime.now();
    final last = _lastViewAt;
    if (last != null &&
        now.difference(last) < const Duration(milliseconds: 300)) {
      return;
    }
    _lastViewAt = now;
    final board = _boardKey.currentState;
    if (board == null) {
      _snack('板图还没准备好。');
      return;
    }
    final flipped = await board.setBoardView(label);
    if (!mounted) return;
    if (flipped) {
      _snack('已切到$label（手机版页面没有视角按钮，这里是整体翻转）');
    }
    // 切视角时页面可能重建画布：等它稳定后再把推荐高亮补回来
    _scheduleHighlightAssert(const Duration(milliseconds: 300));
  }


  Future<void> _setOrient(_Orient next) async {
    setState(() => _orient = next);
    switch (next) {
      case _Orient.auto:
        await SystemChrome.setPreferredOrientations(const []);
      case _Orient.landscape:
        // 只给 landscapeLeft：系统方向锁开着时也能强转过去
        await SystemChrome.setPreferredOrientations(const [
          DeviceOrientation.landscapeLeft,
        ]);
      case _Orient.portrait:
        await SystemChrome.setPreferredOrientations(const [
          DeviceOrientation.portraitUp,
        ]);
    }
  }

  /// 按钮循环：自动 → 横屏 → 竖屏 → 自动。
  Future<void> _cycleOrient() async {
    final next = switch (_orient) {
      _Orient.auto => _Orient.landscape,
      _Orient.landscape => _Orient.portrait,
      _Orient.portrait => _Orient.auto,
    };
    await _setOrient(next);
  }

  /// 离开页面：交还系统（不记忆方向）。
  void _releaseOrient() {
    if (_orient == _Orient.auto) return;
    _orient = _Orient.auto;
    SystemChrome.setPreferredOrientations(const []);
  }

  // ---------------- 导入 / 换板 ----------------

  Future<void> _openImportMenu() async {
    final desk = _desk;
    if (desk == null) return;
    await desk.loadRecent();
    if (!mounted) return;
    await showModalBottomSheet<void>(
      context: context,
      showDragHandle: true,
      backgroundColor: ApplePalette.of(context).card,
      builder: (sheet) => SafeArea(
        child: Column(
          mainAxisSize: MainAxisSize.min,
          children: [
            const ListTile(
              dense: true,
              title: Text(
                '导入立创焊接 HTML',
                style: TextStyle(fontSize: 14, fontWeight: FontWeight.w700),
              ),
              subtitle: Text(
                '立创「焊接辅助工具 → 导出 → 离线 Html」导出的文件',
                style: TextStyle(fontSize: 12),
              ),
            ),
            ListTile(
              leading: const Icon(Icons.folder_open_rounded, size: 20),
              title: const Text('从本机文件导入'),
              subtitle: const Text(
                '系统文件选择器；现在唯一能用的路径',
                style: TextStyle(fontSize: 12),
              ),
              onTap: () {
                Navigator.of(sheet).pop();
                _importFromFile();
              },
            ),
            ListTile(
              leading: const Icon(Icons.lan_outlined, size: 20),
              title: const Text('从电脑取导出文件'),
              subtitle: const Text(
                '需要电脑端开放 /api/weld/exports',
                style: TextStyle(fontSize: 12),
              ),
              onTap: () {
                Navigator.of(sheet).pop();
                _importFromPc();
              },
            ),
            if (desk.recent.isNotEmpty) ...[
              const Divider(height: 1),
              const ListTile(
                dense: true,
                title: Text(
                  '最近打开的板子',
                  style: TextStyle(fontSize: 13, fontWeight: FontWeight.w600),
                ),
              ),
              for (final item in desk.recent.take(5))
                ListTile(
                  dense: true,
                  leading: const Icon(Icons.memory_rounded, size: 18),
                  title: Text(item.title.isEmpty ? item.key : item.title),
                  subtitle: Text(
                    '${item.rows} 项 · 已复制到应用内',
                    style: const TextStyle(fontSize: 12),
                  ),
                  onTap: () {
                    Navigator.of(sheet).pop();
                    _openRecent(item);
                  },
                ),
            ],
            const SizedBox(height: 8),
          ],
        ),
      ),
    );
  }

  Future<void> _importFromFile() async {
    if (_importing) return;
    setState(() => _importing = true);
    try {
      final path = await pickWeldHtml();
      if (path == null) return;
      await _open(path);
    } catch (error) {
      _snack('打开文件选择器失败：$error');
    } finally {
      if (mounted) setState(() => _importing = false);
    }
  }

  Future<void> _importFromPc() async {
    final api = _app?.api;
    if (api == null) {
      _snack('还没配对电脑：先在「设置」里配对，再用这条路径。');
      return;
    }
    if (_importing) return;
    setState(() {
      _importing = true;
      _fetchStage = null;
      _fetchReceived = 0;
      _fetchTotal = null;
    });
    try {
      final exports = await listPcExports(api);
      if (!mounted) return;
      if (exports.isEmpty) {
        _snack('电脑上没有可用的导出文件。');
        return;
      }
      final picked = await showModalBottomSheet<WeldRemoteExport>(
        context: context,
        showDragHandle: true,
        backgroundColor: ApplePalette.of(context).card,
        builder: (sheet) => SafeArea(
          child: ListView(
            shrinkWrap: true,
            children: [
              for (final item in exports)
                ListTile(
                  dense: true,
                  title: Text(item.name, style: const TextStyle(fontSize: 13)),
                  subtitle: Text(
                    formatBytes(item.size),
                    style: const TextStyle(fontSize: 12),
                  ),
                  onTap: () => Navigator.of(sheet).pop(item),
                ),
            ],
          ),
        ),
      );
      if (picked == null || !mounted) return;
      setState(() {
        _fetchStage = '下载';
        _fetchReceived = 0;
        _fetchTotal = picked.size > 0 ? picked.size : null;
      });
      final dir = await getApplicationSupportDirectory();
      final target = File(
        p.join(dir.path, 'weld', weldDownloadFileName(picked.name)),
      );
      await downloadPcExport(
        api,
        picked.name,
        target,
        expectedSize: picked.size,
        onProgress: (progress) {
          if (!mounted) return;
          setState(() {
            _fetchReceived = progress.received;
            if (progress.total != null) _fetchTotal = progress.total;
          });
        },
      );
      if (!mounted) return;
      setState(() => _fetchStage = '解析');
      await _open(target.path);
    } on WeldStageError catch (problem) {
      _snack(problem.userMessage);
    } catch (problem) {
      _snack('取文件失败：$problem');
    } finally {
      if (mounted) {
        setState(() {
          _importing = false;
          _fetchStage = null;
        });
      }
    }
  }

  Future<void> _openRecent(WeldRecentBoard item) async {
    final ok = await _desk?.openRecent(item) ?? false;
    if (!mounted) return;
    if (!ok) _snack(_desk?.error ?? '打开失败：未知原因');
  }

  Future<void> _open(String path) async {
    final desk = _desk;
    if (desk == null) return;
    final previousPath = desk.htmlPath;
    final ok = await desk.openHtml(path);
    if (!mounted) return;
    if (!ok) {
      _snack(desk.error ?? '打开失败：未知原因');
      return;
    }
    final changed = previousPath != desk.htmlPath;
    setState(() {
      _selectedToken = null;
      _focusedToken = null;
      _highlightFailed = false;
      _assertSeq++;
      if (changed) {
        _mode3d = false;
        _boardReady = false;
        _boardFull = false;
      }
    });
    // 换板后推荐组也换了：真值立刻跟着换（板图重新就绪时再推一次）
    unawaited(_syncRecommendFocus(force: true));
    if ((desk.loadNote ?? '').isNotEmpty) _snack(desk.loadNote!);
  }

  // ---------------- 勾选 ----------------

  WeldSlot? _slotFor(WeldRowMatch item) {
    final desk = _desk;
    final manual = desk?.manualSlotFor(item.row.token);
    final picked = desk?.pickedFor(item.row.token);
    for (final slot in item.slots) {
      if (manual != null &&
          slot.boxUid == manual.boxUid &&
          slot.row == manual.row &&
          slot.col == manual.col) {
        return slot;
      }
      if (picked != null &&
          slot.boxUid == picked.boxUid &&
          slot.row == picked.row &&
          slot.col == picked.col) {
        return slot;
      }
    }
    return item.slots.isEmpty ? null : item.slots.first;
  }

  Future<void> _toggle(WeldRowMatch item, bool checked) async {
    final desk = _desk;
    if (desk == null) return;
    final slot = _slotFor(item);
    String message;
    try {
      message = await desk.toggle(item, slot: slot, checked: checked);
    } catch (error) {
      if (mounted) _snack('改库存失败：$error');
      return;
    }
    if (!mounted) return;
    if (message.isNotEmpty) _snack(message);
    await _boardKey.currentState?.setWelded(item.row.refs, checked);
  }

  Future<void> _startNextBoard() async {
    final desk = _desk;
    if (desk == null) return;
    final rows = desk.rows.where(desk.isDone).toList();
    if (rows.isEmpty) {
      _snack('还没有勾选任何一行。');
      return;
    }
    final answer = await showCupertinoDialog<bool>(
      context: context,
      builder: (dialog) => CupertinoAlertDialog(
        title: const Text('开始下一块板'),
        content: const Text(
          '将清空本板所有勾选记录；已扣减的库存保留（视为已用掉）。\n'
          '要退回库存，请先取消勾选，或在「变动记录」里撤销。',
        ),
        actions: [
          CupertinoDialogAction(
            onPressed: () => Navigator.of(dialog).pop(false),
            child: const Text('取消'),
          ),
          CupertinoDialogAction(
            isDefaultAction: true,
            isDestructiveAction: true,
            onPressed: () => Navigator.of(dialog).pop(true),
            child: const Text('清空勾选'),
          ),
        ],
      ),
    );
    if (answer != true) return;
    final refs = [for (final item in rows) item.row.refs];
    final used = await desk.startNextBoard();
    for (final list in refs) {
      await _boardKey.currentState?.setWelded(list, false);
    }
    if (!mounted) return;
    _snack('已为下一块板做好准备（库存保持已扣 ${formatQtyNumber(used)} 件）');
  }

  void _snack(String text) {
    if (!mounted || text.isEmpty) return;
    // 浮在页面底部之上：焊完后的提示不能盖住二级页的底部按钮
    ScaffoldMessenger.of(context)
      ..hideCurrentSnackBar()
      ..showSnackBar(
        SnackBar(
          content: Text(text),
          behavior: SnackBarBehavior.floating,
          margin: const EdgeInsets.fromLTRB(12, 0, 12, 76),
        ),
      );
  }

  // ---------------- 板图联动 ----------------

  Future<void> _focusBoard(WeldRowMatch item) async {
    // 反向联动进来的：页面已经是选中态，再推一次只会多一次 JS 往返 + 闪一下
    if (_syncFromBoard) return;
    // 记账在找板图之前：测试里板图是假 widget，没有 State
    weldFocusCount++;
    weldFocusRefs = List<String>.from(item.row.refs);
    final board = _boardKey.currentState;
    if (board == null) return;
    final t1 = DateTime.now();
    final ok = await board.focusRefs(item.row.refs);
    final t2 = DateTime.now();
    _focusT2 = t2;
    if (!mounted) return;
    if (!ok) {
      _snack('板图里还没出现这一行（页面可能还在加载）。');
      return;
    }
    if (kWeldPerfLog) {
      final t0 = _tapT0;
      debugPrint(
        '[weld-focus] t0->t1='
        '${t0 == null ? '-' : t1.difference(t0).inMilliseconds}ms '
        't1->t2=${t2.difference(t1).inMilliseconds}ms '
        'refs=${item.row.refs.length}',
      );
    }
  }

  /// 页面回传「高亮上屏」：t3。
  void _onBoardFocused(DateTime at) {
    if (!kWeldPerfLog) return;
    final t2 = _focusT2;
    final t0 = _tapT0;
    if (t2 == null) return;
    debugPrint(
      '[weld-focus] t2->t3=${at.difference(t2).inMilliseconds}ms '
      'total=${t0 == null ? '-' : at.difference(t0).inMilliseconds}ms',
    );
  }

  /// 二级详情：值 + 规格 + 6 列表格 + 库位图浮层 + 底部按钮。
  WeldRowMatch? get _detailItem {
    final token = _detailToken;
    if (token == null) return null;
    for (final item in _desk?.rows ?? const <WeldRowMatch>[]) {
      if (item.row.token == token) return item;
    }
    return null;
  }

  void _openDetail(WeldRowMatch item) {
    tapHaptic(HapticKind.light);
    // 进二级先收键盘：不然搜索框的光标一直闪，也挡住表格
    FocusScope.of(context).unfocus();
    setState(() {
      _detailToken = item.row.token;
      _selectedToken = item.row.token;
    });
  }

  void _closeDetail() {
    if (_detailToken == null) return;
    setState(() => _detailToken = null);
  }

  /// 表格行 → 该盒库位图小浮层（等比缩放、目标格高亮）。
  ///
  /// 盒子尺寸在浮层里异步读：不先 await，浮层立刻出现，读到了再补格子。
  Future<void> _openSlotMap(WeldSlot slot) async {
    final db = _app?.database;
    await showDialog<void>(
      context: context,
      builder: (_) => _SlotMapDialog(
        slot: slot,
        loadBox: () async => await db?.box(slot.boxUid),
      ),
    );
  }

  /// 二级页底部按钮：扣 N 个 / 取消已焊并恢复库存 / 完成这组。
  Future<void> _detailPrimary(WeldRowMatch item) async {
    final desk = _desk;
    if (desk == null) return;
    final done = desk.isDone(item);
    await _toggle(item, !done);
    if (!mounted) return;
    _closeDetail();
    if (_mode == WeldMode.recommend) await _followRecommendation();
  }

  void _onBoardRowTapped(List<String> refs) {
    // 空 refs 也要处理（清选中），所以先判空再判「已经是它」
    // 页面点击后会把这一行回传；如果它就是当前选中的那组，说明这次回传
    // 是我们自己推过去的（清单 → 点页面单元格 → 页面回传），直接吞掉：
    // 不吞就会 清单 → 页面 → 清单 → … 无限循环（真机：卡死 + 马达连震）。
    if (refs.isEmpty) {
      _clearSelection();
      // 页面自己把选中清掉了（点 3D 空白、视图重建）：推荐组必须马上补回来
      if (_mode == WeldMode.recommend) {
        _scheduleHighlightAssert(const Duration(milliseconds: 100));
      }
      return;
    }
    if (_mode == WeldMode.recommend) {
      // 回传的就是推荐组自己（我们刚刚推过去的点击回显）：别再断言，否则会
      // 自己推自己 → 页面每秒重选十几次，3D 根本画不出来。
      final wanted = {for (final ref in _recommendRefs) ref.toUpperCase()};
      final echoed = refs.every((ref) => wanted.contains(ref.toUpperCase()));
      if (!echoed) {
        // 用户点到了别组，页面把选中挪走了：把推荐组补回来
        _scheduleHighlightAssert(const Duration(milliseconds: 100));
      }
      return;
    }
    final wanted = {for (final ref in refs) ref.toUpperCase()};
    WeldRowMatch? hit;
    for (final item in _desk?.rows ?? const <WeldRowMatch>[]) {
      if (item.row.refs.any(wanted.contains)) {
        hit = item;
        break;
      }
    }
    if (hit == null) return;
    if (hit.row.token == _selectedToken) return; // 已经选中：不再推回去
    unawaited(_selectFromBoard(hit));
  }

  /// 3D 点元件 → 清单定位：期间 `_focusBoard` 短路，避免自己推自己。
  Future<void> _selectFromBoard(WeldRowMatch hit) async {
    _syncFromBoard = true;
    try {
      await _selectGroup(hit, scroll: true);
    } finally {
      _syncFromBoard = false;
    }
  }

  // ---------------- 推荐 / 搜索 ----------------

  /// 推荐队列：按推荐顺序（量大的阻容先、同封装排在一起），已跳过的不参与。
  List<WeldRowMatch> get _guideQueue {
    final desk = _desk;
    if (desk == null) return const [];
    return [
      for (final hit in searchWeldRows(desk.rows, ''))
        if (!desk.isSkipped(hit.item)) hit.item,
    ];
  }

  WeldRowMatch? get _nextPick {
    final desk = _desk;
    if (desk == null) return null;
    for (final item in _guideQueue) {
      if (!desk.isDone(item)) return item;
    }
    return null;
  }

  int get _queueTotal => _guideQueue.length;

  /// 当前这颗在「可焊队列」里的位置（1 起）。
  int get _queueRank {
    final next = _nextPick;
    if (next == null) return _queueTotal;
    final index = _guideQueue.indexWhere(
      (item) => item.row.token == next.row.token,
    );
    return index < 0 ? 1 : index + 1;
  }

  /// 搜索模式下真正显示的组：空查询只列未焊；有查询时命中的都列（已焊带标记）。
  List<WeldSearchHit> _visibleHits(WeldDesk desk) {
    final query = _query.trim();
    final all = searchWeldRows(desk.rows, query);
    if (query.isNotEmpty) return all;
    return [
      for (final hit in all)
        if (!desk.isDone(hit.item)) hit,
    ];
  }

  void _onQueryChanged(String value) {
    setState(() {}); // 清空按钮要立刻出来
    _debounceTimer?.cancel();
    if (value.trim().isNotEmpty && _query.isEmpty && _scroll.hasClients) {
      _restoreOffset = _scroll.offset;
    }
    _debounceTimer = Timer(_debounceDelay, () {
      if (!mounted) return;
      final empty = value.trim().isEmpty;
      setState(() => _query = empty ? '' : value);
      if (empty && _scroll.hasClients) {
        // 清空查询：回到输入前的滚动位置
        final max = _scroll.position.maxScrollExtent;
        _scroll.jumpTo(_restoreOffset.clamp(0.0, max));
      }
    });
  }

  void _setMode(WeldMode mode) {
    if (mode == _mode) return;
    tapHaptic();
    // 换模式时收键盘（搜索框的光标会一直闪）
    FocusScope.of(context).unfocus();
    setState(() => _mode = mode);
    _focusedToken = null;
    _assertSeq++;
    if (mode == WeldMode.recommend) {
      _syncRecommendFocus(force: true);
    } else {
      _recommendRefs = const [];
      _highlightFailed = false;
    }
  }

  /// 3D 板图真的能收 JS 了（真机 onReady / 测试里的假板图）。
  bool get _boardReadyNow => _boardReady || weldTestBoardReady;

  /// 推荐模式：固定高亮当前这一组（点 3D 空白也不清除）。
  ///
  /// [force] = 不管指针有没有变都重新下发一次（页面刚加载、旋转、切回来）。
  Future<void> _syncRecommendFocus({bool force = false}) async {
    if (_mode != WeldMode.recommend) return;
    final item = _nextPick;
    if (item == null) {
      _focusedToken = null;
      _recommendRefs = const [];
      return;
    }
    final changed = item.row.token != _focusedToken;
    // 先更新真值，再置高亮：指针换组时，高亮不会还停在旧组
    _focusedToken = item.row.token;
    _recommendRefs = List<String>.from(item.row.refs);
    if (changed) {
      _assertSeq++;
      _highlightFailed = false;
    }
    if (!changed && !force) return;
    if (!_boardReadyNow) return;
    _highlightFailed = false;
    await _pushRecommendHighlight();
  }

  /// 把 `_recommendRefs` 推到页面：先清旧组（可选），再点亮这一组。
  Future<void> _pushRecommendHighlight({bool clearFirst = false}) async {
    final refs = _recommendRefs;
    if (refs.isEmpty) return;
    weldFocusCount++;
    weldFocusRefs = List<String>.from(refs);
    if (clearFirst) {
      weldClearFocusCount++;
      await _clearBoardHighlight();
    }
    final board = _boardKey.currentState;
    if (board != null) {
      await board.focusRefs(refs);
      return;
    }
    await weldTestFocusRefs?.call(refs);
  }

  Future<void> _clearBoardHighlight() async {
    final board = _boardKey.currentState;
    if (board != null) {
      await board.clearFocus();
    } else {
      await weldTestClearHighlight?.call();
    }
  }

  /// 延迟重断言（旋转/尺寸变化/切回页签），合并连续事件。
  void _scheduleHighlightAssert(Duration delay) {
    _highlightTimer?.cancel();
    _highlightTimer = Timer(delay, () {
      if (!mounted) return;
      unawaited(_assertRecommendHighlight());
    });
  }

  /// 断言页面里这一组的位号全都亮着（`lit >= total`，total 为页面这一行能认到的位号数）。
  ///
  /// 不一致就 `clear → focus` 一次，**最多重试 1 次**（间隔 200ms），
  /// 还不行就在 3D 顶部提示，绝不静默失败。
  Future<void> _assertRecommendHighlight() async {
    if (_mode != WeldMode.recommend) return;
    final refs = _recommendRefs;
    if (refs.isEmpty || !_boardReadyNow) return;
    final board = _boardKey.currentState;
    final probe = weldTestHighlightCount;
    if (board == null && probe == null) return;
    final seq = ++_assertSeq;
    for (var attempt = 0; attempt < 2; attempt++) {
      final state = board != null
          ? await board.highlightState(refs)
          : (total: refs.length, lit: await probe!.call(refs));
      if (!mounted || seq != _assertSeq) return;
      if (state.total > 0 && state.lit >= state.total) {
        if (_highlightFailed) setState(() => _highlightFailed = false);
        return;
      }
      if (attempt == 0) {
        await _pushRecommendHighlight(clearFirst: true);
        await Future<void>.delayed(const Duration(milliseconds: 200));
        if (!mounted || seq != _assertSeq) return;
      }
    }
    if (!mounted || seq != _assertSeq) return;
    if (!_highlightFailed) setState(() => _highlightFailed = true);
  }


  /// 选中一组并让 3D 点亮它（搜索模式；不进二级）。
  Future<void> _selectGroup(WeldRowMatch item, {bool scroll = false}) async {
    // 已经是它：不重复推（页面会再回传一次，白白多一轮）
    if (_selectedToken == item.row.token && !scroll) return;
    tapHaptic();
    setState(() => _selectedToken = item.row.token);
    if (scroll) _scrollToToken(item.row.token);
    await _focusBoard(item);
  }

  /// 点 3D 空白：清选中 + clearFocus。
  ///
  /// **推荐模式不响应**：推荐组的高亮是常亮的，只有推进（完成/跳过）才
  /// `clear → focus(新组)`（见 `_followRecommendation`）。
  void _clearSelection() {
    if (_mode == WeldMode.recommend) return;
    if (_selectedToken == null) return;
    weldClearFocusCount++;
    setState(() => _selectedToken = null);
    _boardKey.currentState?.clearFocus();
  }

  void _tapHit(WeldSearchHit hit) {
    _tapT0 = DateTime.now();
    if (_selectedToken == hit.item.row.token) {
      // 再点同一行：进二级详情（分段控件位置不变）
      _openDetail(hit.item);
      return;
    }
    _selectGroup(hit.item);
  }

  void _scrollToToken(String token) {
    if (!_scroll.hasClients) return;
    final desk = _desk;
    if (desk == null) return;
    final hits = _visibleHits(desk);
    final index = hits.indexWhere((hit) => hit.item.row.token == token);
    if (index < 0) return;
    final max = _scroll.position.maxScrollExtent;
    _scroll.animateTo(
      (index * _SearchRow.extent).clamp(0.0, max),
      duration: const Duration(milliseconds: 220),
      curve: Curves.easeOut,
    );
  }

  /// 完成当前这一组：扣 N 个并标记整组已焊，然后推进到下一组。
  Future<void> _completeNext() async {
    final next = _nextPick;
    if (next == null) return;
    await _toggle(next, true);
    if (!mounted) return;
    await _followRecommendation();
  }

  /// 跳过当前这一组：不扣库存，推进到下一组。
  Future<void> _skipNext() async {
    final next = _nextPick;
    if (next == null) return;
    await _desk?.skip(next);
    if (!mounted) return;
    await _followRecommendation();
  }

  /// 推荐推进：先更新 `_recommendRefs`，再点亮新的一组。
  Future<void> _followRecommendation() async {
    final next = _nextPick;
    // 先更新真值，再置高亮：指针换组的那一刻也不允许「高亮还停在旧组」
    _focusedToken = next?.row.token;
    _recommendRefs = next == null
        ? const []
        : List<String>.from(next.row.refs);
    _assertSeq++;
    _highlightFailed = false;
    setState(() {});
    if (next == null) {
      // 整块板都焊完了：清掉旧组的高亮
      weldClearFocusCount++;
      await _clearBoardHighlight();
      return;
    }
    if (!_boardReadyNow) {
      // 还没就绪：账先记上（推进确实清了旧组），就绪后 onReady 会补推
      weldClearFocusCount++;
      return;
    }
    // 先清旧组，再点亮新组（真值在上一段已经换好了）
    weldClearFocusCount++;
    await _clearBoardHighlight();
    await _pushRecommendHighlight();
    _scheduleHighlightAssert(const Duration(milliseconds: 300));
  }


  Future<void> _switchMode(bool to3d) async {
    final board = _boardKey.currentState;
    if (board == null) {
      _snack('板图还没准备好。');
      return;
    }
    final ok = await board.clickMode(to3d ? '3D' : '简图');
    if (!mounted) return;
    if (!ok) {
      _snack('这份页面的 3D / 简图 由它自己决定（手机版布局没有这个按钮）。');
      return;
    }
    setState(() => _mode3d = to3d);
    // 3D ↔ 简图会重建画布，页面自己的选中态常常没了：稍后把推荐高亮补回来
    _scheduleHighlightAssert(const Duration(milliseconds: 300));
    if (!to3d) return;
    // 3D 要建 WebGL 上下文；3 秒还没 canvas 就当失败，退回简图
    await Future<void>.delayed(const Duration(seconds: 3));
    if (!mounted) return;
    _scheduleHighlightAssert(const Duration(milliseconds: 100));
    final drawn = await board.hasCanvas();
    if (!mounted) return;
    if (!drawn) {
      setState(() => _mode3d = false);
      await board.clickMode('简图');
      if (mounted) _snack('3D 没有画出来（可能是 WebGL 不可用），已回到简图。');
    }
  }

  Future<void> _applyWeldedToBoard() async {
    final desk = _desk;
    if (desk == null || !_boardReady) return;
    // 页面表格是异步渲染的：点早了会找不到行，隔一会儿再补几次
    for (var attempt = 0; attempt < 4; attempt++) {
      var missed = 0;
      for (final item in desk.rows) {
        if (!desk.isDone(item)) continue;
        final ok =
            await _boardKey.currentState?.setWelded(item.row.refs, true) ??
            false;
        if (!ok) missed++;
      }
      if (missed == 0) return;
      await Future<void>.delayed(const Duration(milliseconds: 1200));
      if (!mounted || !_boardReady) return;
    }
  }

  // ---------------- 界面 ----------------

  @override
  Widget build(BuildContext context) {
    final desk = _desk;
    if (desk == null) {
      return const Padding(
        padding: EdgeInsets.all(20),
        child: EmptyHint(text: '本地数据还没准备好，稍候再试。'),
      );
    }
    if (desk.board == null) {
      return Column(
        crossAxisAlignment: CrossAxisAlignment.stretch,
        children: [
          if (_importing && _fetchStage != null)
            Padding(
              padding: const EdgeInsets.fromLTRB(16, 8, 16, 0),
              child: _fetchBanner(),
            ),
          Expanded(child: _emptyState(desk)),
        ],
      );
    }
    return LayoutBuilder(
      builder: (context, constraints) {
        // 手机：3D 在上、分段 + 内容区在下；横屏改成 3D 在左、内容区在右。
        final side = constraints.maxWidth > constraints.maxHeight;
        if (side) {
          if (_boardFull) return _boardArea(desk);
          // 3D : 信息区 = 6 : 4；信息区给一个 360dp 下限，太窄时再让 3D 让一点。
          return Row(
            crossAxisAlignment: CrossAxisAlignment.stretch,
            children: [
              Expanded(flex: 6, child: _boardArea(desk)),
              Expanded(
                flex: 4,
                child: ConstrainedBox(
                  constraints: const BoxConstraints(minWidth: _minInfoWidth),
                  child: Column(
                    crossAxisAlignment: CrossAxisAlignment.stretch,
                    children: [
                      _segment(),
                      Expanded(child: _content(desk)),
                    ],
                  ),
                ),
              ),
            ],
          );
        }
        final height = _boardFull
            ? constraints.maxHeight
            : constraints.maxHeight * _boardFraction;
        return Column(
          crossAxisAlignment: CrossAxisAlignment.stretch,
          children: [
            SizedBox(height: height, child: _boardArea(desk)),
            if (!_boardFull) ...[_segment(), Expanded(child: _content(desk))],
          ],
        );
      },
    );
  }

  /// 「推荐 | 搜索」分段控件：常驻在 3D 下方，内容区换层时位置不变。
  Widget _segment() {
    final palette = ApplePalette.of(context);
    return Padding(
      padding: EdgeInsets.fromLTRB(_pad, _side ? 4 : 8, _pad, _side ? 2 : 4),
      child: SizedBox(
        height: 32,
        child: CupertinoSlidingSegmentedControl<int>(
          key: const ValueKey('weld-mode-segment'),
          groupValue: _mode.index,
          backgroundColor: palette.fill,
          thumbColor: palette.isDark ? palette.cardElevated : palette.card,
          padding: const EdgeInsets.all(2),
          children: {
            for (final mode in WeldMode.values)
              mode.index: SizedBox(
                height: 28,
                child: Center(
                  child: Text(
                    switch (mode) {
                      WeldMode.recommend => '推荐',
                      WeldMode.search => '搜索',
                    },
                    style: TextStyle(
                      fontSize: 13,
                      fontWeight: FontWeight.w600,
                      color: palette.text,
                    ),
                  ),
                ),
              ),
          },
          onValueChanged: (value) {
            if (value == null) return;
            _setMode(WeldMode.values[value]);
          },
        ),
      ),
    );
  }

  Widget _content(WeldDesk desk) {
    final detail = _detailItem;
    final Widget child = detail == null
        ? KeyedSubtree(
            key: ValueKey('weld-level-${_mode.name}'),
            child: _mode == WeldMode.recommend
                ? _recommendPane(desk)
                : _searchPane(desk),
          )
        : _WeldDetailPane(
            key: const ValueKey('weld-level-detail'),
            item: detail,
            activeSlot: _slotFor(detail),
            done: desk.isDone(detail),
            skipped: desk.isSkipped(detail),
            qtyText: (slot) => _qtyLine(detail, slot),
            onBack: _closeDetail,
            onChoose: (slot) => _useSlot(detail, slot),
            onPrimary: () => _detailPrimary(detail),
            onOpenMap: _openSlotMap,
            dense: _side,
          );
    return KeyedSubtree(
      key: const ValueKey('weld-content'),
      child: AnimatedSwitcher(
        duration: const Duration(milliseconds: 220),
        switchInCurve: Curves.easeOutCubic,
        switchOutCurve: Curves.easeInCubic,
        layoutBuilder: (current, previous) =>
            Stack(fit: StackFit.expand, children: [...previous, ?current]),
        // 二级「右进右出」：进场从右侧滑入，退场滑回右侧
        transitionBuilder: (child, animation) => SlideTransition(
          position: Tween<Offset>(
            begin: const Offset(1, 0),
            end: Offset.zero,
          ).animate(animation),
          child: child,
        ),
        child: child,
      ),
    );
  }

  /// 推荐：只显示当前这一组的卡片（不在列表里挑）。
  ///
  /// 卡片高度有界：表格高了就在卡片内部滚动，「完成 / 跳过」永远钉在卡底。
  Widget _recommendPane(WeldDesk desk) {
    final item = _nextPick;
    return Column(
      key: const ValueKey('weld-recommend-pane'),
      crossAxisAlignment: CrossAxisAlignment.stretch,
      children: [
        if (_importing && _fetchStage != null)
          Padding(
            padding: const EdgeInsets.fromLTRB(16, 4, 16, 10),
            child: _fetchBanner(),
          ),
        Expanded(
          child: Padding(
            padding: EdgeInsets.fromLTRB(_pad, _side ? 2 : 4, _pad, _side ? 8 : 16),
            child: _RecommendCard(
              item: item,
              rank: _queueRank,
              total: _queueTotal,
              done: desk.done,
              dense: _side,
              activeSlot: item == null ? null : _slotFor(item),
              qtyText: item == null
                  ? (slot) => (text: '', sub: null)
                  : (slot) => _qtyLine(item, slot),
              stockHint: item == null ? null : _stockHint(item),
              onChoose: (slot) => _useSlot(item!, slot),
              onComplete: _completeNext,
              onSkip: _skipNext,
              onDetail: item == null ? null : () => _openDetail(item),
              onRestart: _restartBoard,
              onFindInStock: item == null
                  ? () {}
                  : () => _openStockSearch(item),
            ),
          ),
        ),
      ],
    );
  }

  /// 搜索：空查询列全部未焊组，输入即按四通道过滤。
  ///
  /// 已焊的组统一收进列表末尾的「已焊接 N 组」；命中已焊组时自动展开。
  Widget _searchPane(WeldDesk desk) {
    final query = _query.trim();
    final sections = splitWeldSearch(
      searchWeldRows(desk.rows, query),
      isWelded: desk.isDone,
      weldedAt: desk.weldedAt,
    );
    final autoOpen = query.isNotEmpty && sections.welded.isNotEmpty;
    final open = _weldedOpen || autoOpen;
    final palette = ApplePalette.of(context);
    return Column(
      crossAxisAlignment: CrossAxisAlignment.stretch,
      children: [
        Padding(
          padding: EdgeInsets.fromLTRB(_side ? 8 : 12, 2, _side ? 8 : 12, 4),
          child: _searchField(),
        ),
        Padding(
          padding: EdgeInsets.fromLTRB(_pad, 0, _side ? 4 : 6, 2),
          child: Row(
            children: [
              Expanded(
                child: Text(
                  '共 ${sections.total} 组',
                  style: TextStyle(fontSize: 12, color: palette.textSecondary),
                ),
              ),
              TextButton(
                onPressed: _startNextBoard,
                style: TextButton.styleFrom(
                  visualDensity: VisualDensity.compact,
                  minimumSize: const Size(0, 24),
                  padding: const EdgeInsets.symmetric(horizontal: 6),
                  tapTargetSize: MaterialTapTargetSize.shrinkWrap,
                ),
                child: const Text('下一块板', style: TextStyle(fontSize: 11.5)),
              ),
            ],
          ),
        ),
        if (_importing && _fetchStage != null)
          Padding(
            padding: const EdgeInsets.fromLTRB(16, 0, 16, 8),
            child: _fetchBanner(),
          ),
        Expanded(
          child: _hitList(desk, sections, open: open, hint: autoOpen),
        ),
      ],
    );
  }

  Widget _hitList(
    WeldDesk desk,
    WeldSearchSections sections, {
    required bool open,
    required bool hint,
  }) {
    if (sections.isEmpty) {
      return const EmptyHint(text: '没有符合条件的组。', icon: Icons.search_off_rounded);
    }
    return ListView(
      key: const ValueKey('weld-list'),
      controller: _scroll,
      physics: const BouncingScrollPhysics(),
      padding: EdgeInsets.fromLTRB(_side ? 8 : 12, 0, _side ? 8 : 12, 20),
      children: [
        for (final hit in sections.active) _row(desk, hit),
        if (sections.welded.isNotEmpty) ...[
          _weldedHeader(sections.welded.length, open: open, hint: hint),
          // 展开 / 收起 200ms；行本身淡入并从上往下「落进」这一组
          AnimatedSize(
            duration: const Duration(milliseconds: 200),
            curve: Curves.easeOut,
            alignment: Alignment.topCenter,
            child: open
                ? Column(
                    children: [
                      for (final hit in sections.welded)
                        TweenAnimationBuilder<double>(
                          key: ValueKey(
                            'weld-welded-${hit.item.row.refs.first}',
                          ),
                          tween: Tween<double>(begin: 0, end: 1),
                          duration: const Duration(milliseconds: 200),
                          curve: Curves.easeOut,
                          builder: (context, value, child) => Opacity(
                            opacity: value,
                            child: Transform.translate(
                              offset: Offset(0, -10 * (1 - value)),
                              child: child,
                            ),
                          ),
                          child: _row(desk, hit),
                        ),
                    ],
                  )
                : const SizedBox(width: double.infinity),
          ),
        ],
      ],
    );
  }

  Widget _row(WeldDesk desk, WeldSearchHit hit) => _SearchRow(
    key: ValueKey('weld-row-${hit.item.row.refs.first}'),
    hit: hit,
    slot: _slotFor(hit.item),
    welded: desk.isDone(hit.item),
    selected: _selectedToken == hit.item.row.token,
    dense: _side,
    onTap: () => _tapHit(hit),
  );

  Widget _weldedHeader(int count, {required bool open, required bool hint}) {
    final palette = ApplePalette.of(context);
    return InkWell(
      key: const ValueKey('weld-welded-header'),
      onTap: () {
        tapHaptic();
        setState(() => _weldedOpen = !open);
        _app?.database?.setMetaValue(_weldedOpenKey, open ? '0' : '1');
      },
      child: SizedBox(
        height: 44,
        child: Row(
          children: [
            Icon(Icons.check_circle_rounded, size: 15, color: palette.success),
            const SizedBox(width: 6),
            Text(
              '已焊接 $count 组',
              style: TextStyle(
                fontSize: 12.5,
                fontWeight: FontWeight.w600,
                color: palette.textSecondary,
              ),
            ),
            if (hint) ...[
              const SizedBox(width: 8),
              Text(
                '命中已焊组',
                style: TextStyle(fontSize: 11, color: palette.accent),
              ),
            ],
            const Spacer(),
            Icon(
              open ? Icons.expand_less_rounded : Icons.expand_more_rounded,
              size: 16,
              color: palette.textTertiary,
            ),
          ],
        ),
      ),
    );
  }

  /// 库存列：扣过这一组的库位写 `原 → 现`，扣成负数再加一行灰字「已欠 N」。
  WeldQtyLine _qtyLine(WeldRowMatch item, WeldSlot slot) {
    final picked = _desk?.pickedFor(item.row.token);
    if (picked != null &&
        picked.boxUid == slot.boxUid &&
        picked.row == slot.row &&
        picked.col == slot.col) {
      final before = picked.before;
      if (before != null) {
        final after = before - picked.used;
        return (
          text: '${formatQtyNumber(before)} → ${formatQtyNumber(after)}',
          sub: after < 0 ? '已欠 ${formatQtyNumber(-after)}' : null,
        );
      }
    }
    final qty = slot.qty;
    return (
      text: formatQty(qty),
      sub: qty != null && qty < 0 ? '已欠 ${formatQtyNumber(-qty)}' : null,
    );
  }

  /// 库存不够时的提示（不阻塞：照扣，扣成负数）。
  String? _stockHint(WeldRowMatch item) {
    final desk = _desk;
    if (desk == null || desk.isDone(item)) return null;
    if (desk.pickedFor(item.row.token) != null) return null;
    final slot = _slotFor(item);
    final qty = slot?.qty;
    final need = item.row.need;
    if (qty == null || need <= 0 || qty >= need) return null;
    return '库存不足，本次扣 ${formatQtyNumber(need.toDouble())}，'
        '该库位扣后 ${formatQtyNumber(qty - need)}';
  }

  Future<void> _useSlot(WeldRowMatch item, WeldSlot slot) async {
    await _desk?.chooseSlot(item, slot);
  }

  /// 「去库存里找 ›」：带着这一行的值/型号跳到库存查询。
  ///
  /// 库存查询平时是页签内容（不带 Scaffold）；这里单独 push 一页，
  /// 所以给它套一个 Scaffold + 返回按钮，不然 TextField 没有 Material 祖先。
  Future<void> _openStockSearch(WeldRowMatch item) async {
    await Navigator.of(context).push(
      MaterialPageRoute<void>(
        builder: (_) => Scaffold(
          appBar: AppBar(
            title: const Text('库存查询'),
            leading: const BackButton(),
          ),
          body: SearchPage(initialQuery: weldStockQuery(item.row)),
        ),
      ),
    );
  }

  Future<void> _restartBoard() async {
    final answer = await showCupertinoDialog<bool>(
      context: context,
      builder: (dialog) => CupertinoAlertDialog(
        title: const Text('重新开始这块板'),
        content: const Text('清空本板所有勾选与跳过记录（已扣的库存不会退回）。'),
        actions: [
          CupertinoDialogAction(
            onPressed: () => Navigator.of(dialog).pop(false),
            child: const Text('取消'),
          ),
          CupertinoDialogAction(
            isDefaultAction: true,
            isDestructiveAction: true,
            onPressed: () => Navigator.of(dialog).pop(true),
            child: const Text('重新开始'),
          ),
        ],
      ),
    );
    if (answer != true) return;
    await _startNextBoard();
    if (!mounted) return;
    _focusedToken = null;
    await _syncRecommendFocus();
  }

  /// 从电脑取文件时的进度条：阶段 + `8.3 / 19.2 MB · 43%`。
  Widget _fetchBanner() {
    final total = _fetchTotal;
    final fraction = total != null && total > 0
        ? (_fetchReceived / total).clamp(0.0, 1.0)
        : null;
    final text = total != null && total > 0
        ? '${sizeText(_fetchReceived)} / ${sizeText(total)}'
              ' · ${((fraction ?? 0) * 100).round()}%'
        : '已收 ${sizeText(_fetchReceived)}';
    return SectionCard(
      padding: const EdgeInsets.fromLTRB(14, 10, 14, 10),
      child: Column(
        crossAxisAlignment: CrossAxisAlignment.start,
        children: [
          Row(
            children: [
              const Icon(
                Icons.downloading_rounded,
                size: 16,
                color: AppColors.accent,
              ),
              const SizedBox(width: 6),
              Text(
                '${_fetchStage ?? '准备'}中…',
                style: TextStyle(
                  fontSize: 13,
                  fontWeight: FontWeight.w600,
                  color: ApplePalette.of(context).text,
                ),
              ),
              const Spacer(),
              Text(
                text,
                style: TextStyle(
                  fontSize: 12,
                  color: ApplePalette.of(context).textSecondary,
                ),
              ),
            ],
          ),
          const SizedBox(height: 8),
          ClipRRect(
            borderRadius: BorderRadius.circular(3),
            child: LinearProgressIndicator(
              // 下载按字节有进度；解析说不清百分比，就让它自己转
              value: _fetchStage == '下载' ? fraction : null,
              minHeight: 5,
              backgroundColor: AppColors.lineSoft,
              color: AppColors.accent,
            ),
          ),
        ],
      ),
    );
  }

  Widget _emptyState(WeldDesk desk) {
    return ListView(
      padding: const EdgeInsets.fromLTRB(16, 4, 16, 20),
      children: [
        const SizedBox(height: 24),
        Icon(
          Icons.view_in_ar_outlined,
          size: 46,
          color: ApplePalette.of(context).textSecondary,
        ),
        const SizedBox(height: 12),
        Center(
          child: Text(
            '还没有导入板子',
            style: TextStyle(
              fontSize: 15,
              fontWeight: FontWeight.w700,
              color: ApplePalette.of(context).text,
            ),
          ),
        ),
        const SizedBox(height: 6),
        Center(
          child: Text(
            '导入立创「焊接辅助工具 → 导出 → 离线 Html」的文件，\n'
            '就能看板图（3D / 简图）并对着清单焊接。',
            textAlign: TextAlign.center,
            style: TextStyle(
              fontSize: 12.5,
              color: ApplePalette.of(context).textSecondary,
              height: 1.5,
            ),
          ),
        ),
        const SizedBox(height: 16),
        FilledButton.icon(
          onPressed: _openImportMenu,
          icon: const Icon(Icons.file_open_outlined, size: 18),
          label: const Text('导入 HTML'),
        ),
        if (desk.recent.isNotEmpty) ...[
          const SizedBox(height: 18),
          Text(
            '最近打开的板子',
            style: TextStyle(
              fontSize: 12.5,
              color: ApplePalette.of(context).textSecondary,
            ),
          ),
          const SizedBox(height: 6),
          for (final item in desk.recent.take(4))
            Card(
              margin: const EdgeInsets.only(bottom: 8),
              color: ApplePalette.of(context).card,
              surfaceTintColor: Colors.transparent,
              shape: RoundedRectangleBorder(
                borderRadius: BorderRadius.circular(kRadius),
                side: const BorderSide(color: AppColors.line),
              ),
              child: ListTile(
                leading: const Icon(Icons.memory_rounded, size: 20),
                title: Text(
                  item.title.isEmpty ? item.key : item.title,
                  style: const TextStyle(fontSize: 13.5),
                ),
                subtitle: Text(
                  '${item.rows} 项',
                  style: const TextStyle(fontSize: 12),
                ),
                trailing: const Icon(Icons.chevron_right_rounded, size: 18),
                onTap: () => _openRecent(item),
              ),
            ),
        ],
      ],
    );
  }

  Widget _searchField() {
    final palette = ApplePalette.of(context);
    return TextField(
      key: const ValueKey('weld-search-field'),
      controller: _search,
      onChanged: _onQueryChanged,
      textInputAction: TextInputAction.search,
      style: const TextStyle(fontSize: 14),
      decoration: InputDecoration(
        isDense: true,
        hintText: '位号 / 型号 / 封装 / 值（104、4R7、100n）',
        prefixIcon: Icon(
          Icons.search_rounded,
          size: 18,
          color: palette.textSecondary,
        ),
        suffixIcon: _search.text.isEmpty
            ? null
            : IconButton(
                icon: const Icon(Icons.close_rounded, size: 16),
                onPressed: () {
                  _search.clear();
                  _onQueryChanged('');
                },
              ),
      ),
    );
  }

  /// 上半区：**只有 3D 画布**，贴边、无圆角、无标题栏；
  /// 左下角进度胶囊、右上角操作胶囊都浮在画面上。
  Widget _boardArea(WeldDesk desk) {
    final path = desk.htmlPath;
    final builder = widget.boardBuilder;
    final area = Stack(
      key: const ValueKey('weld-board-area'),
      fit: StackFit.expand,
      children: [
        ColoredBox(
          color: const Color(0xFF10151F),
          child: path == null
              ? const Center(
                  child: Text(
                    '没有 HTML 文件',
                    style: TextStyle(color: Colors.white38, fontSize: 12),
                  ),
                )
              : builder != null
              ? builder(context, path, _onBoardRowTapped)
              : WeldBoardView(
                  key: _boardKey,
                  htmlPath: path,
                  quality: _quality,
                  visible: _visible,
                  onRowTapped: _onBoardRowTapped,
                  onReady: () {
                    _boardReady = true;
                    _applyWeldedToBoard();
                    // 页面加载完成 / 3D 首帧：推荐组必须重新断言一次
                    _syncRecommendFocus(force: true);
                  },
                  onDegraded: () {
                    if (!mounted) return;
                    _snack('3D 未能加载，已切到简图');
                  },
                  onLocked: () {
                    if (!mounted) return;
                    _snack('视图已锁定，用顶面/底面切换');
                  },
                  onFocused: _onBoardFocused,
                ),
        ),
        Positioned(
          left: 8,
          bottom: 8,
          child: _BoardProgress(done: desk.done, total: desk.board?.total ?? 0),
        ),
        Positioned(top: 6, right: 6, child: _boardBar()),
        if (const bool.fromEnvironment('WELD_PERF'))
          Positioned(top: 6, left: 6, child: _perfProbe()),
        if (_highlightFailed)
          Positioned(
            top: 8,
            left: 8,
            child: _HighlightRetryChip(
              onTap: _assertRecommendHighlight,
            ),
          ),
      ],
    );
    // WebView 尺寸变了（旋转、分屏、信息区布局变化）页面会重新布局：
    // 等 300ms 稳定后断言一次高亮，别让选中态悄悄丢掉。
    return LayoutBuilder(
      builder: (context, constraints) {
        final size = Size(constraints.maxWidth, constraints.maxHeight);
        if (_boardSize != size) {
          _boardSize = size;
          _scheduleHighlightAssert(const Duration(milliseconds: 300));
        }
        return area;
      },
    );
  }


  /// 探针包专用：量 3 秒帧率并打日志（正式包不编译这段）。
  Widget _perfProbe() {
    return Material(
      color: const Color(0xB81C1C1E),
      borderRadius: BorderRadius.circular(999),
      child: InkWell(
        borderRadius: BorderRadius.circular(999),
        onTap: () async {
          final stats = await _boardKey.currentState?.measureFrames();
          debugPrint('[weld-frames] $stats');
          if (mounted) _snack('测帧：$stats');
        },
        child: const Padding(
          padding: EdgeInsets.symmetric(horizontal: 10, vertical: 6),
          child: Text(
            '测帧',
            style: TextStyle(color: Colors.white70, fontSize: 12),
          ),
        ),
      ),
    );
  }

  Widget _boardBar() {
    return Container(
      padding: const EdgeInsets.symmetric(horizontal: 2, vertical: 2),
      decoration: BoxDecoration(
        color: const Color(0xB81C1C1E), // rgba(28,28,30,0.72)
        borderRadius: BorderRadius.circular(999),
        boxShadow: const [
          BoxShadow(
            color: Color(0x33000000),
            blurRadius: 8,
            offset: Offset(0, 2),
          ),
        ],
      ),
      child: Row(
        mainAxisSize: MainAxisSize.min,
        children: [
          // 页面自己管 3D/简图：按钮被我们隐藏了，但 click 仍然有效
          _BoardButton(
            label: _mode3d ? '简图' : '3D',
            onTap: () => _switchMode(!_mode3d),
          ),
          _BoardButton(
            icon: Icons.screen_rotation_rounded,
            tooltip: switch (_orient) {
              _Orient.auto => '横屏显示',
              _Orient.landscape => '竖屏显示',
              _Orient.portrait => '自动旋转',
            },
            onTap: _cycleOrient,
          ),
          _BoardButton(
            icon: Icons.flip_to_front_rounded,
            tooltip: '顶面',
            onTap: () => _setBoardView('顶面'),
          ),
          _BoardButton(
            icon: Icons.flip_to_back_rounded,
            tooltip: '底面',
            onTap: () => _setBoardView('底面'),
          ),
          _BoardButton(
            icon: Icons.refresh_rounded,
            tooltip: '重新加载板图',
            onTap: () {
              _boardReady = false;
              _focusedToken = null;
              _mode3d = false;
              _boardKey.currentState?.reload();
            },
          ),
          _BoardButton(
            icon: _boardFull
                ? Icons.fullscreen_exit_rounded
                : Icons.fullscreen_rounded,
            tooltip: _boardFull ? '退出全屏' : '板图全屏',
            onTap: () => setState(() => _boardFull = !_boardFull),
          ),
        ],
      ),
    );
  }
}

/// 3D 左下角的小进度标记：`3/82` + 2px 进度条，纯显示。
class _BoardProgress extends StatelessWidget {
  const _BoardProgress({required this.done, required this.total});

  final int done;
  final int total;

  @override
  Widget build(BuildContext context) {
    final ratio = total <= 0 ? 0.0 : (done / total).clamp(0.0, 1.0);
    return Container(
      key: const ValueKey('weld-board-progress'),
      width: 64,
      height: 26,
      padding: const EdgeInsets.symmetric(horizontal: 7),
      decoration: BoxDecoration(
        color: const Color(0xB81C1C1E),
        borderRadius: BorderRadius.circular(999),
      ),
      child: Row(
        children: [
          Text(
            '$done/$total',
            style: const TextStyle(
              fontSize: 11,
              fontWeight: FontWeight.w600,
              color: Colors.white,
              fontFeatures: [FontFeature.tabularFigures()],
            ),
          ),
          const SizedBox(width: 5),
          Expanded(
            child: ClipRRect(
              borderRadius: BorderRadius.circular(1),
              child: SizedBox(
                height: 2,
                child: LinearProgressIndicator(
                  value: ratio,
                  backgroundColor: const Color(0x33FFFFFF),
                  valueColor: const AlwaysStoppedAnimation(Color(0xFF0A84FF)),
                ),
              ),
            ),
          ),
        ],
      ),
    );
  }
}

/// 推荐高亮重试后仍失败：浮在 3D 左上角的一行提示，点一下重新断言。
class _HighlightRetryChip extends StatelessWidget {
  const _HighlightRetryChip({required this.onTap});

  final VoidCallback onTap;

  @override
  Widget build(BuildContext context) {
    return Material(
      key: const ValueKey('weld-highlight-retry'),
      color: const Color(0xCC7A2E00),
      borderRadius: BorderRadius.circular(999),
      child: InkWell(
        borderRadius: BorderRadius.circular(999),
        onTap: onTap,
        child: const Padding(
          padding: EdgeInsets.symmetric(horizontal: 10, vertical: 6),
          child: Row(
            mainAxisSize: MainAxisSize.min,
            children: [
              Icon(Icons.error_outline_rounded, size: 14, color: Color(0xFFFFD7A8)),
              SizedBox(width: 5),
              Text(
                '高亮失败，点此重试',
                style: TextStyle(
                  fontSize: 12,
                  fontWeight: FontWeight.w600,
                  color: Color(0xFFFFD7A8),
                ),
              ),
            ],
          ),
        ),
      ),
    );
  }
}

/// 推荐卡片：标题=值、次行=规格、再一行位号、匹配库位列表、两个按钮。
class _RecommendCard extends StatelessWidget {
  const _RecommendCard({
    required this.item,
    required this.rank,
    required this.total,
    required this.done,
    required this.dense,
    required this.activeSlot,
    required this.qtyText,
    required this.stockHint,
    required this.onChoose,
    required this.onComplete,
    required this.onSkip,
    required this.onDetail,
    required this.onRestart,
    required this.onFindInStock,
  });

  /// null = 全都焊完了。
  final WeldRowMatch? item;
  final int rank;
  final int total;
  final int done;

  /// 横屏：内边距 10、字号/表格行更紧凑，第一屏尽量放下 4–5 行。
  final bool dense;
  final WeldSlot? activeSlot;
  final WeldQtyLine Function(WeldSlot slot) qtyText;

  /// 库存不够时卡片底部那行提示（照扣，不拦）。
  final String? stockHint;

  final void Function(WeldSlot slot) onChoose;
  final VoidCallback onComplete;
  final VoidCallback onSkip;
  final VoidCallback? onDetail;
  final VoidCallback onRestart;

  /// 没有匹配库位时的「去库存里找 ›」。
  final VoidCallback onFindInStock;

  @override
  Widget build(BuildContext context) {
    final palette = ApplePalette.of(context);
    final target = item;
    return Container(
      key: const ValueKey('weld-recommend-box'),
      padding: EdgeInsets.fromLTRB(
        dense ? 10 : 14,
        dense ? 10 : 12,
        dense ? 10 : 14,
        dense ? 10 : 10,
      ),
      decoration: BoxDecoration(
        color: palette.card,
        borderRadius: BorderRadius.circular(kRadius),
        border: Border.all(
          color: palette.separator,
          width: ApplePalette.hairline(context),
        ),
      ),
      child: target == null
          ? _allDone(context, palette)
          : _body(context, palette, target),
    );
  }

  Widget _allDone(BuildContext context, ApplePalette palette) {
    return Row(
      children: [
        Expanded(
          child: Text(
            '全部完成 🎉 共 $done 颗',
            maxLines: 1,
            overflow: TextOverflow.ellipsis,
            style: TextStyle(
              fontSize: 15,
              fontWeight: FontWeight.w600,
              color: palette.text,
            ),
          ),
        ),
        TextButton(
          onPressed: onRestart,
          style: TextButton.styleFrom(
            visualDensity: VisualDensity.compact,
            minimumSize: const Size(0, 30),
            padding: const EdgeInsets.symmetric(horizontal: 8),
            tapTargetSize: MaterialTapTargetSize.shrinkWrap,
          ),
          child: const Text('重新开始', style: TextStyle(fontSize: 13)),
        ),
      ],
    );
  }

  Widget _body(BuildContext context, ApplePalette palette, WeldRowMatch item) {
    final row = item.row;
    final slots = item.slots;
    return Column(
      crossAxisAlignment: CrossAxisAlignment.start,
      mainAxisSize: MainAxisSize.min,
      children: [
        // 卡片高度有界：标题 + 表格在卡内滚动，「完成 / 跳过」钉在卡底
        Flexible(
          child: SingleChildScrollView(
            key: const ValueKey('weld-recommend-scroll'),
            physics: const BouncingScrollPhysics(),
            child: Column(
              crossAxisAlignment: CrossAxisAlignment.start,
              mainAxisSize: MainAxisSize.min,
              children: [
                Row(
                  crossAxisAlignment: CrossAxisAlignment.end,
                  children: [
                    Flexible(
                      child: Text(
                        weldCardTitle(row),
                        maxLines: 1,
                        overflow: TextOverflow.ellipsis,
                        style: TextStyle(
                          fontSize: dense ? 18 : 20,
                          fontWeight: FontWeight.w700,
                          color: palette.text,
                        ),
                      ),
                    ),
                    const SizedBox(width: 8),
                    Padding(
                      padding: const EdgeInsets.only(bottom: 2),
                      child: Text(
                        '${row.need} 颗',
                        style: TextStyle(
                          fontSize: 12,
                          color: palette.textSecondary,
                        ),
                      ),
                    ),
                    const Spacer(),
                    Padding(
                      padding: const EdgeInsets.only(bottom: 3),
                      child: Text(
                        '$rank/$total',
                        style: TextStyle(
                          fontSize: 11,
                          color: palette.textTertiary,
                          fontFeatures: AppleText.tabular,
                        ),
                      ),
                    ),
                  ],
                ),
                // 规格（封装/耐压/精度）和位号都在表格/二级页里，一级卡片不重复
                SizedBox(height: dense ? 6 : 8),
                // 表格永远在：没有匹配库位时也要有「需求」行 + 未匹配说明
                _WeldTable(
                  item: item,
                  activeSlot: activeSlot,
                  qtyText: qtyText,
                  dense: dense,
                  onSelect: onChoose,
                ),
                if (stockHint != null)
                  Padding(
                    padding: const EdgeInsets.only(top: 6),
                    child: Text(
                      stockHint!,
                      key: const ValueKey('weld-stock-hint'),
                      style: TextStyle(fontSize: 12, color: palette.warning),
                    ),
                  ),
                if (slots.isEmpty)
                  Align(
                    alignment: Alignment.centerRight,
                    child: InkWell(
                      key: const ValueKey('weld-find-in-stock'),
                      onTap: onFindInStock,
                      borderRadius: BorderRadius.circular(6),
                      child: Padding(
                        padding: const EdgeInsets.only(
                          top: 6,
                          left: 8,
                          bottom: 2,
                        ),
                        child: Text(
                          '去库存里找 ›',
                          style: TextStyle(fontSize: 13, color: palette.accent),
                        ),
                      ),
                    ),
                  ),
              ],
            ),
          ),
        ),
        SizedBox(height: dense ? 8 : 10),
        Row(
          children: [
            Expanded(
              child: SizedBox(
                height: dense ? 40 : 44,
                child: FilledButton(
                  onPressed: onComplete,
                  style: FilledButton.styleFrom(
                    minimumSize: Size(0, dense ? 40 : 44),
                    padding: EdgeInsets.zero,
                    tapTargetSize: MaterialTapTargetSize.shrinkWrap,
                    textStyle: TextStyle(
                      fontSize: dense ? 14 : 15,
                      fontWeight: FontWeight.w600,
                    ),
                  ),
                  child: const Text('完成，下一个'),
                ),
              ),
            ),
            SizedBox(width: dense ? 8 : 10),
            SizedBox(
              width: dense ? 76 : 88,
              height: dense ? 40 : 44,
              child: OutlinedButton(
                onPressed: onSkip,
                style: OutlinedButton.styleFrom(
                  minimumSize: Size(0, dense ? 40 : 44),
                  padding: EdgeInsets.zero,
                  tapTargetSize: MaterialTapTargetSize.shrinkWrap,
                  textStyle: TextStyle(
                    fontSize: dense ? 14 : 15,
                    fontWeight: FontWeight.w600,
                  ),
                ),
                child: const Text('跳过'),
              ),
            ),
          ],
        ),
        if (onDetail != null)
          Align(
            alignment: Alignment.centerRight,
            child: InkWell(
              onTap: onDetail,
              borderRadius: BorderRadius.circular(6),
              child: Padding(
                padding: const EdgeInsets.only(top: 6, left: 8, bottom: 2),
                child: Text(
                  '查看详情 ›',
                  style: TextStyle(fontSize: 13, color: palette.accent),
                ),
              ),
            ),
          ),
      ],
    );
  }
}

/// 搜索结果的一行：`值 · N 颗` / 命中原因 · 封装 · 主库位 · 库存。
class _SearchRow extends StatelessWidget {
  const _SearchRow({
    super.key,
    required this.hit,
    required this.slot,
    required this.welded,
    required this.selected,
    required this.dense,
    required this.onTap,
  });

  /// 一行占的高度（含 6/8px 间距），滚动定位按它算。
  static const double extent = 62;

  final WeldSearchHit hit;
  final WeldSlot? slot;
  final bool welded;
  final bool selected;

  /// 横屏：行更矮、卡片间距 8dp（与竖屏同高，滚动定位不用另算）。
  final bool dense;
  final VoidCallback onTap;

  @override
  Widget build(BuildContext context) {
    final palette = ApplePalette.of(context);
    final row = hit.item.row;
    final where = slot == null
        ? '无库位'
        : '${slot!.locationText} · 库存 ${formatQty(slot!.qty)}';
    final detail = [
      if (hit.detail.isNotEmpty) hit.detail,
      if (row.footprint.isNotEmpty) row.footprint,
      where,
    ].join(' · ');
    return Container(
      margin: EdgeInsets.only(bottom: dense ? 8 : 6),
      height: dense ? 54 : extent - 6,
      decoration: BoxDecoration(
        color: selected ? palette.accent.withValues(alpha: 0.10) : palette.card,
        borderRadius: BorderRadius.circular(kRadius),
        border: Border.all(
          color: selected
              ? palette.accent.withValues(alpha: 0.35)
              : palette.separator,
          width: ApplePalette.hairline(context),
        ),
      ),
      child: Material(
        color: Colors.transparent,
        borderRadius: BorderRadius.circular(kRadius),
        child: InkWell(
          onTap: onTap,
          borderRadius: BorderRadius.circular(kRadius),
          child: Row(
            children: [
              // 选中：左侧蓝条
              Container(
                width: 3,
                height: 32,
                decoration: BoxDecoration(
                  color: selected ? palette.accent : Colors.transparent,
                  borderRadius: BorderRadius.circular(2),
                ),
              ),
              const SizedBox(width: 8),
              Expanded(
                child: Column(
                  mainAxisAlignment: MainAxisAlignment.center,
                  crossAxisAlignment: CrossAxisAlignment.start,
                  children: [
                    Row(
                      children: [
                        Flexible(
                          child: Text(
                            weldCardTitle(row),
                            maxLines: 1,
                            overflow: TextOverflow.ellipsis,
                            style: TextStyle(
                              fontSize: 15,
                              fontWeight: FontWeight.w600,
                              color: welded
                                  ? palette.textSecondary
                                  : palette.text,
                            ),
                          ),
                        ),
                        const SizedBox(width: 6),
                        Text(
                          '${row.need} 颗',
                          style: TextStyle(
                            fontSize: 11.5,
                            color: palette.textSecondary,
                          ),
                        ),
                        if (welded) ...[
                          const SizedBox(width: 6),
                          TagChip(
                            '已焊',
                            color: palette.success,
                            background: palette.success.withValues(alpha: 0.14),
                          ),
                        ],
                      ],
                    ),
                    const SizedBox(height: 2),
                    Text(
                      detail,
                      maxLines: 1,
                      overflow: TextOverflow.ellipsis,
                      style: TextStyle(
                        fontSize: 11.5,
                        color: palette.textSecondary,
                      ),
                    ),
                  ],
                ),
              ),
              const SizedBox(width: 4),
              if (welded)
                Icon(Icons.check_rounded, size: 15, color: palette.success),
              Icon(
                Icons.chevron_right_rounded,
                size: 16,
                color: palette.textTertiary,
              ),
              const SizedBox(width: 6),
            ],
          ),
        ),
      ),
    );
  }
}

class _BoardButton extends StatelessWidget {
  const _BoardButton({
    this.label,
    this.icon,
    this.tooltip,
    required this.onTap,
  });

  final String? label;
  final IconData? icon;
  final String? tooltip;
  final VoidCallback onTap;

  @override
  Widget build(BuildContext context) {
    // 浮在 3D 右上角的胶囊里：底色由胶囊给，这里只放白图标 / 白字
    final button = InkWell(
      onTap: onTap,
      borderRadius: BorderRadius.circular(16),
      child: Container(
        constraints: const BoxConstraints(minWidth: 30, minHeight: 30),
        padding: const EdgeInsets.symmetric(horizontal: 6, vertical: 5),
        alignment: Alignment.center,
        child: icon != null
            ? Icon(icon, size: 17, color: Colors.white)
            : Text(
                label ?? '',
                style: const TextStyle(
                  fontSize: 12,
                  fontWeight: FontWeight.w600,
                  color: Colors.white,
                ),
              ),
      ),
    );
    if (tooltip == null) return button;
    return Tooltip(message: tooltip!, child: button);
  }
}

/// 二级详情：`‹ 返回` + 值 + `N 颗` + 规格 / 位号 + 6 列表格 + 底部固定按钮。
///
/// 分段控件在它上面，两级位置不变；二级只是把内容区换掉（右进右出）。
class _WeldDetailPane extends StatelessWidget {
  const _WeldDetailPane({
    super.key,
    required this.item,
    required this.activeSlot,
    required this.done,
    required this.skipped,
    required this.qtyText,
    required this.onBack,
    required this.onChoose,
    required this.onPrimary,
    required this.onOpenMap,
    this.dense = false,
  });

  final WeldRowMatch item;
  final WeldSlot? activeSlot;
  final bool done;
  final bool skipped;
  final WeldQtyLine Function(WeldSlot slot) qtyText;
  final VoidCallback onBack;
  final void Function(WeldSlot slot) onChoose;
  final VoidCallback onPrimary;
  final void Function(WeldSlot slot) onOpenMap;

  /// 横屏：横向留白 8、表格行更矮。
  final bool dense;

  @override
  Widget build(BuildContext context) {
    final palette = ApplePalette.of(context);
    final row = item.row;
    return Column(
      key: const ValueKey('weld-detail-pane'),
      crossAxisAlignment: CrossAxisAlignment.stretch,
      children: [
        SizedBox(
          height: 44,
          child: Row(
            children: [
              InkWell(
                onTap: onBack,
                borderRadius: BorderRadius.circular(8),
                child: Padding(
                  padding: const EdgeInsets.symmetric(horizontal: 10),
                  child: Row(
                    mainAxisSize: MainAxisSize.min,
                    children: [
                      Icon(
                        Icons.chevron_left_rounded,
                        size: 20,
                        color: palette.accent,
                      ),
                      Text(
                        '返回',
                        style: TextStyle(fontSize: 15, color: palette.accent),
                      ),
                    ],
                  ),
                ),
              ),
            ],
          ),
        ),
        Padding(
          padding: EdgeInsets.symmetric(horizontal: dense ? 8 : 16),
          child: Row(
            crossAxisAlignment: CrossAxisAlignment.end,
            children: [
              Flexible(
                child: Text(
                  weldCardTitle(row),
                  maxLines: 1,
                  overflow: TextOverflow.ellipsis,
                  style: TextStyle(
                    fontSize: dense ? 18 : 20,
                    fontWeight: FontWeight.w700,
                    color: palette.text,
                  ),
                ),
              ),
              const SizedBox(width: 8),
              Padding(
                padding: const EdgeInsets.only(bottom: 2),
                child: Text(
                  '${row.need} 颗',
                  style: TextStyle(fontSize: 12, color: palette.textSecondary),
                ),
              ),
              const Spacer(),
              if (done)
                TagChip(
                  '已焊',
                  color: palette.success,
                  background: palette.success.withValues(alpha: 0.14),
                )
              else if (skipped)
                TagChip(
                  '已跳过',
                  color: palette.textSecondary,
                  background: palette.fill,
                ),
            ],
          ),
        ),
        // 规格行去掉（表格里都有）；位号保留，整组全列出来、允许换行
        Padding(
          padding: EdgeInsets.fromLTRB(dense ? 8 : 16, 4, dense ? 8 : 16, 0),
          child: Text(
            row.refs.isEmpty ? '（无位号）' : row.refs.join(' '),
            style: TextStyle(
              fontSize: 12,
              height: 1.5,
              color: palette.textSecondary,
            ),
          ),
        ),
        const SizedBox(height: 8),

        Expanded(
          child: SingleChildScrollView(
            padding: const EdgeInsets.only(bottom: 8),
            physics: const BouncingScrollPhysics(),
            child: Padding(
              padding: EdgeInsets.symmetric(horizontal: dense ? 8 : 12),
              child: _WeldTable(
                item: item,
                activeSlot: activeSlot,
                qtyText: qtyText,
                dense: dense,
                onSelect: (slot) {
                  onChoose(slot);
                  onOpenMap(slot);
                },
              ),
            ),
          ),
        ),
        _actions(context, palette, row),
      ],
    );
  }

  Widget _actions(BuildContext context, ApplePalette palette, WeldBomRow row) {
    final label = done
        ? '取消已焊并恢复库存'
        : skipped
        ? '完成这组'
        : '扣 ${row.need} 个并标记这组已焊';
    return Container(
      padding: const EdgeInsets.fromLTRB(12, 8, 12, 8),
      decoration: BoxDecoration(
        color: palette.card,
        border: Border(
          top: BorderSide(
            color: palette.separator,
            width: ApplePalette.hairline(context),
          ),
        ),
      ),
      child: Row(
        children: [
          Expanded(
            child: SizedBox(
              height: 44,
              child: FilledButton(
                onPressed: onPrimary,
                style: FilledButton.styleFrom(
                  minimumSize: const Size(0, 44),
                  padding: EdgeInsets.zero,
                  backgroundColor: done ? palette.danger : null,
                  tapTargetSize: MaterialTapTargetSize.shrinkWrap,
                  textStyle: const TextStyle(
                    fontSize: 15,
                    fontWeight: FontWeight.w600,
                  ),
                ),
                child: Text(label),
              ),
            ),
          ),
          const SizedBox(width: 10),
          SizedBox(
            width: 80,
            height: 44,
            child: OutlinedButton(
              onPressed: onBack,
              style: OutlinedButton.styleFrom(
                minimumSize: const Size(0, 44),
                padding: EdgeInsets.zero,
                tapTargetSize: MaterialTapTargetSize.shrinkWrap,
                textStyle: const TextStyle(
                  fontSize: 15,
                  fontWeight: FontWeight.w600,
                ),
              ),
              child: const Text('取消'),
            ),
          ),
        ],
      ),
    );
  }
}

/// 库存列的一行文案：主文案 + 可选灰字（库存为负时「已欠 N」）。
typedef WeldQtyLine = ({String text, String? sub});

/// 6 列表格：`库位 | 值 | 耐压 | 封装 | 精度 | 库存`（第二列按分类换名）。
///
/// 推荐卡和二级详情用的是同一张表：
/// - 第一行永远是「需求」，库存列写这一组的颗数；
/// - 没有匹配库位时，紧跟一行灰字「未匹配 · 库里没有这颗」；
/// - 窄屏靠横向滚动，列一个都不会消失。
///
/// 和「需求」对不上的单元格标橙：值（归一化比较）、封装（别名比较）、
/// 精度（两边都写了才比）、库存（不够这一组用量）。
class _WeldTable extends StatelessWidget {
  const _WeldTable({
    required this.item,
    required this.activeSlot,
    required this.onSelect,
    required this.qtyText,
    this.dense = false,
  });

  final WeldRowMatch item;
  final WeldSlot? activeSlot;
  final void Function(WeldSlot slot) onSelect;

  /// 横屏卡片：行更矮（34/40 → 竖屏 40/46），字号小 0.5。
  final bool dense;

  /// 库存列文案：`12` / `12 → -3`（扣过的库位），可带一行灰字「已欠 3」。
  final WeldQtyLine Function(WeldSlot slot) qtyText;

  // 6 列摊在 412dp 屏上（卡片内宽约 352）：349 刚好不横向滚，窄屏照样能滚
  static const List<double> _widths = [84, 60, 44, 58, 42, 58];

  static double get width {
    // 6 列 + 左侧 3px 选中蓝条
    var total = 3.0;
    for (final width in _widths) {
      total += width;
    }
    return total;
  }

  @override
  Widget build(BuildContext context) {
    final row = item.row;
    final demandTolerance = weldTolerance(row.value, row.model);
    final headers = ['库位', weldValueColumn(row), '耐压', '封装', '精度', '库存'];
    final demand = [
      '需求',
      row.value.isEmpty ? '—' : row.value,
      '—',
      row.footprint.isEmpty ? '—' : row.footprint,
      demandTolerance.isEmpty ? '—' : demandTolerance,
      '${row.need}',
    ];
    return SingleChildScrollView(
      scrollDirection: Axis.horizontal,
      child: SizedBox(
        width: width,
        child: Column(
          children: [
            _row(
              context,
              headers,
              const [false, false, false, false, false, false],
              rowKey: '表头',
              header: true,
            ),
            _row(
              context,
              demand,
              const [false, false, false, false, false, false],
              rowKey: '需求',
              demand: true,
            ),
            if (item.slots.isEmpty)
              _emptyRow(context)
            else
              for (final slot in item.slots)
                _row(
                  context,
                  _texts(slot, demandTolerance),
                  _warns(slot, demandTolerance),
                  rowKey: slot.label,
                  sub: qtyText(slot).sub,
                  selected: _isActive(slot),
                  onTap: () => onSelect(slot),
                ),
          ],
        ),
      ),
    );
  }

  /// 没有匹配库位：一行灰字，不占库存列。
  Widget _emptyRow(BuildContext context) {
    final palette = ApplePalette.of(context);
    return Container(
      key: const ValueKey('weld-table-empty'),
      height: dense ? 30 : 36,
      decoration: BoxDecoration(
        border: Border(
          bottom: BorderSide(
            color: palette.separator,
            width: ApplePalette.hairline(context),
          ),
        ),
      ),
      padding: const EdgeInsets.only(left: 9),
      alignment: Alignment.centerLeft,
      child: Text(
        '未匹配 · 库里没有这颗',
        style: TextStyle(fontSize: 11.5, color: palette.textSecondary),
      ),
    );
  }

  List<String> _texts(WeldSlot slot, String demandTolerance) {
    final tolerance = weldTolerance(slot.pn, slot.note);
    return [
      slot.locationText,
      slot.pn.isEmpty ? '—' : slot.pn,
      slot.voltage.isEmpty ? '—' : slot.voltage,
      slot.spec.isEmpty ? '—' : slot.spec,
      tolerance.isEmpty ? '—' : tolerance,
      qtyText(slot).text,
    ];
  }

  List<bool> _warns(WeldSlot slot, String demandTolerance) {
    final row = item.row;
    final tolerance = weldTolerance(slot.pn, slot.note);
    return [
      false,
      !weldValuesEqual(row.value, slot.pn),
      false, // BOM 没有耐压，没法判
      !weldPackagesEqual(row.footprint, slot.spec),
      demandTolerance.isNotEmpty &&
          tolerance.isNotEmpty &&
          demandTolerance != tolerance,
      slot.qty != null && slot.qty! < row.need,
    ];
  }

  bool _isActive(WeldSlot slot) {
    final active = activeSlot;
    if (active == null) return false;
    return slot.boxUid == active.boxUid &&
        slot.row == active.row &&
        slot.col == active.col;
  }

  Widget _row(
    BuildContext context,
    List<String> texts,
    List<bool> warns, {
    String? rowKey,
    String? sub,
    bool header = false,
    bool demand = false,
    bool selected = false,
    VoidCallback? onTap,
  }) {
    final palette = ApplePalette.of(context);
    // 库存列要写「12 → -3」两行（+灰字「已欠 3」），行高跟着抬一点
    final height = sub == null
        ? (dense ? 34.0 : 40.0)
        : (dense ? 40.0 : 46.0);
    final cells = Row(
      children: [
        for (var i = 0; i < texts.length; i++)
          SizedBox(
            width: _widths[i],
            height: height,
            child: Padding(
              padding: EdgeInsets.symmetric(
                horizontal: 6,
                vertical: sub == null ? (dense ? 6 : 10) : (dense ? 3 : 5),
              ),
              child: i == texts.length - 1 && sub != null
                  ? Column(
                      crossAxisAlignment: CrossAxisAlignment.start,
                      mainAxisAlignment: MainAxisAlignment.center,
                      mainAxisSize: MainAxisSize.min,
                      children: [
                        Text(
                          texts[i],
                          maxLines: 1,
                          overflow: TextOverflow.ellipsis,
                          style: TextStyle(
                            fontSize: 11.5,
                            fontWeight: FontWeight.w600,
                            color: palette.warning,
                          ),
                        ),
                        Text(
                          sub,
                          maxLines: 1,
                          overflow: TextOverflow.ellipsis,
                          style: TextStyle(
                            fontSize: 8.5,
                            height: 1.2,
                            color: palette.textSecondary,
                          ),
                        ),
                      ],
                    )
                  : Text(
                      texts[i],
                      maxLines: 1,
                      overflow: TextOverflow.ellipsis,
                      style: TextStyle(
                        fontSize: header
                            ? (dense ? 10.0 : 10.5)
                            : (dense ? 11.0 : 11.5),
                        fontWeight: header || demand || selected
                            ? FontWeight.w600
                            : FontWeight.w400,
                        color: warns[i]
                            ? palette.warning
                            : header
                            ? palette.textSecondary
                            : palette.text,
                      ),
                    ),
            ),
          ),
      ],
    );
    final body = Container(
      key: rowKey == null ? null : ValueKey('weld-table-row-$rowKey'),
      decoration: BoxDecoration(
        color: header
            ? palette.fill
            : demand
            ? palette.accent.withValues(alpha: 0.06)
            : selected
            ? palette.accent.withValues(alpha: 0.10)
            : null,
        border: Border(
          bottom: BorderSide(
            color: palette.separator,
            width: ApplePalette.hairline(context),
          ),
        ),
      ),
      child: Row(
        children: [
          // 选中行：左侧蓝条
          Container(
            key: selected ? const ValueKey('weld-table-bar') : null,
            width: 3,
            height: height,
            color: selected ? palette.accent : Colors.transparent,
          ),
          cells,
        ],
      ),
    );
    if (onTap == null) return body;
    return InkWell(onTap: onTap, child: body);
  }
}

/// 库位图浮层：按盒子行列等比缩放，目标格高亮，不溢出不变形。
class _SlotMapDialog extends StatefulWidget {
  const _SlotMapDialog({required this.slot, required this.loadBox});

  final WeldSlot slot;
  final Future<BoxSummary?> Function() loadBox;

  @override
  State<_SlotMapDialog> createState() => _SlotMapDialogState();
}

class _SlotMapDialogState extends State<_SlotMapDialog> {
  late final Future<BoxSummary?> _box = widget.loadBox();

  @override
  Widget build(BuildContext context) => FutureBuilder<BoxSummary?>(
    future: _box,
    builder: (context, snapshot) => _body(context, snapshot.data),
  );

  Widget _body(BuildContext context, BoxSummary? box) {
    final slot = widget.slot;
    final palette = ApplePalette.of(context);
    final screen = MediaQuery.sizeOf(context);
    final cols = (box?.cols ?? 0) <= 0 ? 6 : box!.cols;
    final rows = (box?.rows ?? 0) <= 0 ? 4 : box!.rows;
    // 浮层外框 ≤ 屏宽 - 32；网格再让出内边距 24、标题/说明 80，
    // 于是整个浮层高度也在屏高 35% 以内。格子保持正方形（等比、不变形）。
    final maxWidth = screen.width - 32 - 24;
    final maxHeight = screen.height * 0.35 - 80;
    var cell = maxWidth / cols;
    if (rows * cell > maxHeight) cell = maxHeight / rows;
    if (cell <= 0) cell = 1;

    return Dialog(
      backgroundColor: palette.card,
      insetPadding: const EdgeInsets.symmetric(horizontal: 16),
      shape: RoundedRectangleBorder(borderRadius: BorderRadius.circular(14)),
      child: ConstrainedBox(
        key: const ValueKey('weld-slot-map'),
        constraints: BoxConstraints(maxWidth: screen.width - 32),
        child: Padding(
          padding: const EdgeInsets.fromLTRB(12, 12, 12, 10),
          child: Column(
            mainAxisSize: MainAxisSize.min,
            children: [
              Text(
                slot.locationText,
                maxLines: 1,
                overflow: TextOverflow.ellipsis,
                style: TextStyle(
                  fontSize: 13,
                  fontWeight: FontWeight.w600,
                  color: palette.text,
                ),
              ),
              const SizedBox(height: 8),
              SizedBox(
                width: cell * cols,
                height: cell * rows,
                child: CustomPaint(
                  painter: _BoxMapPainter(
                    rows: rows,
                    cols: cols,
                    row: slot.row,
                    col: slot.col,
                    label: slot.label,
                    fill: palette.isDark
                        ? palette.cardElevated
                        : palette.background,
                    line: palette.separator,
                    accent: palette.accent,
                  ),
                ),
              ),
              const SizedBox(height: 6),
              Text(
                '$rows 行 × $cols 列 · ${slot.pn}',
                maxLines: 1,
                overflow: TextOverflow.ellipsis,
                style: TextStyle(fontSize: 11, color: palette.textSecondary),
              ),
            ],
          ),
        ),
      ),
    );
  }
}

class _BoxMapPainter extends CustomPainter {
  _BoxMapPainter({
    required this.rows,
    required this.cols,
    required this.row,
    required this.col,
    required this.label,
    required this.fill,
    required this.line,
    required this.accent,
  });

  final int rows;
  final int cols;
  final int row;
  final int col;
  final String label;
  final Color fill;
  final Color line;
  final Color accent;

  @override
  void paint(Canvas canvas, Size size) {
    final safeRows = rows <= 0 ? 4 : rows;
    final safeCols = cols <= 0 ? 6 : cols;
    const gap = 1.5;
    final w = (size.width - gap * (safeCols - 1)) / safeCols;
    final h = (size.height - gap * (safeRows - 1)) / safeRows;
    final fillPaint = Paint()..style = PaintingStyle.fill;
    final stroke = Paint()
      ..style = PaintingStyle.stroke
      ..strokeWidth = 1;
    for (var r = 0; r < safeRows; r++) {
      for (var c = 0; c < safeCols; c++) {
        final rect = Rect.fromLTWH(c * (w + gap), r * (h + gap), w, h);
        final target = r == row && c == col;
        fillPaint.color = target ? accent.withValues(alpha: 0.20) : fill;
        canvas.drawRect(rect, fillPaint);
        stroke.color = target ? accent : line;
        stroke.strokeWidth = target ? 2 : 1;
        canvas.drawRect(rect, stroke);
        if (target && label.isNotEmpty && w > 16 && h > 12) {
          final painter = TextPainter(
            text: TextSpan(
              text: label,
              style: TextStyle(
                fontSize: 10,
                fontWeight: FontWeight.w700,
                color: accent,
              ),
            ),
            textDirection: TextDirection.ltr,
          )..layout(maxWidth: rect.width - 2);
          painter.paint(
            canvas,
            rect.center - Offset(painter.width / 2, painter.height / 2),
          );
        }
      }
    }
  }

  @override
  bool shouldRepaint(_BoxMapPainter old) =>
      old.rows != rows ||
      old.cols != cols ||
      old.row != row ||
      old.col != col ||
      old.label != label ||
      old.fill != fill ||
      old.accent != accent;
}

/// 屏幕方向三态（只有焊接页有按钮，其它页面一律跟随系统）。
enum _Orient { auto, landscape, portrait }
