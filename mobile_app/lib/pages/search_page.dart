import 'dart:async';

import 'package:flutter/material.dart';

import '../api.dart';
import '../models.dart';
import '../session.dart';
import '../theme.dart';
import '../widgets.dart';
import 'slot_page.dart';

/// 首页搜索：`GET /api/inventory/search`（契约 §3.3）。
class SearchPage extends StatefulWidget {
  const SearchPage({super.key});

  @override
  State<SearchPage> createState() => _SearchPageState();
}

class _SearchPageState extends State<SearchPage> {
  final _ctrl = TextEditingController();
  Timer? _debounce;

  List<SearchItem> _items = const [];
  bool _loading = true;
  bool _loadingMore = false;
  String? _error;
  String? _cursor;
  bool _hasMore = false;
  int _total = 0;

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

  @override
  void dispose() {
    _debounce?.cancel();
    _ctrl.dispose();
    super.dispose();
  }

  void _onQueryChanged(String value) {
    _debounce?.cancel();
    _debounce = Timer(const Duration(milliseconds: 350), _load);
  }

  Future<void> _load({bool more = false}) async {
    final api = _app?.api;
    if (api == null) return;
    if (more && (_cursor == null || !_hasMore || _loadingMore)) return;
    setState(() {
      if (more) {
        _loadingMore = true;
      } else {
        _loading = _items.isEmpty;
      }
      _error = null;
    });
    try {
      final result = await api.search(
        q: _ctrl.text.trim(),
        cursor: more ? _cursor : null,
      );
      if (!mounted) return;
      setState(() {
        if (more) {
          // 偏移游标翻页期间数据可能变化，按 (box_uid,row,col) 去重（契约 §1.6）
          final seen = {
            for (final item in _items) '${item.boxUid}/${item.row}/${item.col}',
          };
          _items = [
            ..._items,
            ...result.items.where(
              (item) => seen.add('${item.boxUid}/${item.row}/${item.col}'),
            ),
          ];
        } else {
          _items = result.items;
        }
        _cursor = result.cursor;
        _hasMore = result.hasMore;
        _total = result.totalEstimate;
        _loading = false;
        _loadingMore = false;
      });
    } on ApiException catch (e) {
      if (!mounted) return;
      setState(() {
        _loading = false;
        _loadingMore = false;
        _error = friendlyError(e);
      });
    }
  }

  void _openSlot(SearchItem item) {
    Navigator.of(context).push(
      MaterialPageRoute<void>(
        builder: (_) => SlotPage(
          boxUid: item.boxUid,
          row: item.row,
          col: item.col,
          boxName: item.boxName,
          label: item.label,
        ),
      ),
    );
  }

  @override
  Widget build(BuildContext context) {
    return Column(
      children: [
        Padding(
          padding: const EdgeInsets.fromLTRB(14, 2, 14, 8),
          child: TextField(
            controller: _ctrl,
            textInputAction: TextInputAction.search,
            onChanged: _onQueryChanged,
            onSubmitted: (_) {
              _debounce?.cancel();
              _load();
            },
            style: const TextStyle(fontSize: 14),
            decoration: InputDecoration(
              hintText: '料号 / 名称 / 盒子 / 格位（如 1-7）',
              prefixIcon: const Icon(Icons.search_rounded,
                  size: 20, color: AppColors.muted),
              suffixIcon: ValueListenableBuilder<TextEditingValue>(
                valueListenable: _ctrl,
                builder: (context, value, _) {
                  if (value.text.isEmpty) return const SizedBox.shrink();
                  return IconButton(
                    icon: const Icon(Icons.close_rounded,
                        size: 18, color: AppColors.muted),
                    onPressed: () {
                      _ctrl.clear();
                      _debounce?.cancel();
                      _load();
                    },
                  );
                },
              ),
            ),
          ),
        ),
        SizedBox(
          height: 2,
          child: _loading || _loadingMore
              ? const LinearProgressIndicator(
                  minHeight: 2,
                  color: AppColors.accent,
                  backgroundColor: Colors.transparent,
                )
              : null,
        ),
        if (_error != null)
          ErrorBar(message: _error!, onRetry: () => _load()),
        Expanded(
          child: RefreshIndicator(
            color: AppColors.accent,
            onRefresh: _load,
            child: _items.isEmpty
                ? ListView(
                    physics: const AlwaysScrollableScrollPhysics(),
                    children: [
                      if (!_loading && _error == null)
                        const EmptyHint(
                          icon: Icons.search_off_rounded,
                          text: '没有匹配的格位。\n可以试料号、名称、盒子名，或格位号（如 1-7）。',
                        ),
                    ],
                  )
                : ListView.builder(
                    physics: const AlwaysScrollableScrollPhysics(),
                    padding: const EdgeInsets.fromLTRB(0, 6, 0, 16),
                    itemCount: _items.length + (_hasMore ? 1 : 0),
                    itemBuilder: (context, index) {
                      if (index >= _items.length) {
                        return Padding(
                          padding: const EdgeInsets.symmetric(vertical: 8),
                          child: Center(
                            child: TextButton(
                              onPressed: _loadingMore
                                  ? null
                                  : () => _load(more: true),
                              child: Text(
                                _loadingMore
                                    ? '加载中…'
                                    : '加载更多（共 $_total 条）',
                                style: const TextStyle(fontSize: 13),
                              ),
                            ),
                          ),
                        );
                      }
                      final item = _items[index];
                      return _SearchTile(
                        item: item,
                        onTap: () => _openSlot(item),
                      );
                    },
                  ),
          ),
        ),
      ],
    );
  }
}

