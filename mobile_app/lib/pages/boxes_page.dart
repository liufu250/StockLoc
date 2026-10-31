import 'package:cached_network_image/cached_network_image.dart';
import 'package:flutter/material.dart';

import '../api.dart';
import '../models.dart';
import '../session.dart';
import '../theme.dart';
import '../widgets.dart';
import 'box_grid_page.dart';

/// 盒子列表：`GET /api/boxes`（契约 §3.4）。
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

  @override
  void didChangeDependencies() {
    super.didChangeDependencies();
    if (_started) return;
    _started = true;
    _app = AppScope.read(context);
    _load();
  }

  Future<void> _load() async {
    final api = _app?.api;
    if (api == null) return;
    setState(() {
      _loading = _boxes.isEmpty;
      _error = null;
    });
    try {
      final result = await api.boxes();
      if (!mounted) return;
      setState(() {
        _boxes = result.boxes;
        _loading = false;
      });
    } on ApiException catch (e) {
      if (!mounted) return;
      setState(() {
        _loading = false;
        _error = friendlyError(e);
      });
    }
  }

  @override
  Widget build(BuildContext context) {
    return Column(
      children: [
        SizedBox(
          height: 2,
          child: _loading
              ? const LinearProgressIndicator(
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
            onRefresh: _load,
            child: _boxes.isEmpty
                ? ListView(
                    physics: const AlwaysScrollableScrollPhysics(),
                    children: [
                      if (!_loading && _error == null)
                        const EmptyHint(
                          icon: Icons.grid_view_rounded,
                          text: '电脑上还没有盒子。\n盒子和格位在电脑端建立，这里只显示。',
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
    final api = app.api!;
    // thumb_url 可能自带查询串；再补 w 与 v=box_rev（契约 §3.7：box_rev 变了 URL 就变）
    final url = api.url(box.thumbUrl, {'w': '320', 'v': box.boxRev});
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
                    child: CachedNetworkImage(
                      imageUrl: url,
                      httpHeaders: {'Authorization': 'Bearer ${app.session!.token}'},
                      fit: BoxFit.contain,
                      placeholder: (_, _) => const Center(
                        child: SizedBox(
                          width: 14,
                          height: 14,
                          child: CircularProgressIndicator(strokeWidth: 1.6),
                        ),
                      ),
                      errorWidget: (_, _, _) => const Icon(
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
                        style: const TextStyle(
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
                        style: const TextStyle(
                            fontSize: 12, color: AppColors.muted),
                      ),
                      const SizedBox(height: 6),
                      Wrap(
                        spacing: 6,
                        children: [
                          TagChip('${box.rows}×${box.cols}'),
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
                const Icon(Icons.chevron_right_rounded,
                    size: 20, color: AppColors.placeholder),
              ],
            ),
          ),
        ),
      ),
    );
  }
}
