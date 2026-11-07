import 'dart:async';

import 'package:flutter/material.dart';

import '../models.dart';
import '../session.dart';
import '../theme.dart';
import '../widgets.dart';
import 'photo_pending_page.dart';

/// 待入库：读本地库；改数量 / 增删都先落本机，回网自动同步。
class PendingPage extends StatefulWidget {
  const PendingPage({super.key});

  @override
  State<PendingPage> createState() => _PendingPageState();
}

class _PendingPageState extends State<PendingPage> {
  final _ctrl = TextEditingController();
  Timer? _debounce;
  List<PendingItem> _items = const [];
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
    if (_app!.dataVersion == _seenVersion) return;
    _seenVersion = _app!.dataVersion;
    _load();
  }

  @override
  void dispose() {
    _app?.removeListener(_onAppChanged);
    _debounce?.cancel();
    _ctrl.dispose();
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
      _loading = _items.isEmpty;
      _error = null;
    });
    try {
      final items = await db.pendingItems(q: _ctrl.text.trim());
      if (!mounted) return;
      setState(() {
        _items = items;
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

  void _notify() {
    _app!.notifyLocalChange();
  }

  Future<void> _add() async {
    final result = await showDialog<Map<String, String>>(
      context: context,
      builder: (_) => const _PendingAddDialog(),
    );
    if (result == null || !mounted) return;
    final db = _app!.database;
    if (db == null) return;
    try {
      await db.addPending(
        pn: result['pn'] ?? '',
        qty: result['qty'] == null ? null : double.tryParse(result['qty']!),
        spec: result['spec'] ?? '',
        name: result['name'] ?? '',
      );
      _notify();
      if (mounted) {
        ScaffoldMessenger.of(context).showSnackBar(
          const SnackBar(content: Text('已加入待入库（先存本机）。')),
        );
      }
    } catch (error) {
      if (mounted) {
        ScaffoldMessenger.of(context)
            .showSnackBar(SnackBar(content: Text('新增失败：$error')));
      }
    }
  }

  Future<void> _edit(PendingItem item) async {
    final result = await showDialog<Map<String, Object?>>(
      context: context,
      builder: (_) => _PendingEditDialog(item: item),
    );
    if (result == null || !mounted) return;
    final db = _app!.database;
    if (db == null) return;
    try {
      await db.updatePending(
        item.pn,
        qty: result.containsKey('qty') ? result['qty'] : item.qty,
        name: result['name'] as String?,
      );
      _notify();
    } catch (error) {
      if (mounted) {
        ScaffoldMessenger.of(context)
            .showSnackBar(SnackBar(content: Text('修改失败：$error')));
      }
    }
  }

  Future<void> _remove(PendingItem item) async {
    final confirmed = await showDialog<bool>(
      context: context,
      builder: (context) => AlertDialog(
        title: const Text('移出待入库？', style: TextStyle(fontSize: 16)),
        content: Text(
          '「${item.pn}」会从待入库里移除；电脑不在线时也先记在本机。',
          style: const TextStyle(fontSize: 13.5, height: 1.5),
        ),
        actions: [
          TextButton(
            onPressed: () => Navigator.of(context).pop(false),
            child: const Text('取消'),
          ),
          TextButton(
            onPressed: () => Navigator.of(context).pop(true),
            style: TextButton.styleFrom(foregroundColor: AppColors.danger),
            child: const Text('移出'),
          ),
        ],
      ),
    );
    if (confirmed != true || !mounted) return;
    try {
      await _app!.database!.removePending(item.pn);
      _notify();
    } catch (error) {
      if (mounted) {
        ScaffoldMessenger.of(context)
            .showSnackBar(SnackBar(content: Text('移除失败：$error')));
      }
    }
  }

  void _onQueryChanged(String value) {
    _debounce?.cancel();
    _debounce = Timer(const Duration(milliseconds: 250), _load);
  }

  @override
  Widget build(BuildContext context) {
    return Column(
      children: [
        Padding(
          padding: const EdgeInsets.fromLTRB(14, 2, 14, 6),
          child: Row(
            children: [
              Expanded(
                child: TextField(
                  controller: _ctrl,
                  onChanged: _onQueryChanged,
                  style: const TextStyle(fontSize: 14),
                  decoration: InputDecoration(
                    hintText: '搜索待入库（料号 / 名称）',
                    prefixIcon: Icon(Icons.search_rounded,
                        size: 20, color: AppColors.muted),
                  ),
                ),
              ),
              const SizedBox(width: 8),
              IconButton.filledTonal(
                tooltip: '拍照入待入库',
                onPressed: () => Navigator.of(context).push(
                  MaterialPageRoute<void>(
                    builder: (_) => const PhotoPendingPage(),
                  ),
                ),
                icon: const Icon(Icons.photo_camera_outlined, size: 20),
              ),
              const SizedBox(width: 6),
              FilledButton.tonalIcon(
                onPressed: _add,
                icon: const Icon(Icons.add_rounded, size: 18),
                label: const Text('新增'),
              ),
            ],
          ),
        ),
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
            child: _items.isEmpty
                ? ListView(
                    physics: const AlwaysScrollableScrollPhysics(),
                    children: [
                      if (!_loading && _error == null)
                        const EmptyHint(
                          icon: Icons.inbox_rounded,
                          text: '待入库是空的。\n电脑上或这里新增的待入库都会出现在这里；'
                              '也可以点右上相机拍照加入。',
                        ),
                    ],
                  )
                : ListView.builder(
                    physics: const AlwaysScrollableScrollPhysics(),
                    padding: const EdgeInsets.fromLTRB(14, 6, 14, 16),
                    itemCount: _items.length,
                    itemBuilder: (context, index) {
                      final item = _items[index];
                      return _PendingTile(
                        item: item,
                        onTap: () => _edit(item),
                        onRemove: () => _remove(item),
                      );
                    },
                  ),
          ),
        ),
      ],
    );
  }
}

