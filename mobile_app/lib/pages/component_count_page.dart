import 'dart:math' as math;
import 'dart:typed_data';

import 'package:flutter/material.dart';

import '../ai/component_count.dart';
import '../ai/photo_capture.dart';
import '../theme.dart';
import '../widgets.dart';

/// 本地拍照数元件：拍一张 → 手机上直接分割计数（不联网、不调模型）→ 圈出来核对
/// → 填进数量。
///
/// 和「拍照识图入库」的区别：那条走视觉模型读标签；这里只数个数，全在本机算，
/// 所以没配 AI、离线、电脑关机都能用。
///
/// 返回值：`Navigator.pop(context, 个数)`；用户直接返回则是 `null`。
class ComponentCountPage extends StatefulWidget {
  const ComponentCountPage({super.key, this.pn = ''});

  /// 这一格的料号，只用来做标题。
  final String pn;

  @override
  State<ComponentCountPage> createState() => _ComponentCountPageState();
}

class _ComponentCountPageState extends State<ComponentCountPage> {
  /// 噪点门槛的系数：越小越容易把小东西算进去（多算），越大越保守（少算）。
  static const double _minRatio = 0.15;
  static const double _maxRatio = 0.9;

  final ValueNotifier<double> _ratio = ValueNotifier(0.35);

  Uint8List? _photo;
  CountOutcome? _outcome;
  bool _busy = false;
  String? _error;
  int _manual = 0;

  @override
  void dispose() {
    _ratio.dispose();
    super.dispose();
  }

  int get _autoCount => _outcome == null
      ? 0
      : _outcome!.blobs
          .where((blob) => blob.included)
          .fold(0, (sum, blob) => sum + blob.count);

  int get _total => math.max(0, _autoCount + _manual);

  Future<void> _pick({bool gallery = false}) async {
    if (_busy) return;
    Uint8List? bytes;
    try {
      bytes = await pickPhoto(gallery: gallery);
    } catch (error) {
      if (mounted) _toast('打开相机/相册失败：$error');
      return;
    }
    if (bytes == null || !mounted) return;
    setState(() {
      _photo = bytes;
      _outcome = null;
      _error = null;
      _manual = 0;
    });
  }

  Future<void> _run() async {
    final photo = _photo;
    if (photo == null || _busy) return;
    setState(() {
      _busy = true;
      _error = null;
      _manual = 0;
    });
    try {
      final outcome = await countComponentsAsync(
        CountRequest(photo, minSizeRatio: _ratio.value),
      );
      if (!mounted) return;
      setState(() => _outcome = outcome);
    } catch (error) {
      if (!mounted) return;
      setState(() {
        _error = error is CountException ? error.message : '数不出来：$error';
      });
    } finally {
      if (mounted) setState(() => _busy = false);
    }
  }

  void _toast(String text) {
    ScaffoldMessenger.of(context).showSnackBar(SnackBar(content: Text(text)));
  }

  /// ×N 标签：白字、粗体，字体跟着主题走（别写死 family，浅色/深色都一致）。
  TextStyle _badgeStyle(double size) =>
      (Theme.of(context).textTheme.labelSmall ?? const TextStyle()).copyWith(
        fontSize: size,
        height: 1,
        fontWeight: FontWeight.w700,
        color: Colors.white,
      );

  /// 点照片上的框：取消 / 恢复这一处。位置换算回原图坐标再找最近的框。
  void _toggleAt(Offset local, Size box) {
    final outcome = _outcome;
    if (outcome == null) return;
    final fx = local.dx / box.width;
    final fy = local.dy / box.height;
    final aspect = outcome.aspect; // 高 / 宽
    CountBlob? hit;
    var best = double.infinity;
    for (final blob in outcome.blobs) {
      final dx = (blob.cx - fx).abs();
      final dy = ((blob.cy - fy) * aspect).abs();
      // 小元件的框只有几个像素，给手指留个最小热区。
      final limitX = math.max(blob.halfWidth * 1.25, 0.045);
      final limitY = math.max(blob.halfHeight * 1.25, 0.045);
      if (dx > limitX || dy > limitY) continue;
      final distance = math.sqrt(dx * dx + dy * dy);
      if (distance >= best) continue;
      best = distance;
      hit = blob;
    }
    if (hit == null) return;
    final blob = hit;
    setState(() => blob.included = !blob.included);
  }

