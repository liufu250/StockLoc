#!/usr/bin/env bash
# macOS 打包：PyInstaller 出 .app，再压成 .dmg。只能在 Mac 上跑（Windows 打不了）。
#
#   bash build/build_macos.sh
#
# 可选环境变量：
#   STOCKLOC_SIGN_ID="Developer ID Application: 你的名字 (TEAMID)"
#       真签名（hardened runtime）。不设就做 ad-hoc 签名：本机能开，
#       从网上下载的第一次要在访达里右键「打开」，或
#       xattr -dr com.apple.quarantine /Applications/StockLoc.app
#   STOCKLOC_NOTARY_PROFILE=stockloc
#       notarytool 的 keychain profile 名（xcrun notarytool store-credentials 建），
#       设了就在出 dmg 后自动提交公证并 staple。
set -euo pipefail
cd "$(dirname "$0")/.."

if ! command -v xcodebuild >/dev/null 2>&1; then
    echo "需要 macOS + Xcode 命令行工具（codesign / hdiutil / xcrun）。" >&2
    exit 1
fi
if ! python3 -c 'import PyInstaller' >/dev/null 2>&1; then
    echo "没装 PyInstaller：python3 -m pip install -r requirements.txt pyinstaller" >&2
    exit 1
fi

VERSION="$(python3 -c 'from stockloc import __version__; print(__version__)')"
APP="build/dist-mac/StockLoc.app"
DMG="build/dist-mac/StockLoc-${VERSION}.dmg"
STAGE="build/dist-mac/dmg"

python3 -m PyInstaller --noconfirm --clean \
    --distpath build/dist-mac --workpath build/work-mac build/macos.spec

# 签名（Apple Silicon 上未签名的可执行文件会被内核直接杀掉，ad-hoc 也必须签）。
if [ -n "${STOCKLOC_SIGN_ID:-}" ]; then
    codesign --force --deep --options runtime --timestamp \
        --entitlements build/entitlements.plist --sign "$STOCKLOC_SIGN_ID" "$APP"
else
    codesign --force --deep --sign - "$APP"
fi
codesign --verify --deep --strict "$APP"

rm -rf "$STAGE" "$DMG"
mkdir -p "$STAGE"
cp -R "$APP" "$STAGE/"
ln -s /Applications "$STAGE/Applications"
hdiutil create -volname "库位与 BOM 分析" -srcfolder "$STAGE" -ov -format UDZO "$DMG"
rm -rf "$STAGE"

if [ -n "${STOCKLOC_NOTARY_PROFILE:-}" ]; then
    codesign --force --timestamp --sign "${STOCKLOC_SIGN_ID:?公证必须同时设 STOCKLOC_SIGN_ID}" "$DMG"
    xcrun notarytool submit "$DMG" --keychain-profile "$STOCKLOC_NOTARY_PROFILE" --wait
    xcrun stapler staple "$DMG"
fi

echo
echo "安装包：$DMG（$(du -h "$DMG" | cut -f1)）"