class _SearchTile extends StatelessWidget {
  const _SearchTile({required this.item, required this.onTap});

  final SearchItem item;
  final VoidCallback onTap;

  @override
  Widget build(BuildContext context) {
    final name = item.nameText.isNotEmpty ? item.nameText : item.name;
    return Padding(
      padding: const EdgeInsets.fromLTRB(14, 0, 14, 8),
      child: Material(
        color: AppColors.card,
        borderRadius: BorderRadius.circular(kRadius),
        child: InkWell(
          onTap: onTap,
          borderRadius: BorderRadius.circular(kRadius),
          child: Container(
            padding: const EdgeInsets.fromLTRB(12, 10, 12, 10),
            decoration: BoxDecoration(
              borderRadius: BorderRadius.circular(kRadius),
              border: Border.all(color: AppColors.line),
            ),
            child: Row(
              crossAxisAlignment: CrossAxisAlignment.start,
              children: [
                Expanded(
                  child: Column(
                    crossAxisAlignment: CrossAxisAlignment.start,
                    children: [
                      Text(
                        item.pn,
                        maxLines: 1,
                        overflow: TextOverflow.ellipsis,
                        style: const TextStyle(
                          fontSize: 15.5,
                          fontWeight: FontWeight.w700,
                          color: AppColors.text,
                        ),
                      ),
                      if (name.isNotEmpty) ...[
                        const SizedBox(height: 2),
                        Text(
                          name,
                          maxLines: 1,
                          overflow: TextOverflow.ellipsis,
                          style: const TextStyle(
                              fontSize: 12, color: AppColors.muted),
                        ),
                      ],
                      const SizedBox(height: 7),
                      Wrap(
                        spacing: 6,
                        runSpacing: 4,
                        crossAxisAlignment: WrapCrossAlignment.center,
                        children: [
                          if (item.spec.isNotEmpty) TagChip(item.spec),
                          if (item.voltage.isNotEmpty)
                            TagChip(
                              item.voltage,
                              color: AppColors.muted,
                              background: AppColors.lineSoft,
                            ),
                          Text(
                            '${item.boxName} · ${item.label}',
                            style: const TextStyle(
                                fontSize: 11.5, color: AppColors.muted),
                          ),
                        ],
                      ),
                    ],
                  ),
                ),
                const SizedBox(width: 8),
                Column(
                  crossAxisAlignment: CrossAxisAlignment.end,
                  children: [
                    Text(
                      formatQty(item.qty),
                      style: const TextStyle(
                        fontSize: 16,
                        fontWeight: FontWeight.w700,
                        color: AppColors.accent,
                      ),
                    ),
                    if (item.unit.isNotEmpty)
                      Text(
                        item.unit,
                        style: const TextStyle(
                            fontSize: 10.5, color: AppColors.muted),
                      ),
                  ],
                ),
              ],
            ),
          ),
        ),
      ),
    );
  }
}
