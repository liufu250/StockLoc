"""最小 WebDAV 客户端：PROPFIND / GET / PUT / MOVE / MKCOL / DELETE。

只用标准库（``urllib.request``）。本程序的传输层只需要「列目录、读写文件、
原子改名、删归档」这几件事，所以不做 PROPPATCH / LOCK / Range。

所有路径都相对 ``base_url``，逐段 percent-encode（库名是中文、设备名带点也能用）。

错误分类（``transport`` 据此决定要不要退避重试）：

* ``DavError.retryable = True``：网络中断、超时、5xx、429 —— 退避后重试；
* ``DavAuthError``（401/403）：不重试，提示检查账号/应用密码；
* ``DavConflict``（409/412）：语义错误，不重试（目标已存在 / 前置条件不满足）；
* ``DavNotFound``（404）：调用方自己决定（列目录时视为空、读段时视为缺段）。
"""

from __future__ import annotations

import base64
import http.client
import socket
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from dataclasses import dataclass

DAV = "{DAV:}"
PROPFIND_CT = 'application/xml; charset="utf-8"'
PROPFIND_BODY = (
    '<?xml version="1.0" encoding="utf-8"?>'
    '<d:propfind xmlns:d="DAV:"><d:prop>'
    "<d:resourcetype/><d:getcontentlength/><d:getetag/><d:getlastmodified/>"
    "</d:prop></d:propfind>"
).encode("utf-8")

# build_opener() 会顺手建一个 SSL context（Windows 上要读系统证书库，约 1 秒）。
# 每次同步建一个客户端就白等一次，所以进程内共用；opener 本身无状态，可并发。
_OPENER: urllib.request.OpenerDirector | None = None


def _opener() -> urllib.request.OpenerDirector:
    global _OPENER
    if _OPENER is None:
        _OPENER = urllib.request.build_opener()
    return _OPENER


@dataclass(frozen=True)
class DavEntry:
    """PROPFIND 的一行结果；href 是相对 base_url 的路径（不含首尾斜杠）。"""

    href: str
    name: str
    is_dir: bool
    size: int = 0
    etag: str = ""


class DavError(RuntimeError):
    def __init__(self, message: str, *, status: int = 0, retryable: bool = False):
        super().__init__(message)
        self.status = int(status)
        self.retryable = bool(retryable)


class DavAuthError(DavError):
    """账号/密码不对，或该账号没有这个目录的权限。"""


class DavConflict(DavError):
    """409/412：目录不存在、目标已存在、If-None-Match 不满足等语义错误。"""


class DavNotFound(DavError):
    """404。"""


def _error_for(status: int, method: str, url: str, body: bytes) -> DavError:
    text = body.decode("utf-8", "replace").strip()
    detail = f"{method} {url} → HTTP {status}" + (f"：{text}" if text else "")
    if status == 404:
        return DavNotFound(detail, status=status)
    if status in (401, 403):
        return DavAuthError(detail, status=status)
    if status in (409, 412):
        return DavConflict(detail, status=status)
    return DavError(
        detail,
        status=status,
        retryable=status in (408, 425, 429) or status >= 500,
    )


