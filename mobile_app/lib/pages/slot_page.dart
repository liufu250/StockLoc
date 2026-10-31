import 'package:flutter/material.dart';

import '../api.dart';
import '../label/content.dart';
import '../models.dart';
import '../theme.dart';
import '../widgets.dart';
import 'label_print_page.dart';

/// 格位详情：`GET /api/slots/{box_uid}/{row}/{col}`（契约 §3.9）。本期只读。
class SlotPage extends StatefulWidget {
  const SlotPage({
    super.key,
    required this.boxUid,
    required this.row,
    required this.col,
    this.boxName,
    this.label,
  });

  final String boxUid;
  final int row;
  final int col;
  final String? boxName;
  final String? label;

  @override
  State<SlotPage> createState() => _SlotPageState();
}

class _SlotPageState extends State<SlotPage> {
  SlotDetail? _detail;
  bool _loading = true;
  String? _error;

  @override
  void initState() {
    super.initState();
    _load();
  }

  Future<void> _load() async {
    final api = AppScope.read(context).api;
    if (api == null) return;
    setState(() {
      _loading = _detail == null;
      _error = null;
    });
    try {
      final detail = await api.slot(widget.boxUid, widget.row, widget.col);
      if (!mounted) return;
      setState(() {
        _detail = detail;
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

  void _openSlot(SameLocation location) {
    Navigator.of(context).push(
      MaterialPageRoute<void>(
        builder: (_) => SlotPage(
          boxUid: location.boxUid,
          row: location.row,
          col: location.col,
          boxName: location.boxName,
          label: location.label,
        ),
      ),
    );
  }

  /// 打开标签预览 / 打印页：内容规则和桌面端 `label.py` 一致。
  void _openLabel(SlotDetail detail, String? label) {
    final cell = detail.cell;
    if (cell == null || cell.pn.isEmpty) return;
    final part = detail.part;
    Navigator.of(context).push(
      MaterialPageRoute<void>(
        builder: (_) => LabelPrintPage(
          content: LabelContent(
            pn: cell.pn,
            name: part?.name ?? '',
            spec: cell.spec.isNotEmpty ? cell.spec : (part?.spec ?? ''),
            voltage:
                cell.voltage.isNotEmpty ? cell.voltage : (part?.voltage ?? ''),
            lcsc: part?.lcsc ?? '',
            cellLabel: label ?? detail.label,
          ),
        ),
      ),
    );
  }

  @override
  Widget build(BuildContext context) {
    final detail = _detail;
    final label = detail?.label ?? widget.label;
    return Scaffold(
      appBar: AppBar(
        title: Text(label == null || label.isEmpty ? '格位详情' : '格位 $label'),
        actions: [
          IconButton(
            tooltip: '刷新',
            onPressed: _load,
            icon: const Icon(Icons.refresh_rounded, size: 20),
          ),
        ],
      ),
      body: RefreshIndicator(
        color: AppColors.accent,
        onRefresh: _load,
        child: ListView(
          physics: const AlwaysScrollableScrollPhysics(),
          padding: const EdgeInsets.fromLTRB(14, 4, 14, 24),
          children: [
            if (_error != null) ErrorBar(message: _error!, onRetry: _load),
            if (_loading)
              const Padding(
                padding: EdgeInsets.symmetric(vertical: 60),
                child: Center(
                  child: SizedBox(
                    width: 22,
                    height: 22,
                    child: CircularProgressIndicator(strokeWidth: 2),
                  ),
                ),
              ),
            if (detail != null) ..._content(detail, label),
          ],
        ),
      ),
    );
  }

  List<Widget> _content(SlotDetail detail, String? label) {
    final cell = detail.cell;
    final part = detail.part;
    final boxName = widget.boxName ?? detail.boxUid;
    final name = (part?.nameText.isNotEmpty ?? false)
        ? part!.nameText
        : (part?.name ?? '');
    final matching = detail.matchingPending;

    return [
      SectionCard(
        child: Column(
          crossAxisAlignment: CrossAxisAlignment.start,
          children: [
            Row(
              crossAxisAlignment: CrossAxisAlignment.start,
              children: [
                Expanded(
                  child: Column(
                    crossAxisAlignment: CrossAxisAlignment.start,
                    children: [
                      Text(
                        detail.isEmpty ? '空格位' : cell!.pn,
                        style: TextStyle(
                          fontSize: 22,
                          fontWeight: FontWeight.w700,
                          color: detail.isEmpty
                              ? AppColors.placeholder
                              : AppColors.text,
                        ),
                      ),
                      if (name.isNotEmpty) ...[
                        const SizedBox(height: 3),
                        Text(
                          name,
                          style: const TextStyle(
                              fontSize: 12.5, color: AppColors.muted),
                        ),
                      ],
                    ],
                  ),
                ),
                if (!detail.isEmpty)
                  Column(
                    crossAxisAlignment: CrossAxisAlignment.end,
                    children: [
                      Text(
                        formatQty(cell!.qty),
                        style: const TextStyle(
                          fontSize: 22,
                          fontWeight: FontWeight.w700,
                          color: AppColors.accent,
                        ),
                      ),
                      if ((part?.unit ?? '').isNotEmpty)
                        Text(
                          part!.unit,
                          style: const TextStyle(
                              fontSize: 11, color: AppColors.muted),
                        ),
                      if (cell.qty == null)
                        const Text(
                          '数量未知',
                          style: TextStyle(
                              fontSize: 10.5, color: AppColors.placeholder),
                        ),
                    ],
                  ),
              ],
            ),
            if (!detail.isEmpty &&
                (cell!.spec.isNotEmpty || cell.voltage.isNotEmpty)) ...[
              const SizedBox(height: 10),
              Wrap(
                spacing: 6,
                runSpacing: 4,
                children: [
                  if (cell.spec.isNotEmpty) TagChip('封装 ${cell.spec}'),
                  if (cell.voltage.isNotEmpty)
                    TagChip(
                      '耐压 ${cell.voltage}',
                      color: AppColors.muted,
                      background: AppColors.lineSoft,
                    ),
                ],
              ),
            ],
            if (!detail.isEmpty) ...[
              const SizedBox(height: 12),
              FilledButton.tonalIcon(
                onPressed: () => _openLabel(detail, label),
                icon: const Icon(Icons.print_rounded, size: 18),
                label: const Text('打印标签'),
              ),
            ],
          ],
        ),
      ),
      const SizedBox(height: 10),
      SectionCard(
        title: '位置',
        child: Column(
          children: [
            KvRow(label: '盒子', value: boxName),
            KvRow(label: '格位', value: label ?? detail.label),
            KvRow(label: '序号', value: '${detail.cellNumber}'),
            if (cell != null) KvRow(label: '本格备注', value: cell.note),
          ],
        ),
      ),
      if (part != null) ...[
        const SizedBox(height: 10),
        SectionCard(
          title: '料号档案',
          child: Column(
            children: [
              KvRow(label: '料号', value: part.pn),
              if (part.name.isNotEmpty) KvRow(label: '名称', value: part.name),
              if (part.lcsc.isNotEmpty) KvRow(label: '立创编号', value: part.lcsc),
              if (part.dielectric.isNotEmpty)
                KvRow(label: '介质', value: part.dielectric),
              if (part.tolerance.isNotEmpty)
                KvRow(label: '容差', value: part.tolerance),
              if (part.note.isNotEmpty) KvRow(label: '料号备注', value: part.note),
            ],
          ),
        ),
      ],
      if (detail.samePn.isNotEmpty) ...[
        const SizedBox(height: 10),
        SectionCard(
          title: '同料号的其它位置（${detail.samePn.length}）',
          child: Column(
            children: [
              for (final location in detail.samePn)
                _LocationRow(
                  location: location,
                  onTap: () => _openSlot(location),
                ),
              if (detail.samePnTruncated)
                const Padding(
                  padding: EdgeInsets.only(top: 6),
                  child: Text(
                    '只列了前 20 条，更多的在电脑端看。',
                    style: TextStyle(fontSize: 11.5, color: AppColors.placeholder),
                  ),
                ),
            ],
          ),
        ),
      ],
      if (matching.isNotEmpty) ...[
        const SizedBox(height: 10),
        SectionCard(
          title: '待入库匹配（${matching.length}）',
          child: Column(
            children: [
              for (final item in matching) _PendingRow(item: item),
            ],
          ),
        ),
      ],
      const SizedBox(height: 14),
      const Text(
        '本版本只读：修改料号、数量、备注请到电脑端操作。',
        textAlign: TextAlign.center,
        style: TextStyle(fontSize: 11.5, color: AppColors.placeholder),
      ),
    ];
  }
}

class _LocationRow extends StatelessWidget {
  const _LocationRow({required this.location, required this.onTap});

  final SameLocation location;
  final VoidCallback onTap;

  @override
  Widget build(BuildContext context) {
    return InkWell(
      onTap: onTap,
      borderRadius: BorderRadius.circular(6),
      child: Padding(
        padding: const EdgeInsets.symmetric(vertical: 8),
        child: Row(
          children: [
            Expanded(
              child: Text(
                '${location.boxName} · ${location.label}',
                maxLines: 1,
                overflow: TextOverflow.ellipsis,
                style: const TextStyle(fontSize: 13, color: AppColors.text),
              ),
            ),
            Text(
              formatQty(location.qty),
              style: const TextStyle(
                fontSize: 13,
                fontWeight: FontWeight.w600,
                color: AppColors.accent,
              ),
            ),
            const SizedBox(width: 4),
            const Icon(Icons.chevron_right_rounded,
                size: 16, color: AppColors.placeholder),
          ],
        ),
      ),
    );
  }
}

class _PendingRow extends StatelessWidget {
  const _PendingRow({required this.item});

  final PendingItem item;

  @override
  Widget build(BuildContext context) {
    final subtitle = [
      if (item.name.isNotEmpty) item.name,
      if (item.spec.isNotEmpty) item.spec,
      if (item.voltage.isNotEmpty) item.voltage,
      if (item.lcsc.isNotEmpty) item.lcsc,
    ].join(' · ');
    return Padding(
      padding: const EdgeInsets.symmetric(vertical: 6),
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
                    fontSize: 13,
                    fontWeight: FontWeight.w600,
                    color: AppColors.text,
                  ),
                ),
                if (subtitle.isNotEmpty)
                  Text(
                    subtitle,
                    maxLines: 1,
                    overflow: TextOverflow.ellipsis,
                    style:
                        const TextStyle(fontSize: 11.5, color: AppColors.muted),
                  ),
              ],
            ),
          ),
          const SizedBox(width: 8),
          Text(
            formatQty(item.qty),
            style: const TextStyle(
              fontSize: 13,
              fontWeight: FontWeight.w600,
              color: AppColors.text,
            ),
          ),
        ],
      ),
    );
  }
}
