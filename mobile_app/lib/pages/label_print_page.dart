import 'dart:async';
import 'dart:ui' as ui;

import 'package:flutter/material.dart';
import 'package:flutter/services.dart';

import '../label/blue_plus_link.dart';
import '../label/content.dart';
import '../label/hanma.dart';
import '../label/layout.dart';
import '../label/prefs.dart';
import '../label/printer_ble.dart';
import '../label/scanner.dart';
import '../theme.dart';
import '../widgets.dart';

/// 标签预览 + 电脑不在身边也能直接蓝牙打印。
///
/// 预览用的就是即将发送的单色位图（1=黑、0=白），放大看还是清晰的方块，
/// 和打印机收到的数据完全一致。
class LabelPrintPage extends StatefulWidget {
  const LabelPrintPage({
    super.key,
    required this.content,
    this.title = '打印标签',
  });

  final LabelContent content;
  final String title;

  @override
  State<LabelPrintPage> createState() => _LabelPrintPageState();
}

class _LabelPrintPageState extends State<LabelPrintPage> {
  final LabelPrefs _prefs = LabelPrefs();
  final LabelPrinter _printer = LabelPrinter(
    (address, timeout, onDisconnect) =>
        BluePlusLink.connect(address, timeout, onDisconnect),
  );

  final TextEditingController _widthController = TextEditingController();
  final TextEditingController _heightController = TextEditingController();

  LabelRaster? _raster;
  ui.Image? _preview;
  String? _renderError;
  bool _rendering = true;
  int _renderSeq = 0;

  bool _printing = false;
  bool _cancelRequested = false;
  int _sent = 0;
  int _total = 0;
  String? _status;
  String? _error;

  double _widthMm = 20;
  double _heightMm = 15;
  int _dpi = 203;
  int _copies = 1;
  double _offsetX = 0;
  double _offsetY = 0;

  @override
  void initState() {
    super.initState();
    _widthController.text = '20';
    _heightController.text = '15';
    _loadPrefs();
  }

  @override
  void dispose() {
    unawaited(_printer.close());
    _widthController.dispose();
    _heightController.dispose();
    _preview?.dispose();
    super.dispose();
  }

  Future<void> _loadPrefs() async {
    final prefs = await LabelPrefs.load();
    if (!mounted) return;
    setState(() {
      _prefs.address = prefs.address;
      _prefs.printerName = prefs.printerName;
      _prefs.profile = prefs.profile;
      _widthMm = prefs.widthMm;
      _heightMm = prefs.heightMm;
      _dpi = prefs.dpi;
      _copies = prefs.copies < 1 ? 1 : prefs.copies;
      _offsetX = prefs.offsetX;
      _offsetY = prefs.offsetY;
      _widthController.text = _trimNumber(_widthMm);
      _heightController.text = _trimNumber(_heightMm);
    });
    await _render();
  }

  static String _trimNumber(double value) {
    final text = value.toStringAsFixed(1);
    return text.endsWith('.0') ? text.substring(0, text.length - 2) : text;
  }

  LabelOptions get _options => LabelOptions(
        widthMm: _widthMm,
        heightMm: _heightMm,
        dpi: _dpi,
        offsetXMm: _offsetX,
        offsetYMm: _offsetY,
      );

  Future<void> _render() async {
    final seq = ++_renderSeq;
    setState(() {
      _rendering = true;
      _renderError = null;
    });
    try {
      final raster = await renderLabel(widget.content, _options);
      final image = await previewImage(raster);
      if (!mounted || seq != _renderSeq) {
        image.dispose();
        return;
      }
      final old = _preview;
      setState(() {
        _raster = raster;
        _preview = image;
        _rendering = false;
      });
      old?.dispose();
    } catch (error) {
      if (!mounted || seq != _renderSeq) return;
      setState(() {
        _rendering = false;
        _renderError = '预览生成失败：$error';
      });
    }
  }

  Future<void> _savePrefs() async {
    _prefs
      ..widthMm = _widthMm
      ..heightMm = _heightMm
      ..dpi = _dpi
      ..copies = _copies
      ..offsetX = _offsetX
      ..offsetY = _offsetY;
    await _prefs.save();
  }

  Future<void> _pickPrinter() async {
    final picked = await showModalBottomSheet<PrinterCandidate>(
      context: context,
      isScrollControlled: true,
      builder: (_) => const _PrinterPicker(),
    );
    if (picked == null) return;
    setState(() {
      _prefs.address = picked.id;
      _prefs.printerName = picked.name;
      _error = null;
      _status = null;
    });
    await _prefs.save();
  }

