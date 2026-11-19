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

## 启动页与图标

- 启动动画在 `lib/splash.dart`：库位格子阵列（3×3，有货浅蓝 / 空格白 / 右上角蓝框=选中）
  静止 0.45s → 镜头推进右上角那格 → 化成一整片底色（总长 1.8s，**不显示文字**）。
  播完由 `SplashScreen.onDone` 回调通知 `_RootSwitch`，不再按固定时长切。
- 启动页放完后**不直接替换页面**：`_RootSwitch` 把它当覆盖层，主界面先在下面排好版、
  画过一帧（`addPostFrameCallback` 里置 `_pageReady`），再用 `AnimatedOpacity` 420ms
  淡出白色。直接 `AnimatedSwitcher` 换页是「白闪 → 直接出主页」，很生硬。
- 动画要等引擎**真的画出 3 帧**再起表（`_waitFrames`）：冷启动第一帧很晚，
  按时间起表会让动画在 1~2 帧里跑完，看起来就是「闪一下再放大」甚至看不到 logo。
  logo 第一帧就是完全不透明（不做淡入），同理。
- 缩放用 painter 里的 `canvas.scale`，**不要**用 `Transform.scale` 放大几十倍：
  后者先光栅化再放大，圆角会糊成团（1.1.14 前踩过）。
- 桌面图标用的还是同一个图形：`android/app/src/main/res/mipmap-*`
  （旧版 `ic_launcher.png` + 自适应 `mipmap-anydpi-v26/ic_launcher.xml` + `ic_launcher_foreground.png`），
  由 `C:\Users\OMEN\AppData\Local\Temp\opencode\gen_icons.py` 批量生成，改图形要两边一起改。
  iOS 用 `py tool/gen_ios_icons.py` 出满幅底色 + 同一份格子的 1024 图标（无 alpha），
  写进 `ios/Runner/Assets.xcassets/AppIcon.appiconset/`。
- 冷启动窗口底色 `@color/splash_bg` 与启动页第一帧一致（浅色白 / 深色卡片色）。
- Android 12+ 的系统启动图不再画图标（`values-v31/styles.xml` 里 `windowSplashScreenAnimatedIcon`
  指向透明的 `@drawable/splash_icon_blank`），否则会先闪一下系统图标再开始 Flutter 的动画。

## 构建

```powershell
$env:FLUTTER_STORAGE_BASE_URL="https://storage.flutter-io.cn"
$env:PUB_HOSTED_URL="https://pub.flutter-io.cn"
C:\src\flutter\bin\flutter.bat --no-version-check pub get
C:\src\flutter\bin\flutter.bat --no-version-check analyze
C:\src\flutter\bin\flutter.bat --no-version-check test
C:\src\flutter\bin\flutter.bat --no-version-check build apk --release
```

### iOS 打包

只能在 **macOS + Xcode** 上出包（`xcodebuild` 没有 Windows 版）：

```bash
bash tool/build_ios.sh              # ad-hoc，装到自己的测试机
bash tool/build_ios.sh app-store    # 上架 / TestFlight
bash tool/build_ios.sh unsigned     # 不签名，出 ipa 回 Windows 用 Sideloadly / AltStore 自签
```

- 第一次先 `open ios/Runner.xcworkspace`，Runner → Signing & Capabilities → 勾
  Automatically manage signing 并选 Team；之后脚本直接用这份配置。
- 产物落在 `dist/StockLoc-mobile-<版本>.ipa`；版本号取自 `pubspec.yaml`（`1.1.17+28`）。
- `ios/` 由 `flutter create --platforms=ios` 生成，Bundle ID `cn.stockloc.stocklocMobile`，
  最低 iOS 15.0。插件全部有 iOS 实现（`nsd_ios` / `webview_flutter_wkwebview` /
  `file_selector_ios` 都在 `pubspec.lock` 里）。
- `Runner/Info.plist` 已按 Android manifest 补齐权限：相机（扫码/拍照）、相册、
  本地网络 + `_stockloc._tcp` Bonjour、蓝牙打印；ATS 放开明文，
  否则连不上电脑端的 `http://192.168.x.x:8761`。
- 设置页的「版本与更新」在 iOS 上只显示当前版本：App 不能自己装 ipa，
  OTA 那段（下载 APK → 交给系统安装器）只对 Android 有用。

## 焊接辅助（1.1.1）

顶部第 4 个选项「焊接」：**上板图 + 下原生清单**。手机自己画清单，不往立创 HTML 里
注入列/样式/DOM（电脑端那条路已废弃）。

### 数据从哪来

| 路径 | 现状 | 说明 |
| --- | --- | --- |
| 系统文件选择器 | **现在唯一能用的** | 把电脑 `data/exports/InteractiveBOM_*.html` 传到手机后选一次；文件会复制到应用私有目录 `weld/<板子 hash>.html`，原文件挪走/删掉都不影响下次打开 |
| 局域网直连电脑 | 已实现，等 PC 侧接口 | 约定 `GET /api/weld/exports`（列表，`{"exports":[{"name","size"}]}`）和 `GET /api/weld/exports/<文件名>`（原始字节），沿用配对 token。当前 PC 版本（≤1.1.0）没有这两个接口，会返回 404，App 会明确提示改走文件选择器 |

取舍：19MB 的 HTML 直连取最省事，但电脑端还没有「取文件」接口；文件选择器多一步拷文件，
却是现在就能用的路径。

### 解析口径

从 HTML 的 `window.files.bom_merge.data` 读 `comp_info` + `designator_info`（不需要渲染页面）：

