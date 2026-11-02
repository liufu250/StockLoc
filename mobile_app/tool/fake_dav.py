"""最小的假 WebDAV 服务器：给手机端 E2E / 手工联调用。

只用 Python 标准库，覆盖本 App 用到的五个动作：

* ``PROPFIND``（Depth 0 / 1）—— 列目录；
* ``MKCOL`` —— 建目录（父目录不存在返回 409，已存在返回 405）；
* ``GET`` / ``PUT`` —— 读文件 / 写文件（支持 ``If-None-Match: *`` → 412）；
* ``MOVE`` —— 原子改名（``Overwrite: F`` 时目标已存在 → 412）；
* ``DELETE`` —— 删文件 / 空目录。

鉴权是 Basic；账号密码不对返回 401。

用法::

    python tool/fake_dav.py --root C:/tmp/dav --port 8765 \
        --user me@example.com --password app-pass

端口写 0 时由系统分配，启动后标准输出打印一行 ``READY <port>``，
测试据此拿端口。数据落在 ``--root`` 下的 ``dav/`` 子目录里。
"""

from __future__ import annotations

import argparse
import base64
import email.utils
import hashlib
import os
import posixpath
import shutil
import sys
import threading
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from xml.sax.saxutils import escape

DAV = "/dav"


class Store:
    def __init__(self, root: Path, user: str, password: str):
        self.root = (root / "dav").resolve()
        self.root.mkdir(parents=True, exist_ok=True)
        self.user = user
        self.password = password
        self.lock = threading.Lock()

    def resolve(self, url_path: str) -> Path | None:
        path = urllib.parse.unquote(url_path)
        if not path.startswith(DAV):
            return None
        relative = path[len(DAV):].lstrip("/")
        parts = [part for part in relative.split("/") if part not in ("", ".")]
        if any(part == ".." for part in parts):
            return None
        target = self.root.joinpath(*parts).resolve()
        if target != self.root and self.root not in target.parents:
            return None
        return target

    def href(self, path: Path) -> str:
        relative = path.relative_to(self.root).as_posix()
        encoded = "/".join(
            urllib.parse.quote(part, safe="")
            for part in relative.split("/")
            if part
        )
        href = f"{DAV}/{encoded}"
        if path.is_dir() and not href.endswith("/"):
            href += "/"
        return href


def etag(path: Path) -> str:
    if path.is_dir():
        return ""
    stat = path.stat()
    digest = hashlib.sha256(path.read_bytes()).hexdigest()[:16]
    return f'"{stat.st_mtime_ns:x}-{digest}"'


def multistatus(store: Store, target: Path, depth: int) -> bytes:
    entries = [target]
    if depth != 0 and target.is_dir():
        entries.extend(sorted(target.iterdir(), key=lambda item: item.name))
    parts = ['<?xml version="1.0" encoding="utf-8"?>', '<d:multistatus xmlns:d="DAV:">']
    for entry in entries:
        parts.append("<d:response>")
        parts.append(f"<d:href>{escape(store.href(entry))}</d:href>")
        parts.append("<d:propstat><d:prop>")
        if entry.is_dir():
            parts.append("<d:resourcetype><d:collection/></d:resourcetype>")
        else:
            parts.append("<d:resourcetype/>")
            parts.append(f"<d:getcontentlength>{entry.stat().st_size}</d:getcontentlength>")
            parts.append(f"<d:getetag>{escape(etag(entry))}</d:getetag>")
            modified = email.utils.formatdate(
                entry.stat().st_mtime, usegmt=True
            )
            parts.append(f"<d:getlastmodified>{modified}</d:getlastmodified>")
        parts.append("</d:prop><d:status>HTTP/1.1 200 OK</d:status></d:propstat>")
        parts.append("</d:response>")
    parts.append("</d:multistatus>")
    return "".join(parts).encode("utf-8")