  @override
  Widget build(BuildContext context) {
    final outcome = _outcome;
    return Scaffold(
      appBar: AppBar(
        title: Text(
          widget.pn.isEmpty ? '拍照数个数' : '数个数 · ${widget.pn}',
          maxLines: 1,
          overflow: TextOverflow.ellipsis,
        ),
      ),
      body: Column(
        children: [
          if (_busy)
            LinearProgressIndicator(
              minHeight: 2,
              color: AppColors.accent,
              backgroundColor: Colors.transparent,
            ),
          Expanded(
            child: ListView(
              padding: const EdgeInsets.fromLTRB(14, 4, 14, 20),
              children: [
                _photoCard(),
                if (_error != null) ...[
                  const SizedBox(height: 10),
                  _errorCard(_error!),
                ],
                if (outcome != null) ...[
                  const SizedBox(height: 10),
                  _resultCard(outcome),
                ],
                const SizedBox(height: 10),
                _hintCard(),
              ],
            ),
          ),
          if (outcome != null && !_busy) _bottomBar(),
        ],
      ),
    );
  }

  Widget _photoCard() {
    final photo = _photo;
    final outcome = _outcome;
    return SectionCard(
      title: '照片',
      trailing: photo == null
          ? null
          : Row(
              mainAxisSize: MainAxisSize.min,
              children: [
                if (outcome != null) ...[
                  _CountChip(count: _total),
                  TextButton(
                    onPressed: () => _showLarge(outcome),
                    child: const Text('放大看框'),
                  ),
                ],
                TextButton(
                  onPressed: _busy ? null : () => _pick(gallery: true),
                  child: const Text('换一张'),
                ),
              ],
            ),
      child: Column(
        crossAxisAlignment: CrossAxisAlignment.start,
        children: [
          if (photo == null) ...[
            Row(
              children: [
                Expanded(
                  child: FilledButton.tonalIcon(
                    onPressed: _busy ? null : _pick,
                    icon: const Icon(Icons.photo_camera_outlined, size: 18),
                    label: const Text('拍照'),
                  ),
                ),
                const SizedBox(width: 8),
                Expanded(
                  child: OutlinedButton.icon(
                    onPressed: _busy ? null : () => _pick(gallery: true),
                    icon: const Icon(Icons.photo_library_outlined, size: 18),
                    label: const Text('相册'),
                  ),
                ),
              ],
            ),
            const SizedBox(height: 10),
            Text(
              '把元件摊开放在和它颜色反差大的底上（白纸 / 黑防静电垫），'
              '别叠在一起，拍一张就够了。',
              style: TextStyle(fontSize: 12, height: 1.6, color: AppColors.muted),
            ),
          ] else ...[
            _preview(photo, outcome),
            const SizedBox(height: 8),
            Text(
              outcome == null
                  ? '拍好了就点「数一数」，算完会在照片上把每个元件框出来。'
                  : '照片上的绿框就是算进去的元件：点一下框去掉，再点一下加回来。',
              style: TextStyle(fontSize: 12, height: 1.5, color: AppColors.muted),
            ),
            const SizedBox(height: 10),
            Row(
              children: [
                Expanded(
                  child: OutlinedButton.icon(
                    onPressed: _busy ? null : () => _pick(),
                    icon: const Icon(Icons.photo_camera_outlined, size: 18),
                    label: const Text('重拍'),
                  ),
                ),
                const SizedBox(width: 8),
                Expanded(
                  child: FilledButton.icon(
                    onPressed: _busy ? null : _run,
                    icon: const Icon(Icons.filter_center_focus_rounded, size: 18),
                    label: Text(outcome == null ? '数一数' : '重新数'),
                  ),
                ),
              ],
            ),
            if (_busy) ...[
              const SizedBox(height: 8),
              Text(
                '正在手机上算（不联网）…',
                style: TextStyle(fontSize: 12, color: AppColors.muted),
              ),
            ],
          ],
        ],
      ),
    );
  }