  Future<void> _print() async {
    final raster = _raster;
    if (_printing) return;
    if (raster == null) {
      setState(() => _error = '标签还没排好版，稍等一下再打。');
      return;
    }
    if (_prefs.address.isEmpty) {
      setState(() => _error = '还没选打印机，先点「选择打印机」扫一下。');
      return;
    }
    final payload = buildHanmaPayload(
      raster: raster.bits,
      widthBytes: raster.widthBytes,
      height: raster.height,
      copies: _copies,
    );
    setState(() {
      _printing = true;
      _cancelRequested = false;
      _sent = 0;
      _total = 0;
      _error = null;
      _status = null;
    });
    try {
      final outcome = await _printer.print(
        _prefs.address,
        payload,
        onProgress: (sent, total) {
          if (!mounted) return;
          setState(() {
            _sent = sent;
            _total = total;
          });
        },
        isCancelled: () => _cancelRequested,
      );
      if (!mounted) return;
      final retried = outcome.retries > 0
          ? '（断线重连 ${outcome.retries} 次，本张已整张重发）'
          : '';
      setState(() {
        _status = '已打印 $_copies 张$retried';
      });
    } on PrintCancelled {
      if (!mounted) return;
      setState(() => _status = '已取消打印');
    } catch (error) {
      if (!mounted) return;
      setState(() => _error = friendlyBleError(error));
    } finally {
      if (mounted) setState(() => _printing = false);
    }
  }

  void _changeCopies(int delta) {
    final next = (_copies + delta).clamp(1, 99);
    if (next == _copies) return;
    setState(() => _copies = next);
    _savePrefs();
  }

  void _changeDpi(int dpi) {
    if (dpi == _dpi) return;
    setState(() => _dpi = dpi);
    _savePrefs();
    _render();
  }

  void _nudgeOffset({double x = 0, double y = 0}) {
    setState(() {
      _offsetX = double.parse((_offsetX + x).toStringAsFixed(2));
      _offsetY = double.parse((_offsetY + y).toStringAsFixed(2));
    });
    _savePrefs();
    _render();
  }

  void _applySize(String raw, {required bool width}) {
    final value = double.tryParse(raw.replaceAll(',', '.'));
    if (value == null || value < 5 || value > 80) return;
    final rounded = double.parse(value.toStringAsFixed(1));
    if (width && rounded == _widthMm) return;
    if (!width && rounded == _heightMm) return;
    setState(() {
      if (width) {
        _widthMm = rounded;
      } else {
        _heightMm = rounded;
      }
    });
    _savePrefs();
    _render();
  }

  void _openZoom() {
    final image = _preview;
    if (image == null) return;
    showDialog<void>(
      context: context,
      builder: (context) => Dialog(
        backgroundColor: AppColors.card,
        child: Padding(
          padding: const EdgeInsets.all(10),
          child: Column(
            mainAxisSize: MainAxisSize.min,
            children: [
              SizedBox(
                width: MediaQuery.of(context).size.width - 60,
                height: (MediaQuery.of(context).size.width - 60) * _heightMm / _widthMm,
                child: InteractiveViewer(
                  maxScale: 8,
                  child: RawImage(
                    image: image,
                    fit: BoxFit.contain,
                    filterQuality: FilterQuality.none,
                  ),
                ),
              ),
              const SizedBox(height: 6),
              const Text(
                '双指放大看细节；方块边缘就是打印机的点。',
                style: TextStyle(fontSize: 11.5, color: AppColors.muted),
              ),
            ],
          ),
        ),
      ),
    );
  }