class Handler(BaseHTTPRequestHandler):
    store: Store
    protocol_version = "HTTP/1.1"

    # ---------------- 基础 ----------------

    def log_message(self, fmt: str, *args) -> None:
        if os.environ.get("FAKE_DAV_LOG"):
            sys.stderr.write("%s - %s\n" % (self.address_string(), fmt % args))

    def _body(self) -> bytes:
        length = int(self.headers.get("Content-Length") or 0)
        return self.rfile.read(length) if length else b""

    def _send(self, status: int, body: bytes = b"", ctype: str = "text/plain") -> None:
        self.send_response(status)
        if body:
            self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        if body and self.command != "HEAD":
            self.wfile.write(body)

    def _authorized(self) -> bool:
        header = self.headers.get("Authorization", "")
        if not header.startswith("Basic "):
            self.send_response(401)
            self.send_header("WWW-Authenticate", 'Basic realm="fake-dav"')
            self.send_header("Content-Length", "0")
            self.end_headers()
            return False
        try:
            raw = base64.b64decode(header[6:]).decode("utf-8")
        except Exception:
            raw = ""
        if raw != f"{self.store.user}:{self.store.password}":
            self._send(401, b"bad credentials")
            return False
        return True

    def _target(self) -> Path | None:
        target = self.store.resolve(self.path)
        if target is None:
            self._send(400, b"bad path")
        return target

    # ---------------- 方法 ----------------

    def do_PROPFIND(self) -> None:  # noqa: N802
        if not self._authorized():
            return
        self._body()  # 请求带 XML；不读掉会把下一个请求的行弄脏
        target = self._target()
        if target is None:
            return
        if not target.exists():
            self._send(404, b"not found")
            return
        depth = int(self.headers.get("Depth") or 1)
        self._send(
            207,
            multistatus(self.store, target, 0 if depth == 0 else 1),
            'application/xml; charset="utf-8"',
        )

    def do_MKCOL(self) -> None:  # noqa: N802
        if not self._authorized():
            return
        self._body()
        target = self._target()
        if target is None:
            return
        if target.exists():
            self._send(405, b"exists")
            return
        if not target.parent.exists():
            self._send(409, b"parent missing")
            return
        target.mkdir()
        self._send(201)

    def do_GET(self) -> None:  # noqa: N802
        if not self._authorized():
            return
        target = self._target()
        if target is None:
            return
        if not target.exists() or target.is_dir():
            self._send(404, b"not found")
            return
        self._send(200, target.read_bytes(), "application/octet-stream")

    def do_PUT(self) -> None:  # noqa: N802
        if not self._authorized():
            return
        data = self._body()
        target = self._target()
        if target is None:
            return
        if not target.parent.exists():
            self._send(409, b"parent missing")
            return
        with self.store.lock:
            if self.headers.get("If-None-Match") == "*" and target.exists():
                self._send(412, b"precondition failed")
                return
            tmp = target.with_name(target.name + ".upload")
            tmp.write_bytes(data)
            os.replace(tmp, target)
        self._send(201)

    def do_MOVE(self) -> None:  # noqa: N802
        if not self._authorized():
            return
        self._body()
        source = self._target()
        if source is None:
            return
        destination_raw = self.headers.get("Destination", "")
        destination_path = urllib.parse.urlsplit(destination_raw).path
        destination = self.store.resolve(destination_path)
        if destination is None:
            self._send(400, b"bad destination")
            return
        if not source.exists():
            self._send(404, b"not found")
            return
        if not destination.parent.exists():
            self._send(409, b"parent missing")
            return
        with self.store.lock:
            if destination.exists():
                if self.headers.get("Overwrite", "T").upper() == "F":
                    self._send(412, b"destination exists")
                    return
                if destination.is_dir():
                    shutil.rmtree(destination)
                else:
                    destination.unlink()
            shutil.move(str(source), str(destination))
        self._send(201)

    def do_DELETE(self) -> None:  # noqa: N802
        if not self._authorized():
            return
        target = self._target()
        if target is None:
            return
        if not target.exists():
            self._send(404, b"not found")
            return
        with self.store.lock:
            if target.is_dir():
                shutil.rmtree(target)
            else:
                target.unlink()
        self._send(204)


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--root", default="fake-dav-data")
    parser.add_argument("--port", type=int, default=8765)
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--user", default="me@example.com")
    parser.add_argument("--password", default="app-pass")
    args = parser.parse_args()

    store = Store(Path(args.root), args.user, args.password)
    handler = type("BoundHandler", (Handler,), {"store": store})
    server = ThreadingHTTPServer((args.host, args.port), handler)
    print(f"READY {server.server_address[1]}", flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()


if __name__ == "__main__":
    main()