  /// 照片 + 检测框。高度受控，但框和图片严格同比例，点哪里就是哪里。
  Widget _preview(Uint8List photo, CountOutcome? outcome) {
    if (outcome == null) {
      // 还没算：按比例裁一版缩略图就够，没有框要对齐。
      return ClipRRect(
        borderRadius: BorderRadius.circular(kRadiusSmall),
        child: Image.memory(
          photo,
          height: 200,
          width: double.infinity,
          fit: BoxFit.cover,
          gaplessPlayback: true,
        ),
      );
    }
    const maxHeight = 340.0;
    return LayoutBuilder(
      builder: (context, constraints) {
        final aspect = outcome.aspect;
        var width = constraints.maxWidth;
        var height = width * aspect;
        if (height > maxHeight) {
          height = maxHeight;
          width = height / aspect;
        }
        return Center(
          child: SizedBox(
            width: width,
            height: height,
            child: Stack(
              children: [
                Positioned.fill(
                  child: ClipRRect(
                    borderRadius: BorderRadius.circular(kRadiusSmall),
                    child: Image.memory(
                      outcome.photo.isNotEmpty ? outcome.photo : photo,
                      fit: BoxFit.fill,
                      gaplessPlayback: true,
                    ),
                  ),
                ),
                Positioned.fill(
                  child: GestureDetector(
                    behavior: HitTestBehavior.opaque,
                    onTapUp: (details) =>
                        _toggleAt(details.localPosition, Size(width, height)),
                    child: CustomPaint(
                      painter: _MarkPainter(
                        blobs: outcome.blobs,
                        accent: AppColors.accent,
                        muted: AppColors.placeholder,
                        labelStyle: _badgeStyle(9),
                      ),
                    ),
                  ),
                ),
              ],
            ),
          ),
        );
      },
    );
  }

  /// 全屏放大核对：框和照片一起缩放，铺满屏幕看细节。
  void _showLarge(CountOutcome outcome) {
    showDialog<void>(
      context: context,
      builder: (context) => Dialog.fullscreen(
        backgroundColor: Colors.black,
        child: Stack(
          children: [
            Positioned.fill(
              child: InteractiveViewer(
                minScale: 1,
                maxScale: 6,
                child: Center(
                  child: AspectRatio(
                    aspectRatio: outcome.width / outcome.height,
                    child: Stack(
                      fit: StackFit.expand,
                      children: [
                        Image.memory(outcome.photo, fit: BoxFit.fill),
                        CustomPaint(
                          painter: _MarkPainter(
                            blobs: outcome.blobs,
                            accent: AppColors.accent,
                            muted: AppColors.placeholder,
                            labelStyle: _badgeStyle(13),
                            strokeWidth: 2.4,
                          ),
                        ),
                      ],
                    ),
                  ),
                ),
              ),
            ),
            SafeArea(
              child: Align(
                alignment: Alignment.topRight,
                child: Row(
                  mainAxisSize: MainAxisSize.min,
                  children: [
                    Padding(
                      padding: const EdgeInsets.only(right: 4),
                      child: Text(
                        '$_total 个',
                        style: const TextStyle(
                          fontSize: 16,
                          fontWeight: FontWeight.w700,
                          color: Colors.white,
                        ),
                      ),
                    ),
                    IconButton(
                      onPressed: () => Navigator.of(context).pop(),
                      icon: const Icon(Icons.close_rounded, color: Colors.white),
                    ),
                  ],
                ),
              ),
            ),
          ],
        ),
      ),
    );
  }

  Widget _errorCard(String message) {
    return Container(
      padding: const EdgeInsets.all(12),
      decoration: BoxDecoration(
        color: AppColors.warnBg,
        borderRadius: BorderRadius.circular(kRadius),
      ),
      child: Column(
        crossAxisAlignment: CrossAxisAlignment.start,
        children: [
          Text(
            message,
            style: TextStyle(fontSize: 12.5, height: 1.5, color: AppColors.text),
          ),
          const SizedBox(height: 6),
          TextButton(
            onPressed: _busy ? null : _run,
            child: const Text('再试一次'),
          ),
        ],
      ),
    );
  }