  @override
  Widget build(BuildContext context) {
    final raster = _raster;
    return Scaffold(
      appBar: AppBar(title: Text(widget.title)),
      body: ListView(
        padding: const EdgeInsets.fromLTRB(14, 4, 14, 24),
        children: [
          _previewCard(raster),
          const SizedBox(height: 10),
          _printerCard(),
          const SizedBox(height: 10),
          _labelCard(),
          const SizedBox(height: 10),
          _calibrationCard(),
          if (_error != null) ...[
            const SizedBox(height: 10),
            ErrorBar(message: _error!, onRetry: _print),
          ],
          if (_status != null) ...[
            const SizedBox(height: 10),
            _statusBar(_status!),
          ],
        ],
      ),
      bottomNavigationBar: SafeArea(
        child: Padding(
          padding: const EdgeInsets.fromLTRB(14, 6, 14, 10),
          child: Column(
            mainAxisSize: MainAxisSize.min,
            children: [
              if (_printing) ...[
                Row(
                  children: [
                    Expanded(
                      child: Text(
                        _total == 0 ? '正在连接打印机…' : '第 $_sent / $_total 片',
                        style: const TextStyle(fontSize: 12.5, color: AppColors.muted),
                      ),
                    ),
                    TextButton(
                      onPressed: _cancelRequested
                          ? null
                          : () => setState(() => _cancelRequested = true),
                      child: Text(_cancelRequested ? '正在停止…' : '取消'),
                    ),
                  ],
                ),
                const SizedBox(height: 4),
                ClipRRect(
                  borderRadius: BorderRadius.circular(3),
                  child: LinearProgressIndicator(
                    value: _total == 0 ? null : _sent / _total,
                    minHeight: 4,
                    backgroundColor: AppColors.line,
                  ),
                ),
                const SizedBox(height: 8),
              ],
              FilledButton(
                onPressed: _printing ? null : _print,
                child: Text(_printing
                    ? '打印中…'
                    : (_error == null ? '打印 $_copies 张' : '重试')),
              ),
            ],
          ),
        ),
      ),
    );
  }

  Widget _previewCard(LabelRaster? raster) {
    final image = _preview;
    final size = raster == null
        ? ''
        : '${raster.width} × ${raster.height} 点 · $_dpi dpi';
    return SectionCard(
      title: '预览',
      trailing: Text(
        size,
        style: const TextStyle(fontSize: 11.5, color: AppColors.muted),
      ),
      child: Column(
        crossAxisAlignment: CrossAxisAlignment.stretch,
        children: [
          GestureDetector(
            onTap: _openZoom,
            child: Container(
              decoration: BoxDecoration(
                color: Colors.white,
                borderRadius: BorderRadius.circular(kRadiusSmall),
                border: Border.all(color: AppColors.line),
              ),
              padding: const EdgeInsets.all(6),
              child: AspectRatio(
                aspectRatio: _widthMm / _heightMm,
                child: _renderError != null
                    ? Center(
                        child: Text(
                          _renderError!,
                          textAlign: TextAlign.center,
                          style: const TextStyle(fontSize: 11.5, color: AppColors.danger),
                        ),
                      )
                    : Stack(
                        fit: StackFit.expand,
                        children: [
                          if (image != null)
                            RawImage(
                              image: image,
                              fit: BoxFit.contain,
                              filterQuality: FilterQuality.none,
                            ),
                          if (_rendering)
                            const Center(
                              child: SizedBox(
                                width: 18,
                                height: 18,
                                child: CircularProgressIndicator(strokeWidth: 2),
                              ),
                            ),
                        ],
                      ),
              ),
            ),
          ),
          const SizedBox(height: 8),
          const Text(
            '点一下放大。这张预览就是发给打印机的单色位图，不经过二次缩放。',
            style: TextStyle(fontSize: 11.5, color: AppColors.placeholder),
          ),
        ],
      ),
    );
  }

  Widget _printerCard() {
    final name = _prefs.printerName;
    final address = _prefs.address;
    return SectionCard(
      title: '打印机',
      trailing: TextButton(
        onPressed: _printing ? null : _pickPrinter,
        child: const Text('选择打印机', style: TextStyle(fontSize: 12.5)),
      ),
      child: Column(
        crossAxisAlignment: CrossAxisAlignment.start,
        children: [
          Text(
            address.isEmpty ? '还没选打印机' : (name.isEmpty ? address : name),
            style: TextStyle(
              fontSize: 14,
              fontWeight: FontWeight.w600,
              color: address.isEmpty ? AppColors.placeholder : AppColors.text,
            ),
          ),
          if (address.isNotEmpty) ...[
            const SizedBox(height: 3),
            Text(
              '$address · 蓝牙 BLE · $_dpi dpi',
              style: const TextStyle(fontSize: 11.5, color: AppColors.muted),
            ),
          ],
          const SizedBox(height: 6),
          const Text(
            '汉印 HM-T260L：先把打印机开机，手机蓝牙打开；扫描时不要用「汉码」连着它。',
            style: TextStyle(fontSize: 11.5, color: AppColors.placeholder),
          ),
        ],
      ),
    );
  }

