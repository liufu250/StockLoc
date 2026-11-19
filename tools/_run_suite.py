"""跑全量测试并把结果写进文件，避免 PowerShell 管道把 stderr 搅乱。"""

import io
import os
import sys
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
os.chdir(ROOT)

OUT = os.path.join(ROOT, ".tmp_test", "suite_result.txt")


def main() -> int:
    loader = unittest.TestLoader()
    suite = loader.discover(os.path.join(ROOT, "tests"), pattern="test_*.py")
    stream = io.StringIO()
    runner = unittest.TextTestRunner(stream=stream, verbosity=0)
    result = runner.run(suite)
    with open(OUT, "w", encoding="utf-8") as f:
        f.write(stream.getvalue())
        f.write("\nfailures=%d errors=%d skipped=%d tests=%d\n" % (
            len(result.failures), len(result.errors),
            len(result.skipped), result.testsRun,
        ))
        for test, tb in result.failures + result.errors:
            f.write("\n=== %s ===\n%s\n" % (test, tb))
    print("failures=%d errors=%d tests=%d" % (
        len(result.failures), len(result.errors), result.testsRun,
    ))
    return 0 if result.wasSuccessful() else 1


if __name__ == "__main__":
    raise SystemExit(main())
