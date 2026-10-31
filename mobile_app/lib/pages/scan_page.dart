import 'package:flutter/material.dart';
import 'package:mobile_scanner/mobile_scanner.dart';

import '../pair_uri.dart';
import '../theme.dart';

/// 扫电脑面板上的配对二维码。
///
/// 解析成功就带着 [PairTarget] pop 回配对页（由它填地址、码并发起配对）；
/// 解析不了但确实像配对码的，在底部红字提示，相机不停，可以接着扫。
class ScanPage extends StatefulWidget {
  const ScanPage({super.key});

  @override
  State<ScanPage> createState() => _ScanPageState();
}

class _ScanPageState extends State<ScanPage> {
  final _controller = MobileScannerController(
    detectionSpeed: DetectionSpeed.noDuplicates,
  );

  String? _hint;
  String? _lastRaw;
  DateTime? _lastAt;
  bool _done = false;

  @override
  void dispose() {
    _controller.dispose();
    super.dispose();
  }

  Future<void> _retry() async {
    try {
      await _controller.start();
    } on Object {
      // 还是不行：errorBuilder 会继续显示同一段提示。
    }
  }

  void _onDetect(BarcodeCapture capture) {
    if (_done) return;
    for (final barcode in capture.barcodes) {
      final raw = barcode.rawValue;
      if (raw == null || raw.isEmpty) continue;

      final result = parsePairUri(raw);
      if (result.isPair) {
        _done = true;
        Navigator.of(context).pop(result.target);
        return;
      }

      // 同一张码一直在画面里：2 秒内只提示一次，免得底部文字闪。
      final now = DateTime.now();
      final repeated = raw == _lastRaw &&
          _lastAt != null &&
          now.difference(_lastAt!) < const Duration(seconds: 2);
      _lastRaw = raw;
      _lastAt = now;
      if (repeated) continue;

      final message = result.message;
      if (message == null) continue; // 无关二维码：静默继续扫
      if (mounted) setState(() => _hint = message);
    }
  }

  @override
  Widget build(BuildContext context) {
    return Scaffold(
      backgroundColor: Colors.black,
      appBar: AppBar(
        backgroundColor: Colors.black,
        foregroundColor: Colors.white,
        title: const Text('扫码配对'),
      ),
      body: Column(
        children: [
          Expanded(
            child: Stack(
              fit: StackFit.expand,
              children: [
                MobileScanner(
                  controller: _controller,
                  onDetect: _onDetect,
                  errorBuilder: (context, error) => _CameraError(
                    error: error,
                    // 用户去系统设置开权限再回来时，不必退出本页重进。
                    onRetry: _retry,
                  ),
                ),
                // 取景框提示：纯装饰，不拦触摸。
                IgnorePointer(
                  child: Center(
                    child: Container(
                      width: 230,
                      height: 230,
                      decoration: BoxDecoration(
                        border: Border.all(color: Colors.white70, width: 2),
                        borderRadius: BorderRadius.circular(kRadius),
                      ),
                    ),
                  ),
                ),
              ],
            ),
          ),
          Container(
            width: double.infinity,
            color: Colors.black,
            padding: const EdgeInsets.fromLTRB(18, 12, 18, 22),
            child: Column(
              crossAxisAlignment: CrossAxisAlignment.stretch,
              children: [
                Text(
                  _hint ?? '把电脑上「手机访问」里的配对二维码放进画面',
                  textAlign: TextAlign.center,
                  style: TextStyle(
                    fontSize: 13,
                    height: 1.5,
                    color: _hint == null ? Colors.white70 : AppColors.warn,
                  ),
                ),
                const SizedBox(height: 6),
                const Text(
                  '扫不了也可以返回手打地址与配对码。',
                  textAlign: TextAlign.center,
                  style: TextStyle(fontSize: 11.5, color: Colors.white38),
                ),
              ],
            ),
          ),
        ],
      ),
    );
  }
}

/// 相机起不来时占住预览区。
///
/// 只给文案、不做「跳系统设置」：那需要额外的包（permission_handler /
/// app_settings），为一个很少走的路径加依赖不值得；系统设置里也没有能直接
/// 打开「本应用权限页」的通用 Intent。
class _CameraError extends StatelessWidget {
  const _CameraError({required this.error, required this.onRetry});

  final MobileScannerException error;
  final Future<void> Function() onRetry;

  @override
  Widget build(BuildContext context) {
    final denied = error.errorCode == MobileScannerErrorCode.permissionDenied;
    return ColoredBox(
      color: Colors.black,
      child: Center(
        child: Padding(
          padding: const EdgeInsets.all(28),
          child: Column(
            mainAxisSize: MainAxisSize.min,
            children: [
              Icon(
                denied ? Icons.no_photography_outlined : Icons.videocam_off_outlined,
                size: 34,
                color: Colors.white54,
              ),
              const SizedBox(height: 12),
              Text(
                denied
                    ? '没有相机权限，去系统设置开启，或手打地址与配对码'
                    : '相机打不开（${error.errorCode.name}），请手打地址与配对码',
                textAlign: TextAlign.center,
                style: const TextStyle(fontSize: 13, height: 1.6, color: Colors.white70),
              ),
              const SizedBox(height: 14),
              TextButton(
                onPressed: () => onRetry(),
                style: TextButton.styleFrom(foregroundColor: Colors.white70),
                child: const Text('再试一次'),
              ),
            ],
          ),
        ),
      ),
    );
  }
}
