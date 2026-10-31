"""手机访问的 HTTP(S) 服务。

只用标准库 ThreadingHTTPServer + ssl，和 weld_page 的本机缩略图服务同一路子。
规则：
- 绑 0.0.0.0，但来源必须是回环 / 私有网段，Host 必须在本机白名单里（防 DNS rebinding）。
- 除 /api/ping、/api/pair、/ 和证书下载外都要求 Authorization: Bearer。
- 写方法（POST/PUT/DELETE/PATCH，/api/pair 除外）必须带 X-StockLoc-Write: 1。
- 永远不返回 Access-Control-Allow-*；OPTIONS 一律 405。
"""

from __future__ import annotations

import ipaddress
import json
import logging
import socketserver
import ssl
import threading
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlsplit

from .. import __version__

log = logging.getLogger("stockloc.mobile")

APP_NAME = "库位管家 StockLoc"
API_VERSION = 1
MAX_JSON_BODY = 16 * 1024
WRITE_METHODS = {"POST", "PUT", "DELETE", "PATCH"}


class _ThreadingHTTPServer(ThreadingHTTPServer):
    def server_bind(self):
        # HTTPServer.server_bind 会 getfqdn(0.0.0.0)，Windows 上通常卡 5–10 秒；
        # 这里只用监听地址本身，Host 白名单由 handler 自己校验。
        socketserver.TCPServer.server_bind(self)
        host, port = self.server_address[:2]
        self.server_name = host
        self.server_port = port

    def handle_error(self, request, client_address):
        # 手机切网/关页面会留下半截连接，默认实现会把栈打到 stderr；这里降到 debug。
        log.debug("手机访问连接异常：%s", client_address, exc_info=True)


class MobileServer:
    """把 handler、TLS 和 serve_forever 线程收在一起。"""

    def __init__(
        self,
        backend,
        *,
        host: str = "0.0.0.0",
        port: int = 8761,
        cert: str | Path | None = None,
        key: str | Path | None = None,
    ):
        self.backend = backend
        self.host = host
        self.port = int(port)
        self.cert = Path(cert) if cert else None
        self.key = Path(key) if key else None
        self._httpd: ThreadingHTTPServer | None = None
        self._thread: threading.Thread | None = None

    @property
    def running(self) -> bool:
        return self._httpd is not None

    @property
    def actual_port(self) -> int:
        if self._httpd is None:
            return self.port
        return int(self._httpd.server_address[1])

    def start(self) -> int:
        if self._httpd is not None:
            return self.actual_port
        if not self.cert or not self.key:
            raise RuntimeError("没有证书，无法启动 HTTPS 服务")
        httpd = _ThreadingHTTPServer((self.host, self.port), _Handler)
        httpd.daemon_threads = True
        httpd.backend = self.backend
        # TLS 握手发生在 accept 里；没有超时的话，一个连上不说话的客户端能卡住整个 accept 循环。
        httpd.socket.settimeout(30)

        try:
            context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
            context.minimum_version = ssl.TLSVersion.TLSv1_2
            context.options |= ssl.OP_NO_COMPRESSION
            context.load_cert_chain(certfile=str(self.cert), keyfile=str(self.key))
            httpd.socket = context.wrap_socket(httpd.socket, server_side=True)
        except Exception:
            httpd.server_close()
            raise

        self._httpd = httpd
        self._thread = threading.Thread(
            target=httpd.serve_forever,
            kwargs={"poll_interval": 0.2},
            name="stockloc-mobile",
            daemon=True,
        )
        self._thread.start()
        log.info("手机访问服务已启动：https://%s:%s", self.host, self.actual_port)
        return self.actual_port

    def stop(self) -> None:
        httpd, thread = self._httpd, self._thread
        self._httpd = None
        self._thread = None
        if httpd is not None:
            try:
                # 缩短 accept/握手阻塞，让 shutdown 不被一个挂住的连接拖住。
                httpd.socket.settimeout(1.0)
            except OSError:
                pass
            try:
                httpd.shutdown()
            except Exception:
                pass
            try:
                httpd.server_close()
            except Exception:
                pass
        if thread is not None and thread.is_alive():
            thread.join(timeout=3.0)
        if httpd is not None:
            log.info("手机访问服务已停止")


