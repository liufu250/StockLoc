"""手机访问阶段 1：配对码、token、TLS 服务、启停。"""

try:  # 无头 + 禁弹窗（tests/support.py）：discover 与 py -m tests.xxx 两种跑法都覆盖
    import tests.support  # noqa: F401
except ImportError:
    import support  # noqa: F401


import hashlib
import http.client
import json
import socket
import ssl
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from pathlib import Path
from unittest.mock import patch

from stockloc.mobile import discovery as discovery_module
from stockloc.mobile.app import MobileApp
from stockloc.mobile.auth import AuthError, AuthStore
from stockloc.mobile.certs import DEFAULT_HOST, ensure_cert, normalize_host
from stockloc.mobile.discovery import Discovery
from stockloc.store import Store


class FakeClock:
    def __init__(self, now: float = 1_800_000_000.0):
        self.now = now

    def __call__(self) -> float:
        return self.now

    def advance(self, seconds: float) -> None:
        self.now += seconds


class AuthTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path = Path(self.tmp.name) / "mobile_tokens.json"
        self.clock = FakeClock()
        self.auth = AuthStore(self.path, clock=self.clock)

    def test_code_ttl_expires(self):
        code = self.auth.issue_code()
        self.clock.advance(181)
        with self.assertRaises(AuthError) as ctx:
            self.auth.pair(code, "iPhone", "iOS", "192.168.1.5")
        self.assertEqual(ctx.exception.code, "pair_expired")
        self.assertEqual(ctx.exception.status, 401)

    def test_wrong_code_rate_limit(self):
        code = self.auth.issue_code()
        wrong = "000000" if code != "000000" else "111111"
        for _ in range(5):
            with self.assertRaises(AuthError) as ctx:
                self.auth.pair(wrong, "iPhone", "iOS", "192.168.1.5")
            self.assertEqual(ctx.exception.code, "pair_invalid")
        with self.assertRaises(AuthError) as ctx:
            self.auth.pair(wrong, "iPhone", "iOS", "192.168.1.5")
        self.assertEqual(ctx.exception.code, "pair_locked")
        self.assertEqual(ctx.exception.status, 429)

        # 锁 5 分钟；解锁后换新码可以正常配对。
        self.clock.advance(301)
        code = self.auth.issue_code()
        result = self.auth.pair(code, "iPhone", "iOS", "192.168.1.5")
        self.assertTrue(result.token)

    def test_non_ascii_code_is_a_normal_mismatch(self):
        self.auth.issue_code()
        with self.assertRaises(AuthError) as ctx:
            self.auth.pair("中文码", "iPhone", "iOS", "192.168.1.6")
        self.assertEqual(ctx.exception.code, "pair_invalid")

    def test_correct_code_issues_token_once(self):
        code = self.auth.issue_code()
        result = self.auth.pair(code, "iPhone 13", "iOS 17.5", "192.168.1.23")
        self.assertGreater(len(result.token), 40)
        self.assertEqual(len(result.token_id), 8)

        device = self.auth.verify(result.token)
        self.assertIsNotNone(device)
        self.assertEqual(device["name"], "iPhone 13")
        self.assertEqual(device["last_ip"], "192.168.1.23")

        # 一次性：同一个码再换一次就失效。
        with self.assertRaises(AuthError) as ctx:
            self.auth.pair(code, "第二台", "Android", "192.168.1.24")
        self.assertIn(ctx.exception.code, {"pair_invalid", "pair_expired"})

        # 磁盘只有 sha256，没有明文 token。
        raw = self.path.read_text(encoding="utf-8")
        self.assertNotIn(result.token, raw)
        self.assertIn(hashlib.sha256(result.token.encode()).hexdigest(), raw)

    def test_verify_rejects_wrong_and_revoked(self):
        code = self.auth.issue_code()
        result = self.auth.pair(code, "Pixel", "Android 14", "192.168.1.30")
        self.assertIsNone(self.auth.verify("not-a-real-token"))

        self.assertTrue(self.auth.revoke(result.token_id))
        self.assertIsNone(self.auth.verify(result.token))
        self.assertFalse(self.auth.configured)

    def test_corrupt_token_file_is_tolerated(self):
        self.path.write_text("{ 这不是 JSON", encoding="utf-8")
        auth = AuthStore(self.path)
        self.assertIsNone(auth.verify("anything"))
        code = auth.issue_code()
        result = auth.pair(code, "Android", "Android 14", "192.168.1.40")
        self.assertIsNotNone(auth.verify(result.token))

        # 下一次写入会把坏文件替换成合法 JSON。
        payload = json.loads(self.path.read_text(encoding="utf-8"))
        self.assertEqual(payload["v"], 1)
        self.assertEqual(len(payload["devices"]), 1)


