"""测试入口：跑完直接 ``os._exit``，绕开 Qt 在 macOS 上的析构崩溃。

用法：

    python run_tests.py                      # 全量（等价于 unittest discover -s tests）
    python run_tests.py tests.test_box_thumb # 单个模块

为什么要单独一个入口：PySide6 / Qt 6.12 在 macOS 上解释器收尾时会偶发
``QObject: shared QObject was deleted directly`` 然后 SIGSEGV / SIGBUS
（退出码 134/138/139）。测试本身是跑完并且结果正确的，坏掉的只是退出码，
CI 会因此判红。这里在拿到结果后立刻 ``os._exit``，跳过解释器销毁 Qt 对象那一步；
Windows 上走同一条路也没副作用。
"""

from __future__ import annotations

import os
import sys
import unittest


def _suite(argv: list[str]) -> unittest.TestSuite:
    loader = unittest.TestLoader()
    if not argv:
        return loader.discover("tests")
    # 允许写 test_box_thumb 这种短名（和 discover 里的模块名一致）。
    names = [name if "." in name else f"tests.{name}" for name in argv]
    return unittest.TestSuite(loader.loadTestsFromName(name) for name in names)


def main(argv: list[str] | None = None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    try:
        suite = _suite(argv)
    except Exception as exc:  # noqa: BLE001 - 模块名写错时给一句人话
        print(f"加载测试失败：{exc}", file=sys.stderr)
        return 2
    result = unittest.TextTestRunner(verbosity=2).run(suite)
    code = 0 if result.wasSuccessful() else 1
    sys.stdout.flush()
    sys.stderr.flush()
    # 这里必须硬退出：正常返回会走到解释器收尾，Qt 对象销毁时可能把进程打崩。
    os._exit(code)


if __name__ == "__main__":
    main()
