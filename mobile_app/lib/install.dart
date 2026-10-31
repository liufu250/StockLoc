import 'dart:io';

import 'package:flutter/services.dart';
import 'package:open_filex/open_filex.dart';

import 'update.dart';

/// 把下载好的 APK 交给系统安装器。
///
/// 「安装未知应用」从 Android 8.0 起是按应用单独授权的开关，open_filex 不管这个，
/// 所以查询开关状态、跳到系统授权页这两步走下面这条原生通道（MainActivity.kt）。
class ApkInstaller {
  static const _channel = MethodChannel('cn.stockloc.stockloc_mobile/install');

  /// 本应用是否已被允许安装未知应用。Android 8.0 以下没有这个开关，原生侧直接返回 true。
  Future<bool> canInstallPackages() async =>
      await _channel.invokeMethod<bool>('canInstall') ?? false;

  /// 打开系统设置里的「安装未知应用 → 库位管家」页面。
  Future<void> openInstallSettings() async =>
      _channel.invokeMethod<void>('openSettings');

  /// 交给系统安装器。open_filex 用 FileProvider 把缓存目录里的 APK 变成
  /// `content://…` 再发 `ACTION_VIEW`（`application/vnd.android.package-archive`），
  /// 直接 `file://` 会在 Android 7.0+ 撞 `FileUriExposedException`。
  Future<void> install(File apk) async {
    final result = await OpenFilex.open(
      apk.path,
      type: 'application/vnd.android.package-archive',
    );
    if (result.type == ResultType.done) return;
    throw UpdateException('open_failed', switch (result.type) {
      ResultType.fileNotFound => '安装包不见了（缓存可能被系统清理了），请重新下载。',
      ResultType.noAppToOpen => '手机上没有能安装 APK 的组件，请在文件管理器里手动打开。',
      ResultType.permissionDenied => '系统不允许读取这个安装包，请重新下载。',
      _ => '打不开安装包：${result.message}',
    });
  }
}
