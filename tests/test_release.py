"""三端统一清单 + 一键发布脚本：纯逻辑部分（不发网络请求）。

覆盖四件事：

1. ``platforms`` 各平台能被解析、校验、取包；
2. 顶层扁平字段缺省时由 ``platforms.windows`` 补齐（旧客户端兼容）；
3. 发布脚本按产物拼清单时，url / size / sha256 / version_code 都对得上；
4. 发布脚本的 dry-run 不写盘、不联网。
"""

try:  # 无头 + 禁弹窗（tests/support.py）
    import tests.support  # noqa: F401
except ImportError:
    import support  # noqa: F401

import hashlib
import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from stockloc import __version__, release, update


def _pkg_url(name: str, tag: str = "v1.2.0") -> str:
    return f"https://gitee.com/lfsm66/YuanJianCunChu/releases/download/{tag}/{name}"


EXE = _pkg_url("StockLoc-Setup-1.2.0.exe")
DMG = _pkg_url("StockLoc-1.2.0.dmg")
APK = _pkg_url("app-29.apk")


def _three_platform_body() -> dict:
    return {
        "version": "1.2.0",
        "notes": "三端一起发",
        "channels": {"stable": "1.2.0"},
        "platforms": {
            "windows": {
                "version": "1.2.0",
                "kind": "exe",
                "size": 100,
                "sha256": "a" * 64,
                "url": EXE,
            },
            "macos": {
                "version": "1.2.0",
                "kind": "dmg",
                "size": 200,
                "sha256": "b" * 64,
                "url": DMG,
            },
            "android": {
                "version": "1.2.1",
                "version_code": 29,
                "kind": "apk",
                "size": 300,
                "sha256": "c" * 64,
                "url": APK,
            },
        },
    }


class PlatformManifestTest(unittest.TestCase):
    def test_three_platforms_parse(self):
        manifest = update.parse_manifest(json.dumps(_three_platform_body()))
        self.assertEqual(sorted(manifest.platforms), ["android", "macos", "windows"])
        win = manifest.package_for("windows")
        mac = manifest.package_for("macos")
        apk = manifest.package_for("android")
        self.assertEqual((win.url, win.size, win.kind), (EXE, 100, "exe"))
        self.assertEqual((mac.url, mac.size, mac.kind), (DMG, 200, "dmg"))
        self.assertEqual((apk.url, apk.version_code), (APK, 29))

    def test_flat_fields_filled_from_windows_package(self):
        body = _three_platform_body()
        body.pop("version")
        manifest = update.parse_manifest(json.dumps(body))
        self.assertEqual(manifest.version, "1.2.0")
        self.assertEqual(manifest.url, EXE)
        self.assertEqual(manifest.size, 100)
        self.assertEqual(manifest.sha256, "a" * 64)
        self.assertTrue(manifest.published)

    def test_missing_platform_is_not_an_error(self):
        body = _three_platform_body()
        body["platforms"].pop("macos")
        manifest = update.parse_manifest(json.dumps(body))
        self.assertIsNone(manifest.package_for("macos"))
        self.assertIsNotNone(manifest.package_for("windows"))

    def test_old_flat_manifest_still_works(self):
        body = {
            "version": "0.3.0",
            "size": 10,
            "sha256": "d" * 64,
            "url": _pkg_url("StockLoc-Setup-0.3.0.exe", "v0.3.0"),
        }
        manifest = update.parse_manifest(json.dumps(body))
        package = manifest.package_for("windows")
        self.assertIsNotNone(package)
        self.assertEqual(package.kind, "exe")
        # 旧清单里没有 mac 包，mac 客户端会提示「还没有这个平台的安装包」
        self.assertIsNone(manifest.package_for("macos"))

    def test_platform_key_aliases(self):
        self.assertEqual(update.platform_key("win32"), "windows")
        self.assertEqual(update.platform_key("darwin"), "macos")
        self.assertEqual(update.platform_key("APK"), "android")
        self.assertEqual(update.platform_key("macos"), "macos")

    def test_has_update_compares_versions(self):
        manifest = update.parse_manifest(json.dumps(_three_platform_body()))
        self.assertTrue(manifest.has_update("windows", "1.1.0"))
        self.assertFalse(manifest.has_update("windows", "1.2.0"))
        self.assertFalse(manifest.has_update("windows", "1.3.0"))

    def test_has_update_uses_version_code_for_android(self):
        manifest = update.parse_manifest(json.dumps(_three_platform_body()))
        self.assertTrue(manifest.has_update("android", current_code=28))
        self.assertFalse(manifest.has_update("android", current_code=29))

    def test_bad_platform_entries_are_rejected(self):
        cases = [
            {"url": EXE, "size": 1, "sha256": ""},  # url 有但 sha 空
            {"url": EXE, "size": 0, "sha256": "a" * 64},  # 缺 size
            {"url": "https://evil.example.com/x.exe", "size": 1, "sha256": "a" * 64},
            {"url": _pkg_url("x.zip"), "size": 1, "sha256": "a" * 64},  # 类型不对
            {"url": EXE, "size": -1, "sha256": "a" * 64},
        ]
        for entry in cases:
            body = {"version": "1.2.0", "platforms": {"windows": dict(entry)}}
            with self.subTest(entry=entry):
                with self.assertRaises(update.UpdateError):
                    update.parse_manifest(json.dumps(body))

    def test_android_version_code_validation(self):
        body = _three_platform_body()
        body["platforms"]["android"]["version_code"] = "abc"
        with self.assertRaises(update.UpdateError):
            update.parse_manifest(json.dumps(body))

    def test_template_file_parses(self):
        path = Path(__file__).resolve().parent.parent / "update.json"
        manifest = update.parse_manifest(path.read_bytes())
        self.assertEqual(manifest.version, __version__)
        self.assertFalse(manifest.published)
        self.assertEqual(sorted(manifest.platforms), ["android", "macos", "windows"])
        for platform in ("windows", "macos", "android"):
            self.assertIsNone(manifest.package_for(platform))


class BuildManifestTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.files = {}
        for name, payload in (
            ("StockLoc-Setup-1.2.0.exe", b"MZ" + b"e" * 100),
            ("StockLoc-1.2.0.dmg", b"dmg" + b"m" * 200),
            ("app-29.apk", b"PK" + b"a" * 300),
        ):
            path = self.root / name
            path.write_bytes(payload)
            self.files[name] = path

    def tearDown(self):
        self.tmp.cleanup()

    def _artifacts(self):
        return {
            update.PLATFORM_WINDOWS: release.Artifact(
                update.PLATFORM_WINDOWS, self.files["StockLoc-Setup-1.2.0.exe"], "1.2.0"
            ),
            update.PLATFORM_MACOS: release.Artifact(
                update.PLATFORM_MACOS, self.files["StockLoc-1.2.0.dmg"], "1.2.0"
            ),
            update.PLATFORM_ANDROID: release.Artifact(
                update.PLATFORM_ANDROID, self.files["app-29.apk"], "1.2.1", version_code=29
            ),
        }

    def test_manifest_roundtrips_through_parser(self):
        data = release.build_manifest(
            "1.2.0", "说明", self._artifacts(), tag="v1.2.0"
        )
        self.assertEqual(data["version"], "1.2.0")
        self.assertEqual(data["channels"], {"stable": "1.2.0"})
        self.assertEqual(data["url"], _pkg_url("StockLoc-Setup-1.2.0.exe"))
        self.assertEqual(
            data["sha256"],
            hashlib.sha256(self.files["StockLoc-Setup-1.2.0.exe"].read_bytes()).hexdigest(),
        )
        self.assertEqual(data["size"], self.files["StockLoc-Setup-1.2.0.exe"].stat().st_size)

        manifest = update.parse_manifest(json.dumps(data))
        self.assertEqual(sorted(manifest.platforms), ["android", "macos", "windows"])
        self.assertEqual(manifest.package_for("macos").kind, "dmg")
        self.assertEqual(manifest.package_for("android").version_code, 29)
        # 清单能被自己的校验器接受 = 发布出去客户端一定能装上
        for platform in ("windows", "macos", "android"):
            package = manifest.package_for(platform)
            self.assertTrue(package.ready)
            ok, reason = update.verify(
                self._artifacts()[platform].path, package.size, package.sha256
            )
            self.assertTrue(ok, reason)

    def test_missing_platform_leaves_flat_fields_empty(self):
        artifacts = self._artifacts()
        artifacts.pop(update.PLATFORM_WINDOWS)
        data = release.build_manifest("1.2.0", "", artifacts, tag="v1.2.0")
        self.assertEqual(data["url"], "")
        self.assertEqual(data["size"], 0)
        manifest = update.parse_manifest(json.dumps(data))
        self.assertFalse(manifest.published)
        self.assertIsNotNone(manifest.package_for("macos"))

    def test_bad_version_is_rejected(self):
        with self.assertRaises(update.UpdateError):
            release.build_manifest("not-a-version", "", self._artifacts())

    def test_write_manifest_is_utf8_json(self):
        data = release.build_manifest("1.2.0", "中文说明", self._artifacts(), tag="v1.2.0")
        path = release.write_manifest(self.root / "update.json", data)
        text = path.read_text(encoding="utf-8")
        self.assertIn("中文说明", text)
        self.assertEqual(json.loads(text)["version"], "1.2.0")