  Widget _labelCard() {
    return SectionCard(
      title: '标签',
      child: Column(
        crossAxisAlignment: CrossAxisAlignment.start,
        children: [
          Row(
            children: [
              const Expanded(
                child: Text('份数', style: TextStyle(fontSize: 13, color: AppColors.text)),
              ),
              _StepButton(icon: Icons.remove_rounded, onTap: () => _changeCopies(-1)),
              SizedBox(
                width: 42,
                child: Text(
                  '$_copies',
                  textAlign: TextAlign.center,
                  style: const TextStyle(fontSize: 14, fontWeight: FontWeight.w600),
                ),
              ),
              _StepButton(icon: Icons.add_rounded, onTap: () => _changeCopies(1)),
            ],
          ),
          const SizedBox(height: 12),
          Row(
            children: [
              const Expanded(
                child: Text('分辨率', style: TextStyle(fontSize: 13, color: AppColors.text)),
              ),
              for (final dpi in const [203, 300])
                Padding(
                  padding: const EdgeInsets.only(left: 6),
                  child: ChoiceChip(
                    label: Text('$dpi dpi', style: const TextStyle(fontSize: 12)),
                    selected: _dpi == dpi,
                    onSelected: (_) => _changeDpi(dpi),
                  ),
                ),
            ],
          ),
          const SizedBox(height: 12),
          Row(
            children: [
              const SizedBox(
                width: 56,
                child: Text('尺寸', style: TextStyle(fontSize: 13, color: AppColors.text)),
              ),
              SizedBox(
                width: 70,
                child: _NumberField(
                  controller: _widthController,
                  onSubmitted: (text) => _applySize(text, width: true),
                ),
              ),
              const Padding(
                padding: EdgeInsets.symmetric(horizontal: 6),
                child: Text('×', style: TextStyle(color: AppColors.muted)),
              ),
              SizedBox(
                width: 70,
                child: _NumberField(
                  controller: _heightController,
                  onSubmitted: (text) => _applySize(text, width: false),
                ),
              ),
              const SizedBox(width: 8),
              const Text('mm', style: TextStyle(fontSize: 12, color: AppColors.muted)),
            ],
          ),
        ],
      ),
    );
  }

  Widget _calibrationCard() {
    return SectionCard(
      title: '校准',
      child: Column(
        crossAxisAlignment: CrossAxisAlignment.start,
        children: [
          _offsetRow(
            label: '左右偏移',
            value: _offsetX,
            onLeft: () => _nudgeOffset(x: -0.5),
            onRight: () => _nudgeOffset(x: 0.5),
          ),
          const SizedBox(height: 8),
          _offsetRow(
            label: '上下偏移',
            value: _offsetY,
            onLeft: () => _nudgeOffset(y: -0.5),
            onRight: () => _nudgeOffset(y: 0.5),
          ),
          const SizedBox(height: 8),
          const Text(
            '打偏了再调：正数把内容往右 / 往下推，每次 0.5 mm。',
            style: TextStyle(fontSize: 11.5, color: AppColors.placeholder),
          ),
        ],
      ),
    );
  }

  Widget _offsetRow({
    required String label,
    required double value,
    required VoidCallback onLeft,
    required VoidCallback onRight,
  }) {
    return Row(
      children: [
        Expanded(
          child: Text(label, style: const TextStyle(fontSize: 13, color: AppColors.text)),
        ),
        _StepButton(icon: Icons.chevron_left_rounded, onTap: onLeft),
        SizedBox(
          width: 72,
          child: Text(
            '${value > 0 ? '+' : ''}${value.toStringAsFixed(1)} mm',
            textAlign: TextAlign.center,
            style: const TextStyle(fontSize: 12.5, color: AppColors.muted),
          ),
        ),
        _StepButton(icon: Icons.chevron_right_rounded, onTap: onRight),
      ],
    );
  }

  Widget _statusBar(String text) {
    return Container(
      padding: const EdgeInsets.fromLTRB(12, 10, 12, 10),
      decoration: BoxDecoration(
        color: AppColors.accentSoft,
        borderRadius: BorderRadius.circular(kRadiusSmall),
      ),
      child: Row(
        children: [
          const Icon(Icons.check_circle_outline_rounded, size: 16, color: AppColors.ok),
          const SizedBox(width: 8),
          Expanded(
            child: Text(text, style: const TextStyle(fontSize: 12.5, color: AppColors.text)),
          ),
        ],
      ),
    );
  }
}

class _StepButton extends StatelessWidget {
  const _StepButton({required this.icon, required this.onTap});

  final IconData icon;
  final VoidCallback onTap;