class CertTest(unittest.TestCase):
    def test_cert_covers_local_names_and_is_reused(self):
        with tempfile.TemporaryDirectory() as tmp:
            first = ensure_cert(Path(tmp) / "tls")
            self.assertTrue(first.cert.exists())
            self.assertTrue(first.key.exists())
            self.assertIn("127.0.0.1", first.ips)
            self.assertIn("localhost", first.dns)
            self.assertIn(DEFAULT_HOST, first.dns)

            second = ensure_cert(Path(tmp) / "tls")
            self.assertFalse(second.created)

    def test_cert_is_reissued_when_ip_changes(self):
        with tempfile.TemporaryDirectory() as tmp:
            with patch(
                "stockloc.mobile.certs.local_names",
                return_value=(
                    {"localhost", "stockloc.local", "host", "host.local"},
                    {"127.0.0.1", "10.1.2.3"},
                ),
            ):
                first = ensure_cert(Path(tmp) / "tls")
            self.assertIn("10.1.2.3", first.ips)

            with patch(
                "stockloc.mobile.certs.local_names",
                return_value=(
                    {"localhost", "stockloc.local", "host", "host.local"},
                    {"127.0.0.1", "10.9.9.9"},
                ),
            ):
                second = ensure_cert(Path(tmp) / "tls")
            self.assertTrue(second.created)
            self.assertIn("10.9.9.9", second.ips)


class HostNameTest(unittest.TestCase):
    def test_valid_hosts_are_normalized(self):
        cases = [
            ("stockloc.local", "stockloc.local"),
            ("  MyBox.LOCAL.  ", "mybox.local"),
            ("home.arpa", "home.arpa"),
            ("stock-loc.internal", "stock-loc.internal"),
        ]
        for raw, expected in cases:
            self.assertEqual(normalize_host(raw), expected, raw)

    def test_invalid_hosts_fall_back_to_default(self):
        cases = [
            "",
            "   ",
            None,
            "stockloc",  # 没有点
            "192.168.1.5",  # 纯 IP 串
            "10.0.0.1.",
            "1.2.3",
            "..",
            "a..b",
            "bad_host.local",
            "-bad.local",
            "bad-.local",
            "中文.local",
            "a" * 64 + ".local",
            "x" * 260,
        ]
        for raw in cases:
            self.assertEqual(normalize_host(raw), DEFAULT_HOST, raw)


def _cert_dns_names(cert_path: Path) -> set[str]:
    from cryptography import x509

    cert = x509.load_pem_x509_certificate(Path(cert_path).read_bytes())
    san = cert.extensions.get_extension_for_class(x509.SubjectAlternativeName).value
    return set(san.get_values_for_type(x509.DNSName))