  Widget _resultCard(CountOutcome outcome) {
    final excluded = outcome.blobs.where((blob) => !blob.included).length;
    return SectionCard(
      title: '数出来',
      child: Column(
        crossAxisAlignment: CrossAxisAlignment.start,
        children: [
          Row(
            crossAxisAlignment: CrossAxisAlignment.end,
            children: [
              Text(
                '$_total',
                style: TextStyle(
                  fontSize: 40,
                  height: 1,
                  fontWeight: FontWeight.w700,
                  color: AppColors.accent,
                ),
              ),
              const SizedBox(width: 4),
              Padding(
                padding: const EdgeInsets.only(bottom: 4),
                child: Text(
                  '个',
                  style: TextStyle(fontSize: 14, color: AppColors.muted),
                ),
              ),
              const Spacer(),
              _StepButton(
                icon: Icons.remove_rounded,
                tooltip: '少一个',
                onTap: () => setState(() => _manual--),
              ),
              const SizedBox(width: 6),
              _StepButton(
                icon: Icons.add_rounded,
                tooltip: '多一个',
                onTap: () => setState(() => _manual++),
              ),
            ],
          ),
          const SizedBox(height: 6),
          Text(
            _breakdown(outcome, excluded),
            style: TextStyle(fontSize: 12, height: 1.6, color: AppColors.muted),
          ),
          const SizedBox(height: 12),
          Row(
            children: [
              Text(
                '多算',
                style: TextStyle(fontSize: 11, color: AppColors.muted),
              ),
              Expanded(
                child: ValueListenableBuilder<double>(
                  valueListenable: _ratio,
                  builder: (context, value, _) => Slider(
                    value: value,
                    min: _minRatio,
                    max: _maxRatio,
                    divisions: 15,
                    label: '门槛 ${(value * 100).round()}%',
                    activeColor: AppColors.accent,
                    onChanged: _busy
                        ? null
                        : (next) => _ratio.value = next,
                    // 拖完才重算：一遍要几十到几百毫秒，别每帧都算。
                    onChangeEnd: (_) => _run(),
                  ),
                ),
              ),
              Text(
                '少算',
                style: TextStyle(fontSize: 11, color: AppColors.muted),
              ),
            ],
          ),
          Text(
            '小东西被当成元件就往「少算」拖；漏掉小的就往「多算」拖。'
            '用时 ${outcome.elapsed.inMilliseconds} ms，全程在本机算。',
            style: TextStyle(fontSize: 11, height: 1.5, color: AppColors.placeholder),
          ),
          if (outcome.notes.isNotEmpty) ...[
            const SizedBox(height: 10),
            for (final note in outcome.notes)
              Padding(
                padding: const EdgeInsets.only(bottom: 4),
                child: Text(
                  '· $note',
                  style: TextStyle(
                    fontSize: 11.5,
                    height: 1.55,
                    color: AppColors.placeholder,
                  ),
                ),
              ),
          ],
        ],
      ),
    );
  }

  String _breakdown(CountOutcome outcome, int excluded) {
    final parts = <String>['自动 $_autoCount 个'];
    if (excluded > 0) parts.add('已去掉 $excluded 处');
    if (_manual != 0) parts.add('手动 ${_manual > 0 ? '+' : ''}$_manual');
    return parts.join(' · ');
  }

  Widget _hintCard() {
    return SectionCard(
      title: '拍摄要点',
      child: Text(
        '· 同一张照片里放同一种封装（大小要一致），摊开、别叠太高，横着竖着都算；\n'
            '· 底要反差大：深色元件放白纸，浅色元件放黑垫，别用反光桌面；\n'
            '· 光要匀，别开闪光灯直怼，也别让手机投下大片影子；\n'
            '· 拍得近一点更准：元件在照片里至少要有十来像素宽；\n'
            '· 装在盒子 / 袋子里对着拍也行（会先找容器内部再数），但叠得超过一半'
            '就只剩轮廓能看出几颗，数不准时点框手工改，或者摊开重拍。',
        style: TextStyle(fontSize: 12, height: 1.65, color: AppColors.muted),
      ),
    );
  }

  Widget _bottomBar() {
    return SafeArea(
      top: false,
      child: Container(
        padding: const EdgeInsets.fromLTRB(14, 8, 14, 10),
        decoration: BoxDecoration(
          color: AppColors.bg,
          border: Border(top: BorderSide(color: AppColors.line, width: 0.5)),
        ),
        child: SizedBox(
          width: double.infinity,
          child: FilledButton(
            onPressed: _total > 0 ? () => Navigator.of(context).pop(_total) : null,
            child: Text(_total > 0 ? '填入数量 · $_total' : '先数出个数'),
          ),
        ),
      ),
    );
  }
}

/// ±1 小方钮。
class _StepButton extends StatelessWidget {
  const _StepButton({
    required this.icon,
    required this.tooltip,
    required this.onTap,
  });