class _Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    server_version = f"StockLoc/{__version__}"
    sys_version = ""  # 不暴露 Python 版本
    timeout = 30  # iPhone 弱网时会挂住连接，别把线程吃光

    @property
    def backend(self):
        return self.server.backend

    # ---------------- 入口 ----------------
    def do_GET(self):
        self._dispatch("GET")

    def do_POST(self):
        self._dispatch("POST")

    def do_PUT(self):
        self._dispatch("PUT")

    def do_DELETE(self):
        self._dispatch("DELETE")

    def do_PATCH(self):
        self._dispatch("PATCH")

    def do_OPTIONS(self):
        self._dispatch("OPTIONS")

    def do_HEAD(self):
        self._dispatch("HEAD")

    def log_message(self, fmt, *args):
        # 只在 debug 级别留一行，默认不刷屏。
        log.debug("%s %s", self.address_string(), fmt % args)

    # ---------------- 分发 ----------------
    def _dispatch(self, method: str) -> None:
        try:
            if not getattr(self.backend, "running", True):
                # 开关已关：已经建立的 keep-alive 连接也不再响应。
                self.close_connection = True
                return self._error(503, "not_running", "手机访问已关闭")
            if not self._allowed_peer():
                return self._error(403, "forbidden_peer", "只接受局域网来源")
            if not self._allowed_host():
                return self._error(403, "forbidden_host", "Host 不在本机白名单里")
            if method == "OPTIONS":
                return self._error(405, "method_not_allowed", "不支持 OPTIONS")

            path = urlsplit(self.path).path
            if ".." in path or "\\" in path:
                return self._error(404, "not_found", "路径不存在")

            if method in WRITE_METHODS and path != "/api/pair":
                if self.headers.get("X-StockLoc-Write", "").strip() != "1":
                    return self._error(
                        403,
                        "write_header_required",
                        "写请求缺少 X-StockLoc-Write: 1",
                    )

            if path == "/api/ping":
                if method != "GET":
                    return self._method_not_allowed()
                return self._ping()
            if path == "/api/pair":
                if method != "POST":
                    return self._method_not_allowed()
                return self._pair()
            if path == "/api/me":
                if method != "GET":
                    return self._method_not_allowed()
                device = self._require_token()
                if device is None:
                    return
                return self._json(
                    200,
                    {
                        "token_id": device["token_id"],
                        "device_name": device["name"],
                        "platform": device["platform"],
                        "server_name": APP_NAME,
                        "app_version": __version__,
                        "api": API_VERSION,
                    },
                )
            if path == "/":
                if method != "GET":
                    return self._method_not_allowed()
                return self._index()
            if path == "/cert.pem" or path == "/cert.crt":
                if method != "GET":
                    return self._method_not_allowed()
                return self._cert(path)
            return self._error(404, "not_found", "路径不存在")
        except BrokenPipeError:
            pass
        except Exception:
            log.exception("手机访问请求处理失败：%s", self.path)
            try:
                self._error(500, "internal", "服务器内部错误")
            except Exception:
                pass

    # ---------------- 接口 ----------------
    def _ping(self) -> None:
        configured = bool(self.backend.auth.configured)
        self._json(
            200,
            {
                "ok": True,
                "app": APP_NAME,
                "app_version": __version__,
                "api": API_VERSION,
                "configured": configured,
                "needs_pair": not configured,
                "tls": True,
                "server_time": _utc_now(),
            },
        )

    def _pair(self) -> None:
        # 要求 JSON：跨站表单发不出这个 Content-Type，预检又拿不到任何 CORS 头。
        ctype = (self.headers.get("Content-Type") or "").lower()
        if not ctype.startswith("application/json"):
            return self._error(
                415, "unsupported_media", "配对请求要用 application/json"
            )
        try:
            length = int(self.headers.get("Content-Length") or "0")
        except ValueError:
            return self._error(400, "bad_request", "Content-Length 不对")
        if length <= 0:
            return self._error(400, "bad_request", "缺少请求体")
        if length > MAX_JSON_BODY:
            return self._error(413, "too_large", "请求体太大")
        raw = self.rfile.read(length)
        try:
            payload = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, ValueError):
            return self._error(400, "bad_request", "JSON 解析失败")
        if not isinstance(payload, dict):
            return self._error(400, "bad_request", "请求体必须是 JSON 对象")

        code = str(payload.get("code") or "").strip()
        device_name = str(payload.get("device_name") or "").strip()
        platform = str(payload.get("platform") or "").strip()
        if not code:
            return self._error(400, "bad_request", "缺少配对码")

        try:
            result = self.backend.auth.pair(
                code, device_name, platform, ip=self.client_address[0]
            )
        except Exception as exc:
            status = getattr(exc, "status", None)
            code_name = getattr(exc, "code", None)
            message = getattr(exc, "message", None)
            if status and code_name:
                return self._error(status, code_name, message or "配对失败")
            raise

        self._json(
            200,
            {
                "token": result.token,
                "token_id": result.token_id,
                "server": {
                    "name": APP_NAME,
                    "api": API_VERSION,
                    "app_version": __version__,
                },
                "device": {"name": result.device_name},
            },
        )

    # ---------------- 鉴权 ----------------
    def _require_token(self) -> dict | None:
        header = self.headers.get("Authorization", "").strip()
        scheme, _, token = header.partition(" ")
        if scheme.lower() != "bearer" or not token.strip():
            self._unauthorized()
            return None
        device = self.backend.auth.verify(
            token.strip(), ip=self.client_address[0]
        )
        if device is None:
            self._unauthorized()
            return None
        return device

    def _unauthorized(self) -> None:
        self._json(
            401,
            {"error": {"code": "unauthorized", "message": "需要有效的配对 token"}},
            {"WWW-Authenticate": 'Bearer realm="stockloc"'},
        )

    # ---------------- 校验 ----------------
    def _allowed_peer(self) -> bool:
        peer = self.client_address[0].split("%")[0]
        try:
            ip = ipaddress.ip_address(peer)
        except ValueError:
            return False
        return ip.is_loopback or ip.is_private or ip.is_link_local

    def _allowed_host(self) -> bool:
        header = (self.headers.get("Host") or "").strip()
        if not header:
            return False
        host = header
        if host.startswith("["):
            end = host.find("]")
            if end == -1:
                return False
            host = host[1:end]
        elif host.count(":") == 1:
            host = host.rsplit(":", 1)[0]
        host = host.strip().lower().rstrip(".")
        allowed = self.backend.allowed_hosts
        return host in allowed

    # ---------------- 页面与证书 ----------------
    def _index(self) -> None:
        tls = "HTTPS"
        detail = ""
        if isinstance(self.connection, ssl.SSLSocket):
            cipher = self.connection.cipher()
            if cipher:
                tls = f"HTTPS · {cipher[1]}"
                detail = cipher[0]
        else:
            tls = "HTTP（未加密）"
        paired = "本机已配对 %d 台设备" % self.backend.auth.paired_count
        if not self.backend.auth.configured:
            paired = "本机还没有配对设备"
        html = _INDEX_HTML.replace("__TLS__", _escape(tls))
        html = html.replace("__TLS_DETAIL__", _escape(detail))
        html = html.replace("__PAIRED__", _escape(paired))
        self._send(200, html.encode("utf-8"), "text/html; charset=utf-8")

    def _cert(self, path: str) -> None:
        cert = self.backend.cert_path
        if not cert or not Path(cert).exists():
            return self._error(404, "not_found", "证书不存在")
        pem = Path(cert).read_bytes()
        if path == "/cert.crt":
            # iOS Safari 只认 DER + application/x-x509-ca-cert；PEM 会落到「文件」里装不上。
            try:
                from cryptography import x509
                from cryptography.hazmat.primitives import serialization

                data = x509.load_pem_x509_certificate(pem).public_bytes(
                    serialization.Encoding.DER
                )
            except Exception:
                log.exception("证书转 DER 失败")
                return self._error(500, "internal", "证书转换失败")
            self._send(200, data, "application/x-x509-ca-cert")
            return
        self._send(
            200,
            pem,
            "application/x-pem-file",
            {"Content-Disposition": 'attachment; filename="stockloc-cert.pem"'},
        )

    # ---------------- 发送 ----------------
    def _json(self, status: int, payload: dict, headers: dict | None = None) -> None:
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self._send(status, body, "application/json; charset=utf-8", headers)

    def _error(self, status: int, code: str, message: str) -> None:
        self.close_connection = True
        self._json(status, {"error": {"code": code, "message": message}})

    def _method_not_allowed(self) -> None:
        self._error(405, "method_not_allowed", "不支持这个请求方法")

    def _send(
        self,
        status: int,
        body: bytes,
        content_type: str,
        headers: dict | None = None,
    ) -> None:
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("X-Frame-Options", "DENY")
        # 这里绝不能出现 Access-Control-Allow-*：写请求靠“自定义头 + 无预检响应”挡住跨站页面。
        for name, value in (headers or {}).items():
            self.send_header(name, value)
        self.end_headers()
        try:
            self.wfile.write(body)
        except (BrokenPipeError, ConnectionResetError):
            self.close_connection = True