class CollectTest(unittest.TestCase):
    def test_collect_picks_newest_per_platform(self):
        with tempfile.TemporaryDirectory() as tmp:
            dist = Path(tmp) / "dist"
            mobile = Path(tmp) / "mobile"
            dist.mkdir()
            mobile.mkdir()
            old = dist / "StockLoc-Setup-1.0.0.exe"
            new = dist / "StockLoc-Setup-1.1.0.exe"
            for path in (old, new):
                path.write_bytes(b"x")
            old.touch()
            new.touch()
            (mobile / "app-30.apk").write_bytes(b"apk")

            found = release.collect(dist, mobile)
            self.assertEqual(found[update.PLATFORM_WINDOWS].path.name, "StockLoc-Setup-1.1.0.exe")
            self.assertEqual(found[update.PLATFORM_ANDROID].path.name, "app-30.apk")
            self.assertNotIn(update.PLATFORM_MACOS, found)

    def test_version_guessing(self):
        self.assertEqual(release.guess_version(Path("StockLoc-Setup-1.2.0.exe")), "1.2.0")
        self.assertEqual(
            release.guess_version_name(Path("StockLoc-mobile-1.1.17-universal.apk")), "1.1.17"
        )
        # 版本名不是 versionCode，认不出就返回 0，绝不瞎猜
        self.assertEqual(
            release.guess_version_code(Path("StockLoc-mobile-1.1.17.apk")), 0
        )

    def test_release_asset_url_is_repo_restricted(self):
        url = release.release_asset_url("lfsm66/YuanJianCunChu", "v1.2.0", "a b.exe")
        self.assertTrue(url.startswith("https://gitee.com/lfsm66/YuanJianCunChu/releases/download/v1.2.0/"))
        self.assertIn("a%20b.exe", url)
        # 生成的地址必须通过电脑端的安全检查
        update.check_download_url(url, "lfsm66/YuanJianCunChu")


class ReleaseScriptTest(unittest.TestCase):
    """跑 tools/release.py 的 dry-run，确认不落盘、不联网。"""

    def test_dry_run_writes_nothing(self):
        import importlib.util

        script = Path(__file__).resolve().parent.parent / "tools" / "release.py"
        spec = importlib.util.spec_from_file_location("stockloc_release_cli", script)
        module = importlib.util.module_from_spec(spec)
        assert spec.loader is not None
        spec.loader.exec_module(module)

        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / "update.json"
            dist = Path(tmp) / "dist"
            dist.mkdir()
            (dist / "StockLoc-Setup-1.2.0.exe").write_bytes(b"MZ" + b"x" * 64)
            with mock.patch.object(release, "_request") as request:
                code = module.main(
                    [
                        "--version", "1.2.0",
                        "--dry-run",
                        "--out", str(out),
                        "--dist", str(dist),
                        "--mobile-dist", str(Path(tmp) / "mobile"),
                        "--app-dist", str(Path(tmp) / "app_dist"),
                    ]
                )
            request.assert_not_called()
            self.assertEqual(code, 0)
            self.assertFalse(out.exists())
            self.assertFalse((Path(tmp) / "app_dist").exists())

    def test_no_artifacts_is_an_error(self):
        import importlib.util

        script = Path(__file__).resolve().parent.parent / "tools" / "release.py"
        spec = importlib.util.spec_from_file_location("stockloc_release_cli2", script)
        module = importlib.util.module_from_spec(spec)
        assert spec.loader is not None
        spec.loader.exec_module(module)

        with tempfile.TemporaryDirectory() as tmp:
            code = module.main(
                [
                    "--version", "1.2.0",
                    "--dry-run",
                    "--dist", str(Path(tmp) / "dist"),
                    "--mobile-dist", str(Path(tmp) / "mobile"),
                ]
            )
            self.assertEqual(code, 2)


if __name__ == "__main__":
    unittest.main()
