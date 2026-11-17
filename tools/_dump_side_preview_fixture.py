"""把真实导出 HTML 里的 window.files 抽成 JSON，给 node 沙箱脚本用。

`load_files(text)` 只解析，供测试直接调用；命令行跑一次会把 files.json /
refs.json 写进 .tmp_test/side_preview，方便手工用 node 调试。
"""

import io
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DEFAULT_HTML = ROOT / "data" / "exports" / "乐享100V2.html"
OUT = ROOT / ".tmp_test" / "side_preview"


def load_files(text: str) -> dict:
    """定位 `window.files = {...}` 并按括号配平取出整段 JSON。"""
    idx = text.find("window.files = ")
    if idx < 0:
        raise RuntimeError("HTML 里没有 window.files")
    start = text.find("{", idx)
    depth = 0
    for i in range(start, len(text)):
        ch = text[i]
        if ch == "{":
            depth += 1
        elif ch == "}":
            depth -= 1
            if depth == 0:
                return json.loads(text[start : i + 1])
    raise RuntimeError("window.files 没找到结尾")


def layer_refs(files: dict) -> dict:
    """按 designator_info 取每层位号（和引擎拼 UniqueID 用的是同一批顺序）。"""
    data = json.loads(json.loads(files["bom_merge"])["data"])
    group = (data.get("designator_info") or [{}])[0]
    return {
        "top": [x["des"] for x in (group.get("top") or [])],
        "bottom": [x["des"] for x in (group.get("bottom") or [])],
    }


def main(argv: list[str]) -> int:
    html = Path(argv[1]) if len(argv) > 1 else DEFAULT_HTML
    if not html.is_file():
        print(f"没有这个文件：{html}")
        return 1
    with io.open(html, "r", encoding="utf-8", errors="replace") as f:
        files = load_files(f.read())
    refs = layer_refs(files)
    OUT.mkdir(parents=True, exist_ok=True)
    (OUT / "files.json").write_text(json.dumps(files), encoding="utf-8")
    (OUT / "refs.json").write_text(json.dumps(refs), encoding="utf-8")
    print("top", len(refs["top"]), "bottom", len(refs["bottom"]))
    print("first top", refs["top"][:3], "first bottom", refs["bottom"][:3])
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
