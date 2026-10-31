"""局域网 HTTPS 用的自签证书。

证书放 <数据目录>/tls/，SAN 覆盖 localhost、127.0.0.1、本机 IPv4、机器名（含 .local）
以及面板里配置的域名（默认 stockloc.local，走 mDNS 广播）。
换了 Wi-Fi / IP 变化、或改了域名后，已有的证书不再覆盖新名字，ensure_cert 会自动重签。
"""

from __future__ import annotations

import ipaddress
import logging
import os
import re
import socket
import subprocess
import sys
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path

log = logging.getLogger("stockloc.mobile")

CERT_NAME = "cert.pem"
KEY_NAME = "key.pem"
VALID_DAYS = 825  # iOS 对服务器证书的上限，留足余量

DEFAULT_HOST = "stockloc.local"
HOST_MAX_LEN = 253  # DNS 名字总长上限；单个标签另有 63 的检查


def normalize_host(text: object) -> str:
    """把用户输入的域名收敛成证书 SAN / 面板地址能用的形式。

    小写、去首尾空格和结尾点，只允许 [a-z0-9.-]，至少一个点；任何不合法都回退默认值。
    纯 IP 串（192.168.1.5）会被拒绝：那种情况应该直接用备用 IP 地址。
    """
    raw = str(text or "").strip().lower().rstrip(".")
    if not raw or len(raw) > HOST_MAX_LEN:
        return DEFAULT_HOST
    if not re.fullmatch(r"[a-z0-9.-]+", raw):
        return DEFAULT_HOST
    if "." not in raw or raw.startswith(".") or ".." in raw:
        return DEFAULT_HOST
    labels = raw.split(".")
    for label in labels:
        if not label or len(label) > 63 or label.startswith("-") or label.endswith("-"):
            return DEFAULT_HOST
    # 纯数字结尾不是合法域名；IPv4 字面量单独识别（ipaddress 不认 1.2.3 这种短串）。
    if labels[-1].isdigit():
        return DEFAULT_HOST
    try:
        ipaddress.ip_address(raw)
    except ValueError:
        return raw
    return DEFAULT_HOST


@dataclass(frozen=True)
class CertInfo:
    cert: Path
    key: Path
    created: bool
    dns: tuple[str, ...]
    ips: tuple[str, ...]

    @property
    def allowed_hosts(self) -> frozenset[str]:
        return frozenset(self.dns) | frozenset(self.ips)


def lan_ipv4_addresses() -> list[str]:
    """枚举本机非回环 IPv4。只用于生成 SAN / 显示地址，不保证全部网卡都拿得到。"""
    found: set[str] = set()
    try:
        for info in socket.getaddrinfo(
            socket.gethostname(), None, socket.AF_INET, socket.SOCK_STREAM
        ):
            found.add(info[4][0])
    except OSError:
        pass
    # getaddrinfo 有时只返回一个网卡；UDP connect 不发包，只让系统选出口地址。
    for probe in ("10.255.255.255", "192.168.255.255", "172.31.255.255"):
        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        try:
            sock.connect((probe, 9))
            found.add(sock.getsockname()[0])
        except OSError:
            pass
        finally:
            sock.close()

    result = []
    for text in found:
        try:
            ip = ipaddress.ip_address(text)
        except ValueError:
            continue
        if ip.version != 4 or ip.is_loopback or ip.is_unspecified:
            continue
        if ip.is_link_local:  # 169.254.x.x 手机连不上，也没必要写进证书
            continue
        result.append(str(ip))
    return sorted(set(result))


def local_names(host: str = DEFAULT_HOST) -> tuple[set[str], set[str]]:
    """证书需要的 DNS 名与 IP。host 是面板里配置的域名（不带结尾点）。"""
    host = normalize_host(host)
    machine = (socket.gethostname() or "").strip().lower()
    short = machine.split(".")[0] if machine else ""
    dns = {"localhost", host}
    for name in (machine, short, f"{short}.local" if short else ""):
        if not name:
            continue
        try:
            dns.add(name.encode("idna").decode("ascii"))
        except UnicodeError:
            # 机器名不是合法 DNS 名时跳过，别让证书生成整个失败。
            pass
    ips = {"127.0.0.1", *lan_ipv4_addresses()}
    return dns, ips


def cert_paths(directory: str | Path) -> tuple[Path, Path]:
    base = Path(directory)
    return base / CERT_NAME, base / KEY_NAME


def ensure_cert(directory: str | Path, host: str = DEFAULT_HOST) -> CertInfo:
    """有可用的证书就复用，否则生成一张自签证书。host 变了（SAN 不再覆盖）会重签。"""
    base = Path(directory)
    base.mkdir(parents=True, exist_ok=True)
    _chmod(base, 0o700)
    dns, ips = local_names(host)
    cert_path, key_path = cert_paths(base)

    if cert_path.exists() and key_path.exists() and _covers(cert_path, key_path, dns, ips):
        return CertInfo(
            cert_path, key_path, False, tuple(sorted(dns)), tuple(sorted(ips))
        )

    _generate(cert_path, key_path, dns, ips)
    log.info("已生成手机访问自签证书：%s", cert_path)
    return CertInfo(cert_path, key_path, True, tuple(sorted(dns)), tuple(sorted(ips)))


