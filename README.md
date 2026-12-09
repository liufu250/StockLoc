# 库位与 BOM 分析（StockLoc）

本地桌面程序（Qt / PySide6）：用盒子照片建库位，按料号查格子，再拿 BOM 算缺料、标出库位和采购清单。
配套 Flutter 手机端：看板子库、接着焊、拍照入库。

## 功能

- **库存**：盒子 / 格位 / 物料；即时搜索、库位图（缩放平移、拖拽、撤销）、变动记录（按批折叠、整批撤销）
- **识图**：照片自动找盒角、拉直、转正；离线 OCR 或 AI 识图逐格对照确认后才写库，不静默写入
- **备料**：多层级 BOM 导入、库存匹配、缺口采购单、AI 解析格式混乱的表格
- **板子库**：每份 BOM 一份档案，带 3D 版图 / 制版 Gerber / 坐标文件；Gerber 出板形，立创离线 Html 出真 3D
- **焊接**：内嵌立创在线 EDA，焊接页注入「元件位置」列；勾选已焊接按用量扣库存；机贴 / 手贴双模式
- **待入库 / 待购买 / 购买订单入库**：订单（立创、淘宝）解析入库；立创商城阶梯价、找最便宜、淘宝询价与实付
- **首页装配台**：每块板一张卡，备料 → 待购买 → 待入库 → 元件盒 → 焊接 五步勾选
- **标签打印**：默认 20 × 15 mm，蓝牙（汉印 HM-T260L）/ USB
- **同步与更新**：WebDAV（坚果云）多设备同步板子库、焊接进度、板图；三端统一 `update.json` 在线更新

## 快速开始

Windows：

```powershell
py -3.12 -m pip install -r requirements.txt
py main.py            # 正式库 data/stock.db
py main.py --demo     # 示例库 data/demo.db，不碰正式数据
```

也可以双击 `start.bat`。macOS 需要 Python 3.10+（推荐 3.12）：

```bash
python3.12 -m venv .venv
.venv/bin/python -m pip install -r requirements.txt
.venv/bin/python main.py --demo
```

之后双击 `start.command`。依赖：PySide6（含 Addons / WebEngine）、openpyxl、bleak、lzokay、opencv-python-headless；焊接页的 GPU 3D 建议再装 `qtwebview2`，没装会退回 Qt WebEngine。

## 目录

```
main.py          入口
stockloc/        桌面端源码（ui/ 界面、dav/ 同步、gerber 与 3D、mobile/ 手机接口）
mobile_app/      Flutter 手机端
tests/           单元测试（一律无头，不弹窗）
tools/           构建、发布、录库、宣传脚本
docs/            发布更新、同步方案、手机 API 契约、使用说明
data/            运行时数据（库、缓存、照片），不进 git
```

## 测试

```powershell
py run_tests.py                    # 全量，约 3–5 分钟
py run_tests.py test_box_thumb     # 单个模块
```

## 打包与更新

- Windows：`build/build.bat` 走 `build/stockloc.spec`（PyInstaller）+ `build/setup.iss`（Inno Setup）
- macOS：`bash build/build_macos.sh` → `build/dist-mac/`，可换 Developer ID 签名、自动公证
- 三端更新清单 `update.json`：`py tools/release.py --version 1.2.0 --notes "…"`，细节见 [docs/发布更新.md](docs/发布更新.md)

## 数据与备份

`data/stock.db` 是 SQLite（盒子 / 格位 / 物料 / BOM / 板子库 / 焊接进度），`data/photos/` 存盒子照片。
备份直接复制 `data/` 文件夹；删库即重置。

## 更多

每个页面怎么用、识图与打印规则、同步与 3D 的实现细节、参数取舍，都在 [docs/使用说明.md](docs/使用说明.md)。
同步方案见 [docs/同步方案.md](docs/同步方案.md)，手机接口见 [docs/手机API契约.md](docs/手机API契约.md)。
