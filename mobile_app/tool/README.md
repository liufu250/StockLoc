# mobile_app/tool — 发布脚本

两个脚本，配合使用：先出包，再把要发的那一个推给桌面端 OTA。

## 1. 出包：`release_apk.ps1`

```powershell
# 全流程：构建 → 按 ABI 输出 → sha256/体积 → 复制到 <repo>/dist → 写 release-summary.json
powershell -ExecutionPolicy Bypass -File mobile_app/tool/release_apk.ps1

# 已经构建过，只重算/重拷（不发 Gradle，秒级）
powershell -ExecutionPolicy Bypass -File mobile_app/tool/release_apk.ps1 -NoBuild

# 输出到别处
powershell -ExecutionPolicy Bypass -File mobile_app/tool/release_apk.ps1 -Dist D:\out -NoBuild
```

- 版本号只从 `pubspec.yaml` 的 `version:` 读，脚本不写版本号（当前 `1.0.8+9`）。
- 产物：`dist/StockLoc-mobile-1.0.8-{arm64-v8a,armeabi-v7a,x86_64}.apk` + `dist/release-summary.json`。
- `release-summary.json` 里每个包的 `version_code` 是**包内真实值**（`--split-per-abi`
  会给每个 ABI 加 1000 的偏移：arm64-v8a = 2009、armeabi-v7a = 1009、x86_64 = 4009）。
- 任一步失败（构建非零、产物缺失）立即非零退出；重复执行覆盖同名文件，幂等。

## 2. 发 OTA：`publish_ota.py`

```powershell
py -3.12 mobile_app/tool/publish_ota.py dist/StockLoc-mobile-1.0.8-arm64-v8a.apk `
    --version-code 2009 --version-name 1.0.8 --notes "按 ABI 拆分"
```

- 真正写文件的是 `stockloc.mobile.ota.AppDist.publish`：拷成 `<dist>/app-2009.apk`，
  原子写 `latest.json`（size/sha256/notes/published_at）。默认 `<dist>` = `data/app_dist/`。
- `--version-code` 必须等于包内 versionCode（脚本会自己读包校验，不一致直接退出 2），
  否则手机按 `versionCode` 比对时不会认为有新版本。
- `--dry-run` 只校验并打印，不写任何文件；`--dist` 可以指向临时目录做演练。
- 一个 version_code 只能对一个包（`app-<code>.apk` 固定文件名），重发同 code 会覆盖。

## 实测体积（Flutter 3.47.9 / mobile_scanner 7.4.3 bundled barcode / AGP 9.1.0）

| 产物 | 字节 | 说明 |
| --- | --- | --- |
| `app-release.apk`（单包，三 ABI） | 71,202,074 | 基线，改动前 `flutter build apk --release` |
| `app-arm64-v8a-release.apk` | 26,079,600 | 24.87 MiB，**推荐发布** |
| `app-armeabi-v7a-release.apk` | 21,867,488 | 20.85 MiB，32 位老机 |
| `app-x86_64-release.apk` | 28,586,350 | 27.26 MiB，模拟器/Chromebook |

拆分的收益就是把另外两个 ABI 的 `libflutter.so/libapp.so/libbarhopper_v3.so` 去掉：
arm64 包只有单包的 36.6%。

## 别的路（都实测过，默认没开）

| 手段 | arm64 包 | 代价 |
| --- | --- | --- |
| 现状（split-per-abi，bundled barcode） | 26,079,600 | 无 |
| `useLegacyPackaging = true`（压缩 .so） | 12,927,388 | 安装时解压，装完占 ~26 MB 私有空间，首启稍慢 |
| `dev.steenbakker.mobile_scanner.useUnbundled=true` | 20,151,555 | 码模型首次扫码联网下载，且**必须有 Google Play 服务**（国产机多没有）→ 不建议 |
| `--target-platform android-arm64`（单包，保留 versionCode 9） | 35,599,360 | 只过滤 Flutter 引擎，插件 .so 仍是三份，不划算 |
| `-Pshrink=false`（关 R8/资源压缩，对照组） | 单包 75,953,341 | 说明 R8 已默认开启并省 ~4.75 MB |

`minSdk=24`（Android 7.0），`targetSdk=36`。

## 注意

- `signingConfig = debug`（模板默认）。同一台机器上重装没问题，换机器签就是不同签名，
  覆盖安装会失败；真要对外发版得配固定 keystore。
- OTA 只发布一个包，所以只能发 arm64。发 2009 之后，之前装 1009 的 32 位老机
  会看到“有更新”但装不上；这类机器不走 OTA，手工装 `-armeabi-v7a` 包。