def _generate(cert_path: Path, key_path: Path, dns: set[str], ips: set[str]) -> None:
    try:
        from cryptography import x509
        from cryptography.hazmat.primitives import hashes, serialization
        from cryptography.hazmat.primitives.asymmetric import rsa
        from cryptography.x509.oid import ExtendedKeyUsageOID, NameOID
    except ImportError as exc:  # 缺依赖时给出能照做的提示，而不是栈
        raise RuntimeError(
            "缺少 cryptography，无法生成 HTTPS 证书。请先运行：pip install cryptography"
        ) from exc

    now = datetime.now(timezone.utc)
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    subject = x509.Name(
        [
            x509.NameAttribute(NameOID.ORGANIZATION_NAME, "StockLoc"),
            x509.NameAttribute(NameOID.COMMON_NAME, "StockLoc"),
        ]
    )
    san = [x509.DNSName(name) for name in sorted(dns)]
    san += [x509.IPAddress(ipaddress.ip_address(ip)) for ip in sorted(ips)]

    cert = (
        x509.CertificateBuilder()
        .subject_name(subject)
        .issuer_name(subject)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - timedelta(days=1))
        .not_valid_after(now + timedelta(days=VALID_DAYS))
        # 自签证书同时当根证书用：手机把它装成受信任的 CA 才能消掉警告。
        .add_extension(x509.BasicConstraints(ca=True, path_length=None), critical=True)
        .add_extension(
            x509.KeyUsage(
                digital_signature=True,
                content_commitment=False,
                key_encipherment=True,
                data_encipherment=False,
                key_agreement=False,
                key_cert_sign=True,
                crl_sign=True,
                encipher_only=False,
                decipher_only=False,
            ),
            critical=True,
        )
        .add_extension(
            x509.ExtendedKeyUsage([ExtendedKeyUsageOID.SERVER_AUTH]), critical=False
        )
        .add_extension(x509.SubjectAlternativeName(san), critical=False)
        .add_extension(
            x509.SubjectKeyIdentifier.from_public_key(key.public_key()), critical=False
        )
        .sign(key, hashes.SHA256())
    )

    key_bytes = key.private_bytes(
        encoding=serialization.Encoding.PEM,
        format=serialization.PrivateFormat.TraditionalOpenSSL,
        encryption_algorithm=serialization.NoEncryption(),
    )
    cert_bytes = cert.public_bytes(serialization.Encoding.PEM)

    # 先写私钥再写证书，两者都原子替换；中途失败最多留下旧的一对。
    _atomic_write(key_path, key_bytes, 0o600)
    _atomic_write(cert_path, cert_bytes, 0o644)
    _harden_key(key_path)


def _covers(cert_path: Path, key_path: Path, dns: set[str], ips: set[str]) -> bool:
    try:
        from cryptography import x509
        from cryptography.hazmat.primitives import serialization

        cert = x509.load_pem_x509_certificate(cert_path.read_bytes())
        expiry = getattr(cert, "not_valid_after_utc", None)
        if expiry is None:
            expiry = cert.not_valid_after.replace(tzinfo=timezone.utc)
        if expiry <= datetime.now(timezone.utc):
            return False

        ext = cert.extensions.get_extension_for_class(
            x509.SubjectAlternativeName
        ).value
        have_dns = set(ext.get_values_for_type(x509.DNSName))
        have_ips = {str(value) for value in ext.get_values_for_type(x509.IPAddress)}
        if not dns.issubset(have_dns) or not ips.issubset(have_ips):
            return False

        # 证书和私钥必须成对，否则 TLS 握手会失败。
        key = serialization.load_pem_private_key(key_path.read_bytes(), password=None)
        left = cert.public_key().public_bytes(
            serialization.Encoding.DER,
            serialization.PublicFormat.SubjectPublicKeyInfo,
        )
        right = key.public_key().public_bytes(
            serialization.Encoding.DER,
            serialization.PublicFormat.SubjectPublicKeyInfo,
        )
        return left == right
    except Exception:
        return False


def _atomic_write(path: Path, data: bytes, mode: int) -> None:
    tmp = path.with_name(path.name + ".tmp")
    with open(tmp, "wb") as handle:
        handle.write(data)
        handle.flush()
        os.fsync(handle.fileno())
    _chmod(tmp, mode)
    os.replace(tmp, path)
    _chmod(path, mode)


def _chmod(path: Path, mode: int) -> None:
    try:
        os.chmod(path, mode)
    except OSError:
        pass


def _harden_key(path: Path) -> None:
    """Windows 上 chmod 只改只读位，再用 icacls 去掉继承 ACL；失败就算了。"""
    if sys.platform != "win32":
        return
    user = os.environ.get("USERNAME") or os.environ.get("USER") or ""
    if not user:
        return
    try:
        subprocess.run(
            ["icacls", str(path), "/inheritance:r", "/grant:r", f"{user}:F"],
            capture_output=True,
            timeout=10,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
    except Exception:
        pass