class _PendingTile extends StatelessWidget {
  const _PendingTile({
    required this.item,
    required this.onTap,
    required this.onRemove,
  });

  final PendingItem item;
  final VoidCallback onTap;
  final VoidCallback onRemove;

  @override
  Widget build(BuildContext context) {
    final subtitle = [
      if (item.name.isNotEmpty) item.name,
      if (item.spec.isNotEmpty) item.spec,
      if (item.voltage.isNotEmpty) item.voltage,
      if (item.lcsc.isNotEmpty) item.lcsc,
    ].join(' · ');
    return Padding(
      padding: const EdgeInsets.only(bottom: 8),
      child: Material(
        color: AppColors.card,
        borderRadius: BorderRadius.circular(kRadiusSmall),
        child: InkWell(
          onTap: onTap,
          borderRadius: BorderRadius.circular(kRadiusSmall),
          child: Container(
            padding: const EdgeInsets.fromLTRB(12, 10, 6, 10),
            decoration: BoxDecoration(
              borderRadius: BorderRadius.circular(kRadiusSmall),
              border: Border.all(
                color: item.conflict ? AppColors.warn : AppColors.line,
              ),
            ),
            child: Row(
              children: [
                Expanded(
                  child: Column(
                    crossAxisAlignment: CrossAxisAlignment.start,
                    children: [
                      Row(
                        children: [
                          Flexible(
                            child: Text(
                              item.pn,
                              maxLines: 1,
                              overflow: TextOverflow.ellipsis,
                              style: TextStyle(
                                fontSize: 14.5,
                                fontWeight: FontWeight.w700,
                                color: AppColors.text,
                              ),
                            ),
                          ),
                          if (item.conflict) ...[
                            const SizedBox(width: 6),
                            TagChip(
                              '冲突',
                              color: Colors.white,
                              background: AppColors.warn,
                            ),
                          ],
                        ],
                      ),
                      if (subtitle.isNotEmpty) ...[
                        const SizedBox(height: 2),
                        Text(
                          subtitle,
                          maxLines: 1,
                          overflow: TextOverflow.ellipsis,
                          style: TextStyle(
                              fontSize: 11.5, color: AppColors.muted),
                        ),
                      ],
                    ],
                  ),
                ),
                const SizedBox(width: 8),
                Column(
                  crossAxisAlignment: CrossAxisAlignment.end,
                  children: [
                    Text(
                      formatQty(item.qty),
                      style: TextStyle(
                        fontSize: 16,
                        fontWeight: FontWeight.w700,
                        color: AppColors.accent,
                      ),
                    ),
                    if (item.qty == null)
                      Text(
                        '数量未知',
                        style: TextStyle(
                            fontSize: 10, color: AppColors.placeholder),
                      ),
                  ],
                ),
                IconButton(
                  tooltip: '移出待入库',
                  onPressed: onRemove,
                  icon: Icon(Icons.delete_outline_rounded,
                      size: 18, color: AppColors.placeholder),
                ),
              ],
            ),
          ),
        ),
      ),
    );
  }
}

class _PendingAddDialog extends StatefulWidget {
  const _PendingAddDialog();