def _utc_now() -> str:
    return (
        datetime.now(timezone.utc)
        .replace(microsecond=0)
        .isoformat()
        .replace("+00:00", "Z")
    )


def _escape(text: str) -> str:
    return (
        text.replace("&", "&amp;")
        .replace("<", "&lt;")
        .replace(">", "&gt;")
        .replace('"', "&quot;")
    )


_INDEX_HTML = """<!doctype html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1,viewport-fit=cover">
<meta name="theme-color" content="#2f6fed">
<title>库位管家 · 手机访问</title>
<style>
:root{
  color-scheme:light dark;
  --bg:#f4f6f9; --card:#ffffff; --text:#1b2331; --muted:#7a8497;
  --line:#e2e7ef; --accent:#2f6fed; --warn:#9a5b00; --warnbg:#fff7e6;
}
@media (prefers-color-scheme:dark){
  :root{--bg:#11151c; --card:#1a2029; --text:#e8edf5; --muted:#9aa6b8;
        --line:#2a3340; --warn:#ffcf7a; --warnbg:#33280f;}
}
*{box-sizing:border-box}
html,body{margin:0;padding:0;background:var(--bg);color:var(--text);
  font-family:-apple-system,BlinkMacSystemFont,"PingFang SC","Microsoft YaHei UI",sans-serif;
  -webkit-text-size-adjust:100%}
body{padding:calc(24px + env(safe-area-inset-top)) 18px
      calc(28px + env(safe-area-inset-bottom));}
main{max-width:560px;margin:0 auto}
.brand{color:var(--accent);font-size:13px;font-weight:600;letter-spacing:.08em}
h1{font-size:26px;line-height:1.25;margin:8px 0 10px;letter-spacing:-.02em}
.sub{color:var(--muted);font-size:14px;line-height:1.65;margin:0 0 20px}
section{background:var(--card);border:1px solid var(--line);border-radius:14px;
  padding:16px 16px 8px;margin:0 0 14px}
h2{font-size:13px;font-weight:600;color:var(--muted);margin:0 0 10px;
  letter-spacing:.04em;text-transform:uppercase}
dl{margin:0}
dl div{display:flex;gap:12px;justify-content:space-between;align-items:baseline;
  padding:9px 0;border-bottom:1px solid var(--line);font-size:14px}
dl div:last-child{border-bottom:0}
dt{color:var(--muted);flex:0 0 auto}
dd{margin:0;text-align:right;word-break:break-word}
dd.ok{color:#1f8a4c;font-weight:600}
dd.bad{color:#c62828;font-weight:600}
ol{margin:0 0 10px;padding-left:20px;font-size:14px;line-height:1.8}
a{color:var(--accent)}
.form{display:flex;flex-direction:column;gap:9px;margin:0 0 4px}
.form input{width:100%;font-size:16px;padding:11px 12px;border-radius:10px;
  border:1px solid var(--line);background:var(--bg);color:var(--text);
  -webkit-appearance:none;appearance:none}
.form input:focus{outline:none;border-color:var(--accent)}
.form button{border:0;border-radius:10px;background:var(--accent);color:#fff;
  font-size:16px;font-weight:600;padding:12px;margin-top:2px}
.form button:disabled{opacity:.5}
.msg{font-size:13px;line-height:1.6;margin:10px 0 6px;color:var(--muted)}
.msg.ok{color:#1f8a4c}
.msg.bad{color:#c62828}
.warn{color:var(--warn);background:var(--warnbg);border-radius:10px;
  padding:12px 14px;font-size:13px;line-height:1.65;margin:16px 0 0}
.foot{color:var(--muted);font-size:12px;text-align:center;margin:18px 0 0}
</style>
</head>
<body>
<main>
  <div class="brand">STOCKLOC</div>
  <h1>手机端正在建设中</h1>
  <p class="sub">这台电脑上的手机访问服务已经跑起来了。库存查询、写入和拍照识图会在后续版本接上；现在这个页面用来确认 HTTPS 与鉴权确实生效。</p>

  <section>
    <h2>连接状态</h2>
    <dl>
      <div><dt>传输</dt><dd class="ok">__TLS__</dd></div>
      <div><dt>加密套件</dt><dd>__TLS_DETAIL__</dd></div>
      <div><dt>安全上下文</dt><dd id="secure">检测中…</dd></div>
      <div><dt>免鉴权 /api/ping</dt><dd id="ping">检测中…</dd></div>
      <div><dt>当前页面访问 /api/me</dt><dd id="auth">检测中…</dd></div>
      <div><dt>配对</dt><dd id="paired">__PAIRED__</dd></div>
    </dl>
  </section>

  <section>
    <h2>配对这台手机</h2>
    <p class="msg">输入电脑「设置 → 手机访问…」里的 6 位配对码。token 只保存在本页内存，刷新后需要重新配对；正式的手机端界面会在阶段 2 接上。</p>
    <div class="form">
      <input id="code" inputmode="numeric" autocomplete="one-time-code" maxlength="6" placeholder="6 位配对码">
      <input id="deviceName" maxlength="64" placeholder="设备名（可选，例如 iPhone 13）">
      <button id="pairBtn" type="button">配对</button>
    </div>
    <p id="pairMsg" class="msg"></p>
  </section>

  <section>
    <h2>首次使用</h2>
    <ol>
      <li>手机和电脑连同一个 Wi-Fi（不要开访客网络 / AP 隔离）。</li>
      <li>先在电脑「设置 → 手机访问…」里打开开关，再按面板里的说明安装证书：<a href="/cert.crt">下载证书</a>。</li>
      <li>iPhone 需要在「设置 → 通用 → 关于本机 → 证书信任设置」里对本证书打开完全信任；Android 在「安全 → 加密与凭据 → 安装证书 → CA 证书」里安装。</li>
      <li>配对码 180 秒内有效、用一次就失效；在上面「配对这台手机」里输入即可。正式手机端界面在阶段 2 接上。</li>
    </ol>
  </section>

  <p class="warn">只在可信的家庭 / 办公 Wi-Fi 使用，不要做端口映射。Windows 防火墙第一次询问时只勾「专用网络」；笔记本合盖或睡眠时手机连不上是正常的。</p>
  <p class="foot">库位管家 StockLoc · <span id="version"></span></p>
</main>
<script>
  var token = '';
  var pairBtn = document.getElementById('pairBtn');
  var pairMsg = document.getElementById('pairMsg');

  function setPairMsg(text, ok, bad) {
    pairMsg.textContent = text;
    pairMsg.className = 'msg' + (ok ? ' ok' : '') + (bad ? ' bad' : '');
  }

  function checkMe() {
    var el = document.getElementById('auth');
    var options = {cache: 'no-store'};
    if (token) options.headers = {Authorization: 'Bearer ' + token};
    fetch('/api/me', options)
      .then(function (r) {
        return r.json().then(function (d) { return {status: r.status, data: d}; });
      })
      .then(function (res) {
        if (res.status === 200) {
          el.textContent = '200 · ' + res.data.device_name + ' · ' + res.data.token_id;
          el.className = 'ok';
        } else {
          var code = res.data && res.data.error ? res.data.error.code : '';
          el.textContent = res.status + ' · ' +
            (res.status === 401 ? '需要配对 token（鉴权生效）' : (code || '未预期状态'));
          el.className = res.status === 401 ? 'ok' : 'bad';
        }
      })
      .catch(function () {
        el.textContent = '请求失败';
        el.className = 'bad';
      });
  }

  document.getElementById('secure').textContent =
    window.isSecureContext ? '是（HTTPS）' : '否，无法离线';
  fetch('/api/ping', {cache: 'no-store'})
    .then(function (r) { return r.json(); })
    .then(function (d) {
      document.getElementById('ping').textContent =
        '200 · ' + d.app + ' ' + d.app_version;
      document.getElementById('version').textContent = d.app_version;
    })
    .catch(function () {
      document.getElementById('ping').textContent = '请求失败';
    });

  pairBtn.addEventListener('click', function () {
    var code = (document.getElementById('code').value || '').replace(/\\D/g, '');
    if (code.length !== 6) {
      setPairMsg('配对码是 6 位数字。', false, true);
      return;
    }
    var name = (document.getElementById('deviceName').value || '').trim();
    pairBtn.disabled = true;
    setPairMsg('配对中…', false, false);
    fetch('/api/pair', {
      method: 'POST',
      headers: {'Content-Type': 'application/json'},
      body: JSON.stringify({
        code: code,
        device_name: name,
        platform: navigator.userAgent.slice(0, 64)
      })
    })
      .then(function (r) {
        return r.json().then(function (d) { return {status: r.status, data: d}; });
      })
      .then(function (res) {
        pairBtn.disabled = false;
        if (res.status === 200) {
          token = res.data.token;
          document.getElementById('code').value = '';
          setPairMsg(
            '配对成功：' + res.data.device.name +
            '（token_id ' + res.data.token_id + '）',
            true, false
          );
          document.getElementById('paired').textContent =
            '本次已配对 1 台（刷新页面显示总数）';
          checkMe();
        } else {
          var err = res.data && res.data.error ? res.data.error : {};
          setPairMsg(
            '配对失败：' + (err.message || ('HTTP ' + res.status)) +
            (err.code ? '（' + err.code + '）' : ''),
            false, true
          );
        }
      })
      .catch(function () {
        pairBtn.disabled = false;
        setPairMsg('配对请求失败，检查网络后重试。', false, true);
      });
  });

  checkMe();
</script>
</body>
</html>
"""
