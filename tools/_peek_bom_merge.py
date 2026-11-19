import io
import json

PATH = r"F:\项目\元件存储\data\exports\乐享100V2.html"


def load_files():
    with io.open(PATH, "r", encoding="utf-8", errors="replace") as f:
        text = f.read()
    idx = text.find("window.files = ")
    start = text.find("{", idx)
    depth = 0
    end = None
    for i in range(start, min(len(text), start + 4_000_000)):
        ch = text[i]
        if ch == "{":
            depth += 1
        elif ch == "}":
            depth -= 1
            if depth == 0:
                end = i + 1
                break
    return json.loads(text[start:end])


def main():
    files = load_files()
    print("keys", list(files.keys()))
    bom = json.loads(files["bom_merge"])
    data = json.loads(bom["data"])
    print("data keys", list(data.keys()))
    print("file_info", data.get("file_info"))
    groups = data["designator_info"]
    print("designator_info len", len(groups))
    for g in groups:
        print(
            "group name=", repr(g.get("name")),
            "sets=", [s.get("name") for s in (g.get("set") or [])],
            "top", len(g.get("top") or []),
            "bottom", len(g.get("bottom") or []),
        )
        sample_top = (g.get("top") or [None])[0]
        if sample_top:
            print("   top keys", sorted(sample_top.keys()))
            print("   top sample", {k: sample_top[k] for k in ("des", "pick_index", "bom_index") if k in sample_top})
    # verify the UniqueID formula
    print("--- computed ids (first group) ---")
    g = groups[0]
    for s in g.get("set") or []:
        for layer, key, prefix in (("top", "top", "T"), ("bottom", "bottom", "B")):
            arr = g.get(key) or []
            print(" ", s["name"], prefix, "count", len(arr),
                  "first ids", [f"{prefix}-{s['name']}-{i+1}" for i in range(min(3, len(arr)))],
                  "first des", [arr[i].get("des") for i in range(min(3, len(arr)))])


if __name__ == "__main__":
    main()
