#!/usr/bin/env bash
# iOS 打包（.ipa）。只能在装了 Xcode 的 macOS 上跑，Windows 打不出来。
#
#   bash tool/build_ios.sh                 # 默认 ad-hoc（装到自己的测试机）
#   bash tool/build_ios.sh development     # 开发者证书
#   bash tool/build_ios.sh app-store       # 上架 / TestFlight
#   bash tool/build_ios.sh unsigned        # 不签名，出未签名 ipa，回 Windows 用
#                                          # Sideloadly / AltStore 自签装机
#
# 签名前先在 Xcode 里给 Runner target 选一次 Team：
#   open ios/Runner.xcworkspace → Runner → Signing & Capabilities
#   → 勾 Automatically manage signing → Team 选自己的账号
# 选完会写进 project.pbxproj，之后每次只用跑这个脚本。
set -euo pipefail
cd "$(dirname "$0")/.."

if ! command -v xcodebuild >/dev/null 2>&1; then
    echo "找不到 xcodebuild：这个脚本只能在装了 Xcode 的 macOS 上跑。" >&2
    exit 1
fi

MODE="${1:-ad-hoc}"
VERSION="$(grep -E '^version:' pubspec.yaml | awk '{print $2}' | cut -d+ -f1)"
OUT="dist/StockLoc-mobile-${VERSION}"

flutter pub get

case "$MODE" in
unsigned)
    # 没有 Apple 开发者账号时的路：Xcode 只编译不签名，退回 Windows 自签。
    flutter build ios --release --no-codesign
    APP="build/ios/iphoneos/Runner.app"
    [ -d "$APP" ] || {
        echo "没有生成 $APP" >&2
        exit 1
    }
    STAGE="$(mktemp -d)"
    mkdir -p "$STAGE/Payload" dist
    cp -R "$APP" "$STAGE/Payload/"
    ZIP="$PWD/$OUT-unsigned.ipa"
    (cd "$STAGE" && zip -qry "$ZIP" Payload)
    rm -rf "$STAGE"
    echo "未签名 ipa：$OUT-unsigned.ipa（Sideloadly / AltStore 自签后装机）"
    ;;
ad-hoc | development | app-store | enterprise)
    flutter build ipa --release --export-method "$MODE"
    IPA="$(find build/ios/ipa -maxdepth 1 -name '*.ipa' | head -n1)"
    [ -n "$IPA" ] || {
        echo "build/ios/ipa 下没有 ipa，看上面 xcodebuild 的报错。" >&2
        exit 1
    }
    mkdir -p dist
    cp "$IPA" "$OUT.ipa"
    echo "ipa：$OUT.ipa"
    ;;
*)
    echo "未知模式：$MODE（unsigned / ad-hoc / development / app-store / enterprise）" >&2
    exit 2
    ;;
esac
