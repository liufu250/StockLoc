# 库位管家 手机端（stockloc_mobile）

Flutter 手机 App：本地 SQLite 优先（电脑不在线也能查、能改），联网后与电脑双向同步；
另有**手机直连蓝牙标签打印机**。

## 离线与同步

- 启动**先读本地库进主界面**，不等网络；顶部显示「在线 / 离线 / 同步中」与最后同步时间。
- 首次联网拉 `GET /api/snapshot` 全量灌库，之后拉 `GET /api/changes?since=<HLC>` 增量；
  下拉刷新 / 回前台 / 每 60s 触发，失败按 2→4→8…→60s 退避静默重试。
- 改数量/备注/料号、清空格位、待入库增删改：**先写本地库并立刻反映到 UI**，同时把
  请求体（固定 `intent_id`）写进 `outbox`；联网后按 FIFO 重发，成功用响应里的
  `base.hlc` 更新本地行并清 `dirty`。
- `409 conflict_stale`：不覆盖电脑上的值，本地行标 `conflict=1`，格位页给
  「用我的覆盖（重新取 base 再提交）/ 用对方的」；搜索、库位图、待入库也会标出冲突。
- 401：清 token 与发件箱，保留只读缓存，回配对页（契约 §2.6）。
- 照片本期不缓存：在线才按需取盒子缩略图，离线显示占位。

真服务验收：`flutter test test/offline_e2e_test.dart`（会起 `tool/mobile_test_server.py`，
用临时库副本走「快照 → 断网改一格 → 重启 → 回网同步」，并断言 `ops` / `stock_log` 增加）。

## 构建

```powershell
$env:FLUTTER_STORAGE_BASE_URL="https://storage.flutter-io.cn"
$env:PUB_HOSTED_URL="https://pub.flutter-io.cn"
C:\src\flutter\bin\flutter.bat --no-version-check pub get
C:\src\flutter\bin\flutter.bat --no-version-check analyze
C:\src\flutter\bin\flutter.bat --no-version-check test
C:\src\flutter\bin\flutter.bat --no-version-check build apk --release
```

## 蓝牙标签打印（汉印 HM-T260L）

- 协议：`lib/label/hanma.dart`（每 10 行一条 `GS v 0` + LZO，1=黑；整包前缀 260 个 0 + `GS setp 01`，末尾 `12 0C`）。
- LZO 用纯字面量流（`lzo1xStore`：游程头 + 原始字节 + `11 00 00` 结束标记），
  不移植 LZO1X 匹配器；`lzokay.decompress` 能直接解回，体积比原始位图多约 2%。
- BLE：`lib/label/printer_ble.dart`（分片 `min(180, mtu-3)` 且不小于 20、每 1 KB 与末片带应答、
  等 `dithering_finish`、掉线退避重连 3 次后整张重发）。真机链路在 `lib/label/blue_plus_link.dart`。
- 排版：`lib/label/layout.dart`，几何规则照搬桌面端 `stockloc/ui/label.py`，用系统字体画中文。
- 跨语言自检：`flutter test test/lzo_interop_test.dart` 导出样本，再 `py -3.12 tool/lzo_check.py`
  用 Python 的 `lzokay` 逐字节校验（加 `--render-compare` 还能和桌面端 `render_mono` 比位图）。

### 权限（Android 各版本差异）

| Android 版本 | 需要的权限 | 说明 |
| --- | --- | --- |
| 12+（API 31+） | `BLUETOOTH_SCAN`（带 `neverForLocation`）、`BLUETOOTH_CONNECT` | 扫描结果不用于定位，所以不申请位置权限 |
| 11 及以下（API ≤ 30） | `BLUETOOTH`、`BLUETOOTH_ADMIN`、`ACCESS_FINE_LOCATION`（都带 `maxSdkVersion="30"`） | 系统要求「能扫到 BLE 广播就必须有定位权限」 |

权限被拒时打印页会给出中文提示（“缺少蓝牙权限：请在系统设置里允许本应用的「附近的设备 / 蓝牙」权限”）。