class DavClient:
    def __init__(
        self,
        base_url: str,
        username: str = "",
        password: str = "",
        *,
        timeout: float = 20.0,
    ):
        base = (base_url or "").strip()
        if not base:
            raise ValueError("WebDAV 地址不能为空")
        if not base.endswith("/"):
            base += "/"
        self.base_url = base
        self.username = username or ""
        self.password = password or ""
        self.timeout = float(timeout or 20.0)
        # 默认 opener 会读环境里的代理；企业代理下用户仍然可用，
        # 但本地假服务器（127.0.0.1）在测试里不受影响（urllib 默认绕过 localhost）。
        self._opener = _opener()
        self._made: set[str] = set()

    # ---------------- 路径 ----------------
    def url(self, rel: str, *, collection: bool = False) -> str:
        """把相对路径拼到 base_url 上；每段单独转义，保留 ``/``。"""
        rel = (rel or "").strip("/")
        quoted = urllib.parse.quote(rel, safe="/")
        url = self.base_url + quoted
        if collection and not url.endswith("/"):
            url += "/"
        return url

    def _relative(self, href: str) -> str:
        """PROPFIND 返回的 href → 相对 base_url 的路径。"""
        path = urllib.parse.unquote(urllib.parse.urlsplit(href).path)
        base_path = urllib.parse.unquote(urllib.parse.urlsplit(self.base_url).path)
        base_path = "/" + base_path.strip("/")
        if base_path != "/" and path.lower().startswith(base_path.lower() + "/"):
            path = path[len(base_path) + 1 :]
        elif base_path != "/" and path.lower() == base_path.lower():
            path = ""
        return path.strip("/")

    # ---------------- 请求 ----------------
    def _request(
        self,
        method: str,
        rel: str,
        *,
        data: bytes | None = None,
        headers: dict[str, str] | None = None,
        collection: bool = False,
    ) -> tuple[int, dict[str, str], bytes]:
        url = self.url(rel, collection=collection)
        request = urllib.request.Request(url, data=data, method=method)
        request.add_header("User-Agent", "StockLoc/1.0 (WebDAV sync)")
        if self.username or self.password:
            token = base64.b64encode(
                f"{self.username}:{self.password}".encode("utf-8")
            ).decode("ascii")
            request.add_header("Authorization", "Basic " + token)
        for key, value in (headers or {}).items():
            request.add_header(key, value)
        try:
            with self._opener.open(request, timeout=self.timeout) as response:
                return response.status, dict(response.headers), response.read()
        except urllib.error.HTTPError as exc:
            body = b""
            try:
                body = exc.read()[:4000]
            except Exception:  # 读错误响应体失败也不能盖掉真正的状态码
                pass
            raise _error_for(exc.code, method, url, body) from exc
        except (urllib.error.URLError, http.client.HTTPException, socket.timeout, OSError) as exc:
            raise DavError(f"{method} {url} 失败：{exc}", retryable=True) from exc

    # ---------------- 方法 ----------------
    def propfind(self, rel: str, depth: int = 1) -> list[DavEntry]:
        """列目录；目录不存在抛 ``DavNotFound``（调用方按需吞掉）。"""
        _status, _headers, body = self._request(
            "PROPFIND",
            rel,
            data=PROPFIND_BODY,
            headers={"Depth": str(int(depth)), "Content-Type": PROPFIND_CT},
            collection=True,
        )
        return self._parse_multistatus(body, rel)

    def _parse_multistatus(self, body: bytes, rel: str) -> list[DavEntry]:
        try:
            root = ET.fromstring(body)
        except ET.ParseError as exc:
            raise DavError(
                f"PROPFIND 返回的 XML 解析失败：{exc}", retryable=True
            ) from exc
        wanted = (rel or "").strip("/")
        entries: list[DavEntry] = []
        for response in root.findall(f"{DAV}response"):
            href_el = response.find(f"{DAV}href")
            if href_el is None or not href_el.text:
                continue
            path = self._relative(href_el.text.strip())
            if path == wanted:  # 目录自己那一行
                continue
            prop = response.find(f"{DAV}propstat/{DAV}prop")
            is_dir = (
                prop is not None
                and prop.find(f"{DAV}resourcetype/{DAV}collection") is not None
            )
            size = 0
            etag = ""
            if prop is not None:
                size_el = prop.find(f"{DAV}getcontentlength")
                if size_el is not None and (size_el.text or "").strip().isdigit():
                    size = int((size_el.text or "0").strip())
                etag_el = prop.find(f"{DAV}getetag")
                if etag_el is not None:
                    etag = (etag_el.text or "").strip().strip('"')
            entries.append(
                DavEntry(
                    href=path,
                    name=path.rsplit("/", 1)[-1],
                    is_dir=is_dir,
                    size=size,
                    etag=etag,
                )
            )
        return entries

    def get(self, rel: str) -> bytes:
        _status, _headers, body = self._request("GET", rel)
        return body

    def put(self, rel: str, data: bytes, *, if_none_match: bool = False) -> None:
        headers = {"Content-Type": "application/octet-stream"}
        if if_none_match:
            headers["If-None-Match"] = "*"
        self._request("PUT", rel, data=data, headers=headers)

    def move(self, source: str, destination: str, *, overwrite: bool = False) -> None:
        self._request(
            "MOVE",
            source,
            headers={
                "Destination": self.url(destination),
                "Overwrite": "T" if overwrite else "F",
            },
        )

    def mkcol(self, rel: str) -> None:
        """建目录；已存在（405/301）视为成功。

        少数服务端（包括部分坚果云网关）在目标已存在时返回 409 而不是 405。
        409 也可能是父目录缺失，所以只在 PROPFIND 确认目标确实存在时才当成功。
        """
        try:
            self._request("MKCOL", rel, collection=True)
        except DavError as exc:
            # RFC 4918：目标已存在时 MKCOL 返回 405 METHOD_NOT_ALLOWED。
            if exc.status in (301, 405):
                return
            if exc.status == 409:
                try:
                    self.propfind(rel, 0)
                except DavError:
                    raise exc
                return
            raise

    def ensure_collection(self, rel: str) -> None:
        """逐级建目录；进程内记住建过的，省掉每轮重复 MKCOL。"""
        parts = [part for part in (rel or "").strip("/").split("/") if part]
        for index in range(1, len(parts) + 1):
            sub = "/".join(parts[:index])
            if sub in self._made:
                continue
            self.mkcol(sub)
            self._made.add(sub)

    def delete(self, rel: str) -> None:
        try:
            self._request("DELETE", rel)
        except DavNotFound:
            return
