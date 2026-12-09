#!/bin/bash
# macOS 打包：PyInstaller 生成 StockLoc.app，再压成 dmg。
#
# 用法：bash tools/build_macos.sh
# 产物：build/dist-mac/StockLoc.app、build/dist-mac/StockLoc-1.0.dmg
#
# 前提：已经按 README 建好 .venv 并装好依赖，另外装 PyInstaller：
#     .venv/bin/python -m pip install pyinstaller
# 打包后数据目录是 ~/Library/Application Support/StockLoc/data/（.app 内不可写）。
set -euo pipefail
cd "$(dirname "$0")/.."

PY="${PY:-.venv/bin/python}"
if [ ! -x "$PY" ]; then
  PY="$(command -v python3)"
fi

if ! "$PY" -c "import PyInstaller" >/dev/null 2>&1; then
  echo "缺少 PyInstaller：$PY -m pip install pyinstaller" >&2
  exit 1
fi

OUT="build/dist-mac"
WORK="build/pyinstaller"
rm -rf "$WORK" "$OUT"
mkdir -p "$WORK" "$OUT"

# 几个模块是函数内延迟导入的，PyInstaller 静态分析看不到，得手动点名：
#   Quartz / Vision / Foundation —— macOS 离线识图（pyobjc）
#   cv2                          —— 照片找盒子四角
#   segno                        —— 手机配对二维码
#   zeroconf / bleak             —— mDNS 广播、蓝牙标签打印
"$PY" -m PyInstaller \
  --noconfirm --clean --windowed \
  --name StockLoc \
  --osx-bundle-identifier com.stockloc.app \
  --distpath "$OUT" \
  --workpath "$WORK" \
  --specpath "$WORK" \
  --hidden-import Quartz \
  --hidden-import Vision \
  --hidden-import Foundation \
  --hidden-import objc \
  --hidden-import cv2 \
  --hidden-import segno \
  --hidden-import zeroconf \
  --hidden-import bleak \
  --add-data "stockloc/ui/fab_assets:stockloc/ui/fab_assets" \
  main.py

APP="$OUT/StockLoc.app"
if [ ! -d "$APP" ]; then
  echo "打包失败：没有生成 $APP" >&2
  exit 1
fi

# 自签（ad-hoc）：不签的话 Apple 芯片上第一次打开会被 Gatekeeper 直接拒绝。
codesign --force --deep --sign - "$APP" >/dev/null 2>&1 || \
  echo "提示：ad-hoc 签名失败，用户需要右键「打开」才能启动。"

hdiutil create -volname "StockLoc" -srcfolder "$APP" -ov -format UDZO \
  "$OUT/StockLoc-1.0.dmg" >/dev/null

echo "完成："
echo "  $APP"
echo "  $OUT/StockLoc-1.0.dmg"