class CertHostTest(unittest.TestCase):
    def test_cert_follows_configured_host_and_resigns(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp) / "tls"
            first = ensure_cert(base, host="MyBox.LOCAL.")
            self.assertIn("mybox.local", first.dns)
            self.assertIn("mybox.local", _cert_dns_names(first.cert))

            # 同一个域名（大小写/结尾点不同）复用证书。
            self.assertFalse(ensure_cert(base, host="mybox.local").created)

            second = ensure_cert(base, host="other.local")
            self.assertTrue(second.created)
            names = _cert_dns_names(second.cert)
            self.assertIn("other.local", names)
            self.assertNotIn("mybox.local", names)

            # 非法域名回退默认值，证书跟着回到默认域名。
            third = ensure_cert(base, host="not a host")
            self.assertTrue(third.created)
            self.assertIn(DEFAULT_HOST, _cert_dns_names(third.cert))


class _FakeServiceInfo:
    def __init__(
        self,
        type_,
        name,
        *,
        addresses,
        port,
        properties,
        server,
        host_ttl,
        other_ttl,
    ):
        self.type = type_
        self.name = name
        self.addresses = [socket.inet_ntoa(item) for item in addresses]
        self.port = port
        self.properties = dict(properties)
        self.server = server
        self.host_ttl = host_ttl
        self.other_ttl = other_ttl


class _FakeZeroconf:
    def __init__(self):
        self.registered = []
        self.updated = []
        self.unregistered = []
        self.closed = False

    def register_service(self, info, allow_name_change=False):
        self.registered.append(info)

    def update_service(self, info):
        self.updated.append(info)

    def unregister_service(self, info):
        self.unregistered.append(info)

    def close(self):
        self.closed = True


class DiscoveryTest(unittest.TestCase):
    def test_degrades_without_zeroconf(self):
        with patch.object(discovery_module, "ZC_AVAILABLE", False):
            found = Discovery("stockloc.local", ips_provider=lambda: ["10.0.0.5"])
            self.assertFalse(found.available)
            self.assertFalse(found.start(8761))
            self.assertEqual(found.state, "unavailable")
            self.assertIn("zeroconf", found.error)
            # 没有依赖时 refresh/stop 也只是空操作，不抛异常。
            self.assertFalse(found.refresh())
            found.stop()
            self.assertEqual(found.state, "unavailable")

    def test_broadcast_registers_updates_and_unregisters(self):
        ips = ["10.0.0.5"]
        fake = _FakeZeroconf()
        with patch.object(discovery_module, "ZC_AVAILABLE", True), patch.object(
            discovery_module, "ServiceInfo", _FakeServiceInfo
        ):
            found = Discovery(
                "stockloc.local",
                server_id="3f9ac1ab12cd34ef",
                name="zjw",
                scheme="https",
                ips_provider=lambda: list(ips),
                zc_factory=lambda: fake,
                poll_interval=3600,
            )
            self.assertTrue(found.start(8761))
            self.assertEqual(found.state, "running")
            self.assertEqual(len(fake.registered), 1)
            info = fake.registered[0]
            self.assertEqual(info.type, "_stockloc._tcp.local.")
            self.assertEqual(info.name, "StockLoc-3f9ac1._stockloc._tcp.local.")
            self.assertEqual(found.instance, "StockLoc-3f9ac1")
            self.assertFalse(found.name_conflict)
            self.assertEqual(info.server, "stockloc.local.")
            self.assertEqual(info.addresses, ["10.0.0.5"])
            self.assertEqual(info.port, 8761)
            self.assertEqual(
                info.properties,
                {
                    "id": "3f9ac1ab12cd34ef",
                    "name": "zjw",
                    "scheme": "https",
                    "ver": "1",
                    "path": "/",
                },
            )
            self.assertEqual(found.ips, ("10.0.0.5",))

            # IP 变了：同一份记录就地更新，不重复注册。
            ips[:] = ["10.0.0.9"]
            self.assertTrue(found.refresh())
            self.assertEqual(len(fake.updated), 1)
            self.assertEqual(fake.updated[0].addresses, ["10.0.0.9"])

            # 监听端口变了：同样走 update_service，手机靠新 SRV 端口连回来。
            self.assertTrue(found.set_port(8763))
            self.assertEqual(len(fake.registered), 1)
            self.assertEqual(len(fake.updated), 2)
            self.assertEqual(fake.updated[1].port, 8763)

            # 网卡全掉了：注销记录，等地址回来。
            ips.clear()
            self.assertTrue(found.refresh())
            self.assertEqual(len(fake.unregistered), 1)
            self.assertEqual(fake.unregistered[0].addresses, ["10.0.0.9"])
            self.assertEqual(found.state, "running")

            # 地址回来：重新注册。
            ips.append("10.0.0.7")
            self.assertTrue(found.refresh())
            self.assertEqual(len(fake.registered), 2)
            self.assertEqual(fake.registered[1].addresses, ["10.0.0.7"])

            found.stop()
            self.assertFalse(found.running)
            self.assertEqual(found.state, "off")
            self.assertTrue(fake.closed)

    def test_broadcast_failure_is_reported_not_raised(self):
        def boom():
            raise RuntimeError("no network")

        with patch.object(discovery_module, "ZC_AVAILABLE", True), patch.object(
            discovery_module, "ServiceInfo", _FakeServiceInfo
        ):
            found = Discovery(
                "stockloc.local", ips_provider=lambda: ["10.0.0.5"], zc_factory=boom
            )
            self.assertFalse(found.start(8761))
            self.assertEqual(found.state, "error")
            self.assertIn("no network", found.error)
            found.stop()


class ServerTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.store = Store(Path(self.tmp.name) / "stock.db")
        self.app = MobileApp(self.store, port=0)
        self.app.start()
        self.base = f"https://127.0.0.1:{self.app.port}"
        self.ctx = ssl._create_unverified_context()

    def tearDown(self):
        self.app.stop()
        self.store.conn.close()

    def _request(self, method, path, *, payload=None, token=None, headers=None):
        body = None
        all_headers = dict(headers or {})
        if payload is not None:
            body = json.dumps(payload).encode("utf-8")
            all_headers["Content-Type"] = "application/json"
        if token:
            all_headers["Authorization"] = f"Bearer {token}"
        request = urllib.request.Request(
            self.base + path, data=body, method=method, headers=all_headers
        )
        try:
            with urllib.request.urlopen(
                request, context=self.ctx, timeout=8
            ) as response:
                return response.status, response.read(), dict(response.headers)
        except urllib.error.HTTPError as exc:
            return exc.code, exc.read(), dict(exc.headers)

    def _pair(self, name="iPhone 13", platform="iOS 17.5"):
        code, _left = self.app.pairing_code()
        self.assertTrue(code)
        status, body, _headers = self._request(
            "POST",
            "/api/pair",
            payload={
                "code": code,
                "device_name": name,
                "platform": platform,
            },
        )
        self.assertEqual(status, 200, body)
        return json.loads(body)

    def test_ping_needs_no_token(self):
        status, body, headers = self._request("GET", "/api/ping")
        self.assertEqual(status, 200)
        data = json.loads(body)
        self.assertTrue(data["ok"])
        self.assertIn("库位管家", data["app"])
        self.assertTrue(data["app_version"])
        self.assertFalse(data["configured"])
        self.assertTrue(data["needs_pair"])
        self.assertNotIn("pn", data)
        self.assertFalse(
            any("access-control-" in key.lower() for key in headers)
        )

    def test_tls_handshake_succeeds(self):
        # 裸 TLS 握手成功，并拿到服务器证书；同时确认 HTTPS 端口能正常响应。
        sock = socket.create_connection(("127.0.0.1", self.app.port), timeout=8)
        try:
            tls = self.ctx.wrap_socket(sock, server_hostname="127.0.0.1")
            sock = None
            self.assertIsNotNone(tls.cipher())
            self.assertTrue(tls.getpeercert(binary_form=True))
            tls.close()
        finally:
            if sock is not None:
                sock.close()

        conn = http.client.HTTPSConnection(
            "127.0.0.1", self.app.port, context=self.ctx, timeout=8
        )
        try:
            conn.request("GET", "/api/ping")
            response = conn.getresponse()
            self.assertEqual(response.status, 200)
            self.assertIn(b'"ok"', response.read())
        finally:
            conn.close()

    def test_pair_and_me(self):
        data = self._pair()
        token = data["token"]
        self.assertGreater(len(token), 40)
        self.assertTrue((Path(self.tmp.name) / "mobile_tokens.json").exists())

        status, body, _headers = self._request("GET", "/api/me", token=token)
        self.assertEqual(status, 200, body)
        me = json.loads(body)
        self.assertEqual(me["device_name"], "iPhone 13")
        self.assertEqual(me["token_id"], data["token_id"])

        status, body, _headers = self._request("GET", "/api/ping")
        self.assertEqual(status, 200)
        self.assertTrue(json.loads(body)["configured"])

    def test_token_survives_restart(self):
        data = self._pair()
        self.app.stop()

        again = MobileApp(self.store, port=0)
        try:
            again.start()
            request = urllib.request.Request(
                f"https://127.0.0.1:{again.port}/api/me",
                headers={"Authorization": f"Bearer {data['token']}"},
            )
            with urllib.request.urlopen(
                request, context=self.ctx, timeout=8
            ) as response:
                self.assertEqual(response.status, 200)
                me = json.loads(response.read())
                self.assertEqual(me["device_name"], "iPhone 13")
        finally:
            again.stop()

    def test_wrong_token_is_401(self):
        status, _body, headers = self._request(
            "GET", "/api/me", token="definitely-not-valid"
        )
        self.assertEqual(status, 401)
        self.assertIn("Bearer", headers.get("WWW-Authenticate", ""))

    def test_revoked_token_is_401(self):
        data = self._pair()
        self.assertTrue(self.app.revoke(data["token_id"]))
        status, _body, _headers = self._request(
            "GET", "/api/me", token=data["token"]
        )
        self.assertEqual(status, 401)

    def test_index_page_and_cert_download(self):
        status, body, _headers = self._request("GET", "/")
        self.assertEqual(status, 200)
        html = body.decode("utf-8")
        self.assertIn("手机端正在建设中", html)
        self.assertIn("鉴权", html)

        status, body, headers = self._request("GET", "/cert.pem")
        self.assertEqual(status, 200)
        self.assertIn("application/x-pem-file", headers.get("Content-Type", ""))
        self.assertTrue(body.startswith(b"-----BEGIN CERTIFICATE-----"))

        # iOS 需要 DER + application/x-x509-ca-cert 才会弹安装。
        status, body, headers = self._request("GET", "/cert.crt")
        self.assertEqual(status, 200)
        self.assertIn("application/x-x509-ca-cert", headers.get("Content-Type", ""))
        self.assertTrue(body.startswith(b"\x30"))

    def test_write_header_and_options(self):
        status, _body, _headers = self._request("POST", "/api/me")
        self.assertEqual(status, 403)

        # 带上写头但没有 token：已知的只读路由仍按方法拒绝（405）。
        status, _body, _headers = self._request(
            "POST", "/api/me", headers={"X-StockLoc-Write": "1"}
        )
        self.assertEqual(status, 405)

        status, _body, headers = self._request("OPTIONS", "/api/me")
        self.assertEqual(status, 405)
        self.assertFalse(any("access-control-" in key.lower() for key in headers))

    def test_pair_requires_json_content_type(self):
        code, _left = self.app.pairing_code()
        request = urllib.request.Request(
            self.base + "/api/pair",
            data=f"code={code}".encode(),
            method="POST",
            headers={"Content-Type": "application/x-www-form-urlencoded"},
        )
        with self.assertRaises(urllib.error.HTTPError) as ctx:
            urllib.request.urlopen(request, context=self.ctx, timeout=8)
        self.assertEqual(ctx.exception.code, 415)

    def test_bad_host_is_403(self):
        status, _body, _headers = self._request(
            "GET", "/api/ping", headers={"Host": "evil.example"}
        )
        self.assertEqual(status, 403)

    def test_stop_releases_port(self):
        port = self.app.port
        self.app.stop()
        self.assertFalse(self.app.running)

        with self.assertRaises(urllib.error.URLError):
            urllib.request.urlopen(
                f"{self.base}/api/ping", context=self.ctx, timeout=2
            )

        self.assertFalse(
            any(t.name == "stockloc-mobile" for t in threading.enumerate())
        )

        # 端口释放：同一端口还能被新实例绑定并正常握手。
        again = MobileApp(self.store, port=port)
        try:
            self.assertEqual(again.start(), port)
            with urllib.request.urlopen(
                f"https://127.0.0.1:{port}/api/ping",
                context=self.ctx,
                timeout=8,
            ) as response:
                self.assertEqual(response.status, 200)
        finally:
            again.stop()


class AppHostTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.store = Store(Path(self.tmp.name) / "stock.db")
        self.app = MobileApp(self.store, port=0, host="mybox.local")
        self.app.start()
        self.ctx = ssl._create_unverified_context()

    def tearDown(self):
        self.app.stop()
        self.store.conn.close()

    def _ping(self, host: str) -> int:
        request = urllib.request.Request(
            f"https://127.0.0.1:{self.app.port}/api/ping",
            headers={"Host": host},
        )
        with urllib.request.urlopen(request, context=self.ctx, timeout=8) as response:
            return response.status

    def test_primary_url_uses_lan_ip_and_keeps_host_as_alt(self):
        # 主地址必须是 IP（安卓不查 mDNS）；域名只作为备用地址。
        with patch(
            "stockloc.mobile.app.lan_ipv4_addresses", return_value=["10.1.2.3"]
        ):
            self.assertEqual(
                self.app.primary_url, f"https://10.1.2.3:{self.app.port}"
            )
            self.assertEqual(
                self.app.alt_url, f"https://mybox.local:{self.app.port}"
            )
            self.assertEqual(
                self.app.cert_download_url(),
                f"https://10.1.2.3:{self.app.port}/cert.crt",
            )
            self.assertEqual(
                self.app.addresses()[0], f"https://mybox.local:{self.app.port}"
            )
        self.assertIn("mybox.local", self.app.allowed_hosts)
        self.assertEqual(self._ping("mybox.local"), 200)
        with self.assertRaises(urllib.error.HTTPError) as ctx:
            self._ping("oldname.local")
        self.assertEqual(ctx.exception.code, 403)

    def test_apply_host_resigns_and_serves_new_name(self):
        changed, host = self.app.apply_host("Other.LOCAL.")
        self.assertTrue(changed)
        self.assertEqual(host, "other.local")
        self.assertEqual(self.app.host, "other.local")
        self.assertTrue(self.app.running)
        self.assertIn("other.local", self.app._cert.dns)
        self.assertIn("other.local", _cert_dns_names(self.app.cert_path))
        self.assertNotIn("mybox.local", self.app.allowed_hosts)
        self.assertEqual(self._ping("other.local"), 200)

        # 同一个域名（写法不同）不重启、不重签。
        before = self.app.cert_path.read_bytes()
        changed, host = self.app.apply_host(" other.local ")
        self.assertFalse(changed)
        self.assertEqual(host, "other.local")
        self.assertEqual(self.app.cert_path.read_bytes(), before)

        # 非法输入回退默认域名。
        changed, host = self.app.apply_host("not a host")
        self.assertTrue(changed)
        self.assertEqual(host, DEFAULT_HOST)
        self.assertIn(DEFAULT_HOST, self.app._cert.dns)


if __name__ == "__main__":
    unittest.main()