- 一行 = 一个（立创编号, 封装名）组合，位号分顶层/底层（`innerHTML` 里的 designator 列表）；
- `参数` = 元件 `cm`（回退 `value`），`型号` = `Manufacturer Part`（没有就留空），`封装` = `ft_name`；
- `用量` = 位号个数。真实板 `InteractiveBOM_PCB1_2026-10-30.html` 解析出 **82 行 / 188 个位号**
  （与页面 `check_info.assembler_total_num = 188`、表格「用量」列逐行相加一致）；
- 同一编号不同封装（`C0603` 与 `C0603_NEW`）不合并；缺字段（没有 `comp_info`）也能出行的骨架；
- 还支持 KiCad InteractiveHtmlBom 的 `pcbdata` 作为退路。

与电脑端页面表格的差异（已核对）：

- 页面「器件型号」列是**显示名**（有 `value` 时显示 value，如 `2.4GHz`；没有才显示 MPN），
  手机用 `Manufacturer Part`（如 `ESP32-S3-WROOM-1U-N16R8`），芯片更容易认对；阻容本来就按值匹配，不受影响。
- 页面「位号」单元格里混了「N 个器件 / 详情」链接文字，电脑端的 `split_refs` 在这块板上会丢掉
  每行最后一个位号（C1591 那行 15 个只认到 14 个），PC 内部 `need` 合计 **98**；
  手机直接从内嵌数据取位号，合计 **188**，与页面「用量」列逐行相加、`check_info.assembler_total_num` 一致。

### 匹配

`lib/weld/weld_match.dart` 是 `stockloc/weld.py` 的移植：`norm_token`、`pkg_key`、阻容值归一、
封装别名、型号品牌前缀/包装后缀归一、数字骨架硬闸、候选 Top-3，连 `difflib.SequenceMatcher.ratio()`
也按同样算法实现了。

对拍：`py tests/vectors/build_weld_vectors.py` 生成 `tests/vectors/weld_match_vectors.json`
（真实库存库 144 个库位 + 真实 BOM 82 行 + 24 条构造用例），
`flutter test test/weld_match_vectors_test.dart` 逐条比匹配库位、说明、候选与分数。

已知的唯一差异：Python 里「多个同长度型号主体同时命中」时说明文字用 set 迭代顺序，
Dart 用字典序定死；对拍里这一句按排序后的两个名字比较。其余文字与顺序完全一致。

### 扣库存与恢复

- 勾选 = 已焊 + 从该库位扣这一行用量（`saveSlot` → 本地库立即生效 + 发件箱，允许负库存）；取消则还回去。
- 未匹配的行只有「已焊」标记，不扣库存；候选库位点一下只改「去哪拿料」。
- 按板子（整张 BOM 行 token 的 sha256）把勾选与扣减记录存在本地库 `meta`（`weld.board.<hash>`），
  重开恢复时校验「当前数量 == 扣前值 − 已扣量」，对不上就跳过，绝不重复扣。
- 「开始下一块板」清空勾选，库存保持已扣（与电脑端一致）。

### 板图（3D / 简图）

- 用 `webview_flutter` 打开导入的那份 HTML；和电脑端一样**经本机环回 HTTP 服务**加载
  （`file://` 会挡住页面 fetch，3D 会黑屏），只服务这一份文件。
- 默认不点任何按钮 = 页面自己的「简图」；点右上「3D」用页面自己的模式按钮切换。
  3 秒内没有 canvas 就提示「WebGL 不可用」并退回简图。
- 联动只有三种，且都不改 DOM：点清单行 → 页面 `scrollIntoView` + 点它自己的行单元格；
  点页面行 → capture 监听回传位号、清单高亮；勾选已焊 → 单向驱动原生 checkbox（原生事件不回写）。
- 桥接脚本（`lib/weld/weld_web.dart` 的 `weldBridgeJs`）里没有
  `appendChild/insertBefore/removeChild/innerHTML/style./setAttribute/colgroup`；单测会检查。
- 验收用的 DOM 结构对比：真实 HTML 经本机 HTTP 打开，注入桥前/后元素总数都是 8512、
  结构指纹 hash 都是 `b01cdf8b…`（简图模式 8515，是页面自己切换模式多了 3 个元素）。

### 范围外

不做 PCB 走线图 / Gerber 视图、不往立创页面注入任何东西、不做焊接动画；
板图就是用户导入的那份立创页面本身。

### 推荐焊接顺序

排序模式「推荐顺序」：尺寸秩从小到大（0201 → 0402 → 0603 → 0805 → 1206 → 1210 → 1812 →
2010 → 2512 → 小信号管 → 中等 IC → 大 IC → 插件 → 大件/模块），同秩用量多的先、再按位号自然序；
未匹配的行照常待在自己的秩里。清单左侧显示序号，分组头显示「0402 · 12 颗」。
公制/英制尺寸码互认（`1005→0402`、`1608→0603`…）；`0201` 没有公制别名——公制 `0603`
就是英制 `0201`，但 BOM 里写 `0603` 几乎都是英制 0603，硬合并会把顺序排反。

### 测试

```powershell
py -3.12 tests/vectors/build_weld_vectors.py   # 需要 data/stock.db（真实库）
flutter test test/weld_parse_test.dart test/weld_match_vectors_test.dart `
  test/weld_order_test.dart test/weld_desk_test.dart test/weld_view_test.dart `
  test/weld_page_test.dart test/weld_web_test.dart
```

真实 HTML 的解析测试读 `data/exports/InteractiveBOM_PCB1_2026-10-30.html`（gitignored），
没有这份文件时该条 skip，其余用例用手工构造的同结构 HTML。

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
