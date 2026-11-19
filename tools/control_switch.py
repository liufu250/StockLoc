"""改全局开关 ``control.json``：一条命令停用 / 恢复某个功能。

    py tools\\control_switch.py off                 # 停用「焊接」，用默认提示
    py tools\\control_switch.py off --message "本周维护，焊接辅助暂停"
    py tools\\control_switch.py on                  # 恢复
    py tools\\control_switch.py show                # 看现在是什么状态

文件默认写到 ``docs/官网/control.json``，跟官网一起部署；客户端读的是同一份
（地址见 ``stockloc/control.py`` 的 ``DEFAULT_URL``）。
推上去之后：用户重启程序立刻生效，没重启的最多等 6 小时。
"""

from __future__ import annotations

import argparse
import json
import sys
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DEFAULT_FILE = ROOT / "docs" / "官网" / "control.json"
DEFAULT_MESSAGE = "焊接辅助已暂停使用，其他功能不受影响。"


def _now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def load(path: Path) -> dict:
    """读现有文件；没有或读不动就从空白骨架开始。"""
    if not path.is_file():
        return {"schema": 1, "issued": _now(), "features": {}}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        print(f"！{path} 读不出来（{exc}），按空文件重写")
        return {"schema": 1, "issued": _now(), "features": {}}
    if not isinstance(data, dict):
        print(f"！{path} 顶层不是对象，按空文件重写")
        return {"schema": 1, "issued": _now(), "features": {}}
    data.setdefault("schema", 1)
    if not isinstance(data.get("features"), dict):
        data["features"] = {}
    return data


def save(path: Path, data: dict) -> None:
    data["issued"] = _now()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps(data, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )


def _state(data: dict, name: str) -> str:
    item = (data.get("features") or {}).get(name) or {}
    if item.get("enabled", True):
        return "开"
    return "关" + (f"（{item.get('message')}）" if item.get("message") else "")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="切换 control.json 里的功能开关")
    parser.add_argument("action", choices=("off", "on", "show"), help="off 停用 / on 恢复 / show 查看")
    parser.add_argument("--feature", default="weld", help="功能名，默认 weld（焊接辅助）")
    parser.add_argument("--message", default="", help=f"停用时给用户看的提示，默认「{DEFAULT_MESSAGE}」")
    parser.add_argument("--file", default=str(DEFAULT_FILE), help="control.json 路径")
    args = parser.parse_args(argv)

    path = Path(args.file)
    data = load(path)

    if args.action == "show":
        print(f"文件：{path}")
        print(json.dumps(data, ensure_ascii=False, indent=2))
        print(f"\n当前 {args.feature}：{_state(data, args.feature)}")
        return 0

    name = args.feature
    item = data["features"].setdefault(name, {})
    if not isinstance(item, dict):
        item = data["features"][name] = {}
    item["enabled"] = args.action == "on"
    item["message"] = "" if args.action == "on" else (args.message.strip() or DEFAULT_MESSAGE)
    save(path, data)

    print(f"已写 {path}")
    print(f"{name}：{_state(data, name)}")
    print("\n接下来：提交并推送到网站仓库，等部署完成（Pages 一般 1 分钟）。")
    print("客户端重启立刻生效；不重启的最多等 6 小时。")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
