# -*- mode: python ; coding: utf-8 -*-
# macOS 打包配置：bash build/build_macos.sh
# 只能在 Mac 上执行（PyInstaller 不支持跨系统打包）。
import os
import re

root = os.path.abspath(os.path.join(SPECPATH, ".."))

# 版本号只有 stockloc/__init__.py 一个来源，别在这里写死。
_version_text = open(
    os.path.join(root, "stockloc", "__init__.py"), encoding="utf-8"
).read()
version = re.search(r'__version__\s*=\s*"([^"]+)"', _version_text).group(1)

# 放了 build/StockLoc.icns 就用，没有就用默认图标。
_icon = os.path.join(SPECPATH, "StockLoc.icns")
icon = _icon if os.path.exists(_icon) else None

hiddenimports = [
    # 离线识图（macOS Vision，见 stockloc/ocr.py）
    "objc",
    "objc._convenience",
    "Foundation",
    "CoreFoundation",
    "Quartz",
    "Vision",
]

a = Analysis(
    [os.path.join(root, "main.py")],
    pathex=[root],
    binaries=[],
    datas=[(os.path.join(root, "stockloc", "ui", "fab_assets"), "stockloc/ui/fab_assets")],
    hiddenimports=hiddenimports,
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    # Windows 专用依赖不打包
    excludes=["winrt", "qtwebview2", "tkinter", "tests"],
    noarchive=False,
)

pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name="StockLoc",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    console=False,
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
)

coll = COLLECT(
    exe,
    a.binaries,
    a.datas,
    strip=False,
    upx=False,
    name="StockLoc",
)

app = BUNDLE(
    coll,
    name="StockLoc.app",
    icon=icon,
    bundle_identifier="cn.stockloc.app",
    info_plist={
        "CFBundleDisplayName": "库位与 BOM 分析",
        "CFBundleName": "StockLoc",
        "CFBundleShortVersionString": version,
        "CFBundleVersion": version,
        "NSHighResolutionCapable": True,
        "LSMinimumSystemVersion": "11.0",
        # 蓝牙标签打印（汉印 HM-T260L）；首次连接时系统会弹权限申请。
        "NSBluetoothAlwaysUsageDescription": "连接蓝牙标签打印机，打印库位标签。",
        # 手机端发现电脑：mobile/discovery.py 用 zeroconf 广播 _stockloc._tcp。
        # macOS 15 起局域网访问会单独弹窗，没有这段说明会直接拒绝。
        "NSLocalNetworkUsageDescription": "让同一局域网里的手机发现并连接本机库位管家。",
        "NSBonjourServices": ["_stockloc._tcp"],
    },
)
