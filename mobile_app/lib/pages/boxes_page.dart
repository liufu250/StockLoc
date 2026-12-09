import 'package:cached_network_image/cached_network_image.dart';
import 'package:flutter/material.dart';

import '../data/sync_engine.dart';
import '../models.dart';
import '../session.dart';
import '../theme.dart';
import '../widgets.dart';
import 'box_grid_page.dart';

/// 盒子列表：读本地库；下拉刷新去电脑拉增量。照片不缓存，离线显示占位。
class BoxesPage extends StatefulWidget {
  const BoxesPage({super.key});

  @override
  State<BoxesPage> createState() => _BoxesPageState();
}

class _BoxesPageState extends State<BoxesPage> {
  List<BoxSummary> _boxes = const [];
  bool _loading = true;
  String? _error;

  AppState? _app;
  bool _started = false;
  int _seenVersion = -1;

  @override
  void didChangeDependencies() {
    super.didChangeDependencies();
    if (_started) return;
    _started = true;
    _app = AppScope.read(context);
    _app!.addListener(_onAppChanged);
    _load();
  }

  void _onAppChanged() {
    final version = _app!.dataVersion;
    if (version == _seenVersion) return;
    _seenVersion = version;
    _load();
  }

  @override
  void dispose() {
    _app?.removeListener(_onAppChanged);
    super.dispose();
  }

  Future<void> _load() async {
    final db = _app?.database;
    if (db == null) {
      setState(() {
        _loading = false;
        _error = '本地数据还没准备好。';
      });
      return;
    }
    setState(() {
      _loading = _boxes.isEmpty;
      _error = null;
    });
    try {
      final boxes = await db.boxes();
      if (!mounted) return;
      setState(() {
        _boxes = boxes;
        _loading = false;
      });
    } catch (error) {
      if (!mounted) return;
      setState(() {
        _loading = false;
        _error = '读本地库失败：$error';
      });
    }
  }

  Future<void> _refresh() async {
    await _app!.syncNow();
    await _load();
  }

  @override
  Widget build(BuildContext context) {
    return Column(
      children: [
        SizedBox(
          height: 2,
          child: _loading
              ? LinearProgressIndicator(
                  minHeight: 2,
                  color: AppColors.accent,
                  backgroundColor: Colors.transparent,
                )
              : null,
        ),
        if (_error != null) ErrorBar(message: _error!, onRetry: _load),
        Expanded(
          child: RefreshIndicator(
            color: AppColors.accent,
            onRefresh: _refresh,
            child: _boxes.isEmpty
                ? ListView(
                    physics: const AlwaysScrollableScrollPhysics(),
                    children: [
                      if (!_loading && _error == null)
                        const EmptyHint(
                          icon: Icons.grid_view_rounded,
                          text: '本地还没有盒子。\n连上电脑下拉刷新一次，会把全部盒子存到手机。',
                        ),
                    ],
                  )
                : ListView.builder(
                    physics: const AlwaysScrollableScrollPhysics(),
                    padding: const EdgeInsets.fromLTRB(14, 6, 14, 16),
                    itemCount: _boxes.length,
                    itemBuilder: (context, index) {
                      final box = _boxes[index];
                      return _BoxCard(
                        box: box,
                        app: _app!,
                        onTap: () => Navigator.of(context).push(
                          MaterialPageRoute<void>(
                            builder: (_) => BoxGridPage(box: box),
                          ),
                        ),
                      );
                    },
                  ),
          ),
        ),
      ],
    );
  }
}

class _BoxCard extends StatelessWidget {
  const _BoxCard({required this.box, required this.app, required this.onTap});

  final BoxSummary box;
  final AppState app;
  final VoidCallback onTap;

  @override
  Widget build(BuildContext context) {
    final api = app.api;
    final online = app.sync?.phase == SyncPhase.online && api != null;
    // 照片本期不缓存：在线才按需取缩略图，离线直接占位。
    final url = online
        ? api.url(box.thumbUrl, {'w': '320', 'v': box.boxRev})
        : '';
    return Padding(
      padding: const EdgeInsets.only(bottom: 8),
      child: Material(
        color: AppColors.card,
        borderRadius: BorderRadius.circular(kRadius),
        child: InkWell(
          onTap: onTap,
          borderRadius: BorderRadius.circular(kRadius),
          child: Container(
            padding: const EdgeInsets.all(10),
            decoration: BoxDecoration(
              borderRadius: BorderRadius.circular(kRadius),
              border: Border.all(color: AppColors.line),
            ),
            child: Row(
              children: [
                ClipRRect(
                  borderRadius: BorderRadius.circular(kRadiusSmall),
                  child: Container(
                    width: 68,
                    height: 62,
                    color: AppColors.empty,
                    child: url.isEmpty
                        ? Icon(
                            Icons.grid_view_rounded,
                            size: 22,
                            color: AppColors.placeholder,
                          )
                        : CachedNetworkImage(
                            imageUrl: url,
                            httpHeaders: {
                              'Authorization':
                                  'Bearer ${app.session?.token ?? ''}',
                            },
                            fit: BoxFit.contain,
                            placeholder: (_, _) => const Center(
                              child: SizedBox(
                                width: 14,
                                height: 14,
                                child: CircularProgressIndicator(
                                  strokeWidth: 1.6,
                                ),
                              ),
                            ),
                            errorWidget: (_, _, _) => Icon(
                              Icons.grid_view_rounded,
                              size: 22,
                              color: AppColors.placeholder,
                            ),
                          ),
                  ),
                ),
                const SizedBox(width: 12),
                Expanded(
                  child: Column(
                    crossAxisAlignment: CrossAxisAlignment.start,
                    children: [
                      Text(
                        box.name,
                        maxLines: 1,
                        overflow: TextOverflow.ellipsis,
                        style: TextStyle(
                          fontSize: 15,
                          fontWeight: FontWeight.w700,
                          color: AppColors.text,
                        ),
                      ),
                      const SizedBox(height: 4),
                      Text(
                        '已放 ${box.filled} / ${box.cells} 格'
                        '${box.note.isEmpty ? '' : ' · ${box.note}'}',
                        maxLines: 1,
                        overflow: TextOverflow.ellipsis,
                        style: TextStyle(fontSize: 12, color: AppColors.muted),
                      ),
                      const SizedBox(height: 6),
                      Wrap(
                        spacing: 6,
                        children: [
                          TagChip('${box.rows}×${box.cols}'),
                          TagChip(box.storageType),
                          if (box.blocks > 1)
                            TagChip(
                              '${box.blocks} 区',
                              color: AppColors.muted,
                              background: AppColors.lineSoft,
                            ),
                        ],
                      ),
                    ],
                  ),
                ),
                Icon(
                  Icons.chevron_right_rounded,
                  size: 20,
                  color: AppColors.placeholder,
                ),
              ],
            ),
          ),
        ),
      ),
    );
  }
}
