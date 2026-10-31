"""测试包：整个包默认无头运行、禁止弹窗（见 tests/support.py）。

`py -m unittest discover -s tests` 不会导入本文件（discover 把 tests/ 当搜索目录、
把 test_xxx 当顶层模块导入），所以每个测试模块顶部自己也会导入 support；
这里保证 `py -m tests.test_xxx` 这类包内跑法同样生效。
"""

from . import support  # noqa: F401
