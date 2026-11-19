"""全局功能开关：从远端 ``control.json`` 读一个开关，用来临时停用某个功能。

目前只控制「焊接」页。设计原则：

* **只做开关，不做授权**：没有许可证、没有账号、不绑机器。
* **拿不到就当作没关**：文件 404、断网、JSON 坏了，一律按「功能可用」处理，
  绝不让一个挂掉的静态站把用户卡死。
* **缓存兜底**：每次成功读到的原文存进 ``QSettings``，下次断网时沿用上一次的结果，
  所以「关掉」这个决定在离线机器上也能一直生效。
* 文件格式（``docs/官网/control.json``）：:

      {
        "schema": 1,
        "issued": "2026-11-10T08:00:00Z",
        "features": {
          "weld": {"enabled": false, "message": "焊接辅助已暂停使用。"}
        }
      }

  以后要停用别的功能，加一个 ``features.<名字>`` 就行，客户端按名字取。
"""

from __future__ import annotations

import json
import os
import socket
import time
import urllib.error
import urllib.request
from dataclasses import dataclass
from typing import Any

from . import __version__

# 换仓库 / 换域名时改这一行；也可以在 QSettings("stockloc","control").url 里覆盖，
# 或者临时用环境变量 STOCKLOC_CONTROL_URL 指到别处（调试/自检用，不写进代码）。
DEFAULT_URL = "https://liufu250.github.io/-/control.json"
ENV_URL = "STOCKLOC_CONTROL_URL"

MAX_BYTES = 64 * 1024
TIMEOUT = 8.0
_USER_AGENT = f"StockLoc/{__version__} (control)"

# 客户端多久看一次远端开关（秒）。启动时先看一次缓存，6 秒后再联网。
CHECK_INTERVAL = 6 * 60 * 60


class ControlError(RuntimeError):
    """读/解析 switch 文件失败；message 已经是中文。"""


@dataclass(frozen=True)
class Feature:
    enabled: bool = True
    message: str = ""
    source: str = "default"
    checked_at: float = 0.0


_FEATURES: dict[str, Feature] = {}
_CHECKED_AT = 0.0
_LAST_ERROR = ""
_CACHE_LOADED = False


# ---------------- 配置 / 缓存 ----------------
def _settings():
    """测试可替换的 QSettings 入口；生产固定 ``stockloc/control``。"""
    from PySide6.QtCore import QSettings

    return QSettings("stockloc", "control")


def url() -> str:
    """远端开关地址：环境变量 > 设置里填的 > 内置默认。"""
    env = os.environ.get(ENV_URL, "").strip()
    if env:
        return env
    try:
        override = str(_settings().value("url", "") or "").strip()
    except Exception:
        override = ""
    return override or DEFAULT_URL


def _save_cache(text: str) -> None:
    try:
        settings = _settings()
        settings.setValue("cache", text)
        settings.setValue("cache_at", int(time.time()))
        settings.sync()
    except Exception:
        pass


def _read_cache() -> str:
    try:
        return str(_settings().value("cache", "") or "")
    except Exception:
        return ""


# ---------------- 解析 ----------------
def parse_control(text: str) -> dict[str, Feature]:
    """把 ``control.json`` 解析成 ``{名字: Feature}``；格式不对抛 :class:`ControlError`。"""
    try:
        data = json.loads(text)
    except ValueError as exc:
        raise ControlError("开关文件不是合法 JSON") from exc
    if not isinstance(data, dict):
        raise ControlError("开关文件顶层应为对象")

    schema = data.get("schema", 1)
    if schema != 1:
        raise ControlError(f"不认识的开关文件版本：{schema!r}")

    raw_features = data.get("features", {})
    if not isinstance(raw_features, dict):
        raise ControlError("features 应为对象")

    features: dict[str, Feature] = {}
    for name, raw in raw_features.items():
        if not isinstance(raw, dict):
            raise ControlError(f"features.{name} 应为对象")
        enabled = raw.get("enabled", True)
        if not isinstance(enabled, bool):
            raise ControlError(f"features.{name}.enabled 应为 true / false")
        message = raw.get("message", "")
        if not isinstance(message, str):
            raise ControlError(f"features.{name}.message 应为字符串")
        features[str(name)] = Feature(enabled=enabled, message=message.strip())
    return features


def _apply(features: dict[str, Feature], source: str) -> None:
    global _FEATURES, _CHECKED_AT
    stamp = time.time()
    _FEATURES = {name: Feature(item.enabled, item.message, source, stamp) for name, item in features.items()}
    _CHECKED_AT = stamp


def _apply_text(text: str, source: str) -> bool:
    try:
        features = parse_control(text)
    except ControlError:
        return False
    _apply(features, source)
    return True


def load_cache_once() -> None:
    """进程内只读一次缓存；之后都用内存里的状态。"""
    global _CACHE_LOADED
    if _CACHE_LOADED:
        return
    _CACHE_LOADED = True
    text = _read_cache()
    if text:
        _apply_text(text, "cache")


# ---------------- 网络 ----------------
def fetch(target: str, timeout: float = TIMEOUT) -> str | None:
    """拉开关文件；``None`` 表示服务器上还没有这个文件（= 不关任何功能）。"""
    request = urllib.request.Request(
        target,
        headers={"User-Agent": _USER_AGENT, "Cache-Control": "no-cache"},
    )
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            body = response.read(MAX_BYTES + 1)
    except urllib.error.HTTPError as exc:
        exc.close()
        if exc.code == 404:
            return None
        raise ControlError(f"读取开关失败（HTTP {exc.code}）") from exc
    except (urllib.error.URLError, socket.timeout, TimeoutError) as exc:
        raise ControlError(f"读取开关失败：{getattr(exc, 'reason', exc)}") from exc
    except OSError as exc:
        raise ControlError(f"读取开关失败：{exc}") from exc
    if len(body) > MAX_BYTES:
        raise ControlError("开关文件过大，已拒绝")
    return body.decode("utf-8", errors="replace")


def refresh(timeout: float = TIMEOUT) -> bool:
    """拉一次远端开关；返回是否拿到了可用结果（失败时保留现有状态）。"""
    global _LAST_ERROR
    load_cache_once()
    target = url()
    if not target:
        return False
    try:
        text = fetch(target, timeout)
    except ControlError as exc:
        _LAST_ERROR = str(exc)
        return False

    if text is None:  # 文件不存在：当作没有任何开关
        _apply({}, "remote-empty")
        _save_cache("")
        _LAST_ERROR = ""
        return True

    if not _apply_text(text, "remote"):
        _LAST_ERROR = "开关文件格式不对，已忽略"
        return False

    _save_cache(text)
    _LAST_ERROR = ""
    return True


# ---------------- 查询 ----------------
def feature(name: str) -> Feature:
    load_cache_once()
    return _FEATURES.get(name, Feature())


def weld_enabled() -> bool:
    return feature("weld").enabled


def weld_message() -> str:
    return feature("weld").message


def last_error() -> str:
    return _LAST_ERROR


def snapshot() -> dict[str, Any]:
    """给「关于 / 诊断」用的只读快照。"""
    load_cache_once()
    return {
        "url": url(),
        "checked_at": _CHECKED_AT,
        "error": _LAST_ERROR,
        "features": {
            name: {"enabled": item.enabled, "message": item.message, "source": item.source}
            for name, item in _FEATURES.items()
        },
    }


def reset_cache_loaded() -> None:
    """测试用：让下一次查询重新读 QSettings 缓存。"""
    global _CACHE_LOADED
    _CACHE_LOADED = False