  @override
  State<_PendingAddDialog> createState() => _PendingAddDialogState();
}

class _PendingAddDialogState extends State<_PendingAddDialog> {
  final _pn = TextEditingController();
  final _qty = TextEditingController();
  final _spec = TextEditingController();
  final _name = TextEditingController();
  String? _error;

  @override
  void dispose() {
    for (final controller in [_pn, _qty, _spec, _name]) {
      controller.dispose();
    }
    super.dispose();
  }

  void _submit() {
    if (_pn.text.trim().isEmpty) {
      setState(() => _error = '料号不能为空。');
      return;
    }
    final qtyText = _qty.text.trim();
    if (qtyText.isNotEmpty && double.tryParse(qtyText) == null) {
      setState(() => _error = '数量要填数字。');
      return;
    }
    Navigator.of(context).pop({
      'pn': _pn.text.trim(),
      'qty': qtyText,
      'spec': _spec.text.trim(),
      'name': _name.text.trim(),
    });
  }

  @override
  Widget build(BuildContext context) {
    return AlertDialog(
      title: const Text('新增待入库', style: TextStyle(fontSize: 16)),
      content: SingleChildScrollView(
        child: Column(
          mainAxisSize: MainAxisSize.min,
          children: [
            TextField(
              controller: _pn,
              autofocus: true,
              decoration: const InputDecoration(labelText: '料号 *'),
            ),
            TextField(
              controller: _qty,
              keyboardType:
                  const TextInputType.numberWithOptions(decimal: true),
              decoration: const InputDecoration(
                labelText: '数量',
                hintText: '留空 = 数量未知',
              ),
            ),
            TextField(
              controller: _spec,
              decoration: const InputDecoration(
                labelText: '封装',
                hintText: '0805',
              ),
            ),
            TextField(
              controller: _name,
              decoration: const InputDecoration(
                labelText: '名称',
                hintText: '贴片电阻',
              ),
            ),
            if (_error != null) ...[
              const SizedBox(height: 8),
              Text(
                _error!,
                style: TextStyle(fontSize: 12, color: AppColors.danger),
              ),
            ],
          ],
        ),
      ),
      actions: [
        TextButton(
          onPressed: () => Navigator.of(context).pop(),
          child: const Text('取消'),
        ),
        FilledButton(onPressed: _submit, child: const Text('加入')),
      ],
    );
  }
}

class _PendingEditDialog extends StatefulWidget {
  const _PendingEditDialog({required this.item});

  final PendingItem item;

  @override
  State<_PendingEditDialog> createState() => _PendingEditDialogState();
}

class _PendingEditDialogState extends State<_PendingEditDialog> {
  late final TextEditingController _qty;
  late final TextEditingController _name;
  String? _error;

  @override
  void initState() {
    super.initState();
    _qty = TextEditingController(
      text: widget.item.qty == null ? '' : formatQty(widget.item.qty),
    );
    _name = TextEditingController(text: widget.item.name);
  }

  @override
  void dispose() {
    _qty.dispose();
    _name.dispose();
    super.dispose();
  }

  void _submit() {
    final text = _qty.text.trim();
    final qty = text.isEmpty ? null : double.tryParse(text);
    if (text.isNotEmpty && qty == null) {
      setState(() => _error = '数量要填数字，或者留空表示未知。');
      return;
    }
    Navigator.of(context).pop<Map<String, Object?>>({
      'qty': qty,
      'name': _name.text.trim(),
    });
  }

  @override
  Widget build(BuildContext context) {
    return AlertDialog(
      title: Text(widget.item.pn,
          maxLines: 1,
          overflow: TextOverflow.ellipsis,
          style: const TextStyle(fontSize: 16)),
      content: SingleChildScrollView(
        child: Column(
          mainAxisSize: MainAxisSize.min,
          children: [
            TextField(
              controller: _qty,
              autofocus: true,
              keyboardType:
                  const TextInputType.numberWithOptions(decimal: true),
              decoration: const InputDecoration(
                labelText: '数量',
                hintText: '留空 = 数量未知',
              ),
            ),
            TextField(
              controller: _name,
              decoration: const InputDecoration(labelText: '名称'),
            ),
            if (_error != null) ...[
              const SizedBox(height: 8),
              Text(
                _error!,
                style: TextStyle(fontSize: 12, color: AppColors.danger),
              ),
            ],
          ],
        ),
      ),
      actions: [
        TextButton(
          onPressed: () => Navigator.of(context).pop(),
          child: const Text('取消'),
        ),
        FilledButton(onPressed: _submit, child: const Text('保存')),
      ],
    );
  }
}
