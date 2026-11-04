import 'package:flutter/foundation.dart';
import 'package:flutter/services.dart';

/// 触感反馈的统一入口：**只允许在手势回调里调一次**，并且 150ms 内重复调用
/// 直接忽略。
///
/// 为什么收口：真机上出现过「点一行元件 → 界面卡住 + 马达连震」。页面的重建
/// 循环（比如 3D 回传又把选中推回页面）一旦把 `HapticFeedback` 带上，就会每
/// 一帧震一次。这里两层保险：
/// 1. 只从这里发，方便审计（全仓唯一 `HapticFeedback.*` 调用点）；
/// 2. 节流 150ms —— 就算外面还有循环，也最多每秒 6～7 次，不会连震。
enum HapticKind {
  /// 选中 / 切页签这类轻反馈。
  selection,

  /// 进二级页、完成一组这类更重的操作。
  light,
}

DateTime _last = DateTime.fromMillisecondsSinceEpoch(0);

/// 手指点了东西：触发一次触感（150ms 节流）。
void tapHaptic([HapticKind kind = HapticKind.selection]) {
  final now = DateTime.now();
  if (now.difference(_last).inMilliseconds < 150) return;
  _last = now;
  switch (kind) {
    case HapticKind.selection:
      HapticFeedback.selectionClick();
    case HapticKind.light:
      HapticFeedback.lightImpact();
  }
}

/// 测试用：把节流窗口清掉（每个用例从「上一次是远古」开始）。
@visibleForTesting
void resetHapticThrottle() {
  _last = DateTime.fromMillisecondsSinceEpoch(0);
}