  @override
  Widget build(BuildContext context) {
    return InkWell(
      onTap: onTap,
      borderRadius: BorderRadius.circular(6),
      child: Container(
        width: 32,
        height: 32,
        alignment: Alignment.center,
        decoration: BoxDecoration(
          color: AppColors.lineSoft,
          borderRadius: BorderRadius.circular(6),
        ),
        child: Icon(icon, size: 18, color: AppColors.text),
      ),
    );
  }
}

class _NumberField extends StatelessWidget {
  const _NumberField({required this.controller, required this.onSubmitted});

  final TextEditingController controller;
  final ValueChanged<String> onSubmitted;

  @override
  Widget build(BuildContext context) {
    return TextField(
      controller: controller,
      keyboardType: const TextInputType.numberWithOptions(decimal: true),
      inputFormatters: [FilteringTextInputFormatter.allow(RegExp(r'[0-9.]'))],
      textAlign: TextAlign.center,
      style: const TextStyle(fontSize: 13),
      decoration: const InputDecoration(
        isDense: true,
        contentPadding: EdgeInsets.symmetric(horizontal: 8, vertical: 10),
      ),
      onSubmitted: onSubmitted,
      onTapOutside: (_) {
        FocusScope.of(context).unfocus();
        onSubmitted(controller.text);
      },
    );
  }
}

/// 扫描附近的 BLE 设备，点一台就用它。
class _PrinterPicker extends StatefulWidget {
  const _PrinterPicker();

  @override
  State<_PrinterPicker> createState() => _PrinterPickerState();
}

class _PrinterPickerState extends State<_PrinterPicker> {
  bool _scanning = true;
  String? _error;
  List<PrinterCandidate> _found = const [];

  @override
  void initState() {
    super.initState();
    _scan();
  }

  Future<void> _scan() async {
    setState(() {
      _scanning = true;
      _error = null;
    });
    try {
      final list = await scanPrinters();
      if (!mounted) return;
      setState(() {
        _found = list;
        _scanning = false;
      });
    } catch (error) {
      if (!mounted) return;
      setState(() {
        _scanning = false;
        _error = friendlyBleError(error);
      });
    }
  }

  @override
  Widget build(BuildContext context) {
    return Padding(
      padding: EdgeInsets.only(
        left: 14,
        right: 14,
        top: 16,
        bottom: MediaQuery.of(context).viewInsets.bottom + 20,
      ),
      child: Column(
        mainAxisSize: MainAxisSize.min,
        crossAxisAlignment: CrossAxisAlignment.stretch,
        children: [
          Row(
            children: [
              const Expanded(
                child: Text(
                  '选择打印机',
                  style: TextStyle(fontSize: 15, fontWeight: FontWeight.w700),
                ),
              ),
              TextButton.icon(
                onPressed: _scanning ? null : _scan,
                icon: const Icon(Icons.refresh_rounded, size: 16),
                label: Text(_scanning ? '扫描中…' : '重新扫描', style: const TextStyle(fontSize: 12.5)),
              ),
            ],
          ),
          const SizedBox(height: 6),
          if (_scanning)
            const Padding(
              padding: EdgeInsets.symmetric(vertical: 26),
              child: Center(
                child: SizedBox(
                  width: 20,
                  height: 20,
                  child: CircularProgressIndicator(strokeWidth: 2),
                ),
              ),
            )
          else if (_error != null)
            Padding(
              padding: const EdgeInsets.symmetric(vertical: 18),
              child: Text(
                _error!,
                style: const TextStyle(fontSize: 12.5, color: AppColors.danger),
              ),
            )
          else if (_found.isEmpty)
            const Padding(
              padding: EdgeInsets.symmetric(vertical: 18),
              child: Text(
                '没扫到设备。确认打印机开着、离手机近一点，再点「重新扫描」。',
                style: TextStyle(fontSize: 12.5, color: AppColors.muted),
              ),
            )
          else
            Flexible(
              child: ListView.separated(
                shrinkWrap: true,
                itemCount: _found.length,
                separatorBuilder: (_, _) => const Divider(height: 1),
                itemBuilder: (context, index) {
                  final item = _found[index];
                  return ListTile(
                    contentPadding: EdgeInsets.zero,
                    title: Text(item.name, style: const TextStyle(fontSize: 14)),
                    subtitle: Text(
                      '${item.id} · 信号 ${item.rssi} dBm',
                      style: const TextStyle(fontSize: 11.5, color: AppColors.muted),
                    ),
                    trailing: const Icon(Icons.chevron_right_rounded, size: 18),
                    onTap: () => Navigator.of(context).pop(item),
                  );
                },
              ),
            ),
        ],
      ),
    );
  }
}

