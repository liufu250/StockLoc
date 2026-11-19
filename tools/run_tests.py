"""跑全部单元测试：``py -3.12 tools/run_tests.py``（可选参数透传给 unittest）。

默认用离屏 Qt，且在 Windows 沙箱/受限账户下把 ``tempfile.mkdtemp`` 换成一个
普通的 ``os.makedirs``：Python 自带的实现会用 ``mode=0o700`` 建目录，在
Windows 上等于把继承来的 ACE 全删掉，之后连本进程都写不进去，测试会集体报
"unable to open database file"。这里只影响临时目录权限，不改测试语义。
"""

from __future__ import annotations

import os
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def relax_tempdir() -> None:
    """让 mkdtemp 用默认权限建目录（Windows 沙箱下必须）。"""
    if sys.platform != "win32":
        return
    original = tempfile.mkdtemp

    def mkdtemp(suffix=None, prefix=None, dir=None):
        base = dir or tempfile.gettempdir()
        name = os.path.join(
            base,
            (prefix or tempfile.gettempprefix()) + next(tempfile._get_candidate_names()) + (suffix or ""),
        )
        os.makedirs(name, exist_ok=True)
        return name

    tempfile.mkdtemp = mkdtemp
    tempfile._orig_mkdtemp = original  # 留个后路，方便排查


def main(argv: list[str] | None = None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    relax_tempdir()
    sys.path.insert(0, str(ROOT))
    verbosity = 1 if "-v" in argv else 2
    # 位置参数是模块名（可省略 tests. 前缀），不带就全跑。
    names = [a for a in argv if not a.startswith("-")]
    argv = [a for a in argv if a != "-v"]
    loader = unittest.TestLoader()
    if names:
        suite = unittest.TestSuite()
        for name in names:
            module = name if name.startswith("tests.") else f"tests.{name}"
            suite.addTests(loader.loadTestsFromName(module))
    else:
        suite = loader.discover(str(ROOT / "tests"), top_level_dir=str(ROOT))
    runner = unittest.TextTestRunner(verbosity=verbosity)
    result = runner.run(suite)
    return 0 if result.wasSuccessful() else 1


if __name__ == "__main__":
    raise SystemExit(main())