  final IconData icon;
  final String tooltip;
  final VoidCallback onTap;

  @override
  Widget build(BuildContext context) {
    return Tooltip(
      message: tooltip,
      child: Material(
        color: AppColors.lineSoft,
        borderRadius: BorderRadius.circular(8),
        child: InkWell(
          onTap: onTap,
          borderRadius: BorderRadius.circular(8),
          child: SizedBox(
            width: 38,
            height: 34,
            child: Icon(icon, size: 18, color: AppColors.text),
          ),
        ),
      ),
    );
  }
}

/// 照片上的检测框：算进去的是绿色圆角框，点掉的是灰框加斜杠；粘在一起的标 ×N。
class _MarkPainter extends CustomPainter {
  _MarkPainter({
    required this.blobs,
    required this.accent,
    required this.muted,
    required this.labelStyle,
    this.strokeWidth = 1.6,
  });

  final List<CountBlob> blobs;
  final Color accent;
  final Color muted;

  /// ×N 小标签的字号 / 字体（跟着主题走，别写死字体）。
  final TextStyle labelStyle;
  final double strokeWidth;

  @override
  void paint(Canvas canvas, Size size) {
    for (final blob in blobs) {
      final center = Offset(blob.cx * size.width, blob.cy * size.height);
      // 框按**宽度**归一化，宽高比不会变形；小元件给个最小可见尺寸。
      final boxWidth = math.max(blob.halfWidth * 2 * size.width, 9.0);
      final boxHeight = math.max(blob.halfHeight * 2 * size.width, 9.0);
      final rect = Rect.fromCenter(
        center: center,
        width: boxWidth,
        height: boxHeight,
      ).inflate(strokeWidth);
      final rrect = RRect.fromRectAndRadius(rect, const Radius.circular(2.5));
      if (blob.included) {
        canvas.drawRRect(
          rrect,
          Paint()..color = accent.withValues(alpha: 0.18),
        );
        canvas.drawRRect(
          rrect,
          Paint()
            ..color = accent
            ..style = PaintingStyle.stroke
            ..strokeWidth = strokeWidth,
        );
      } else {
        canvas.drawRRect(
          rrect,
          Paint()
            ..color = muted.withValues(alpha: 0.6)
            ..style = PaintingStyle.stroke
            ..strokeWidth = strokeWidth,
        );
        // 一道斜杠表示「这一处不算」。
        canvas.drawLine(
          rect.bottomLeft,
          rect.topRight,
          Paint()
            ..color = muted.withValues(alpha: 0.6)
            ..strokeWidth = strokeWidth,
        );
      }
      if (blob.count > 1 && blob.included) {
        _paintCount(canvas, center, blob.count);
      }
    }
  }

  void _paintCount(Canvas canvas, Offset center, int count) {
    final painter = TextPainter(
      text: TextSpan(text: '×$count', style: labelStyle),
      textDirection: TextDirection.ltr,
    )..layout();
    final rect = Rect.fromCenter(
      center: center,
      width: painter.width + 5,
      height: painter.height + 2.5,
    );
    canvas.drawRRect(
      RRect.fromRectAndRadius(rect, const Radius.circular(3)),
      Paint()..color = Colors.black.withValues(alpha: 0.62),
    );
    painter.paint(
      canvas,
      center - Offset(painter.width / 2, painter.height / 2),
    );
  }

  @override
  bool shouldRepaint(_MarkPainter oldDelegate) => true;
}

/// 压在照片左上角的个数徽标：看框的时候就知道数出来几个。
class _CountChip extends StatelessWidget {
  const _CountChip({required this.count});

  final int count;

  @override
  Widget build(BuildContext context) {
    return Container(
      padding: const EdgeInsets.symmetric(horizontal: 9, vertical: 4),
      decoration: BoxDecoration(
        color: Colors.black.withValues(alpha: 0.62),
        borderRadius: BorderRadius.circular(20),
      ),
      child: Row(
        mainAxisSize: MainAxisSize.min,
        children: [
          const Icon(Icons.center_focus_strong_rounded,
              size: 13, color: Colors.white),
          const SizedBox(width: 4),
          Text(
            '$count 个',
            style: const TextStyle(
              fontSize: 12.5,
              height: 1,
              fontWeight: FontWeight.w700,
              color: Colors.white,
            ),
          ),
        ],
      ),
    );
  }
}
