"""打印机在线检测：Windows 用 winspool 的 PRINTER_INFO_2，macOS 用 CUPS 的 lpstat。"""

from __future__ import annotations

import ctypes
import os
import subprocess
import sys

PRINTER_ATTRIBUTE_WORK_OFFLINE = 0x00000400

_STATUS_MESSAGES = (
    (0x00000001, "已暂停"),
    (0x00000002, "错误"),
    (0x00000008, "卡纸"),
    (0x00000010, "缺纸"),
    (0x00000040, "纸张问题"),
    (0x00000080, "离线"),
    (0x00000800, "出纸盒满"),
    (0x00001000, "不可用"),
    (0x00040000, "缺墨/缺碳带"),
    (0x00080000, "需要人工处理"),
    (0x00200000, "盖子打开"),
    (0x00400000, "打印机状态未知"),
    (0x01000000, "打印服务器离线"),
)


def printer_online(name: str) -> tuple[bool, str]:
    """返回 (是否在线, 原因)。离线、缺纸、暂停等都算不可打印。"""
    if sys.platform == "win32":
        return _windows_printer_online(name)
    if sys.platform == "darwin":
        return _mac_printer_online(name)
    return False, "仅支持 Windows 和 macOS"


def _mac_printer_online(name: str) -> tuple[bool, str]:
    """用 CUPS 的 lpstat 看队列状态；输出强制英文，便于判断关键字。"""
    env = {**os.environ, "LC_ALL": "C", "LANG": "C"}
    try:
        proc = subprocess.run(
            ["lpstat", "-p", name],
            capture_output=True,
            text=True,
            timeout=5,
            env=env,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        return False, f"无法查询打印机（{exc}）"
    text = f"{proc.stdout}\n{proc.stderr}".strip()
    lower = text.lower()
    if proc.returncode != 0 or "unknown printer" in lower or not lower:
        return False, "找不到打印机"
    if " is idle" in lower or "now printing" in lower:
        return True, "在线"
    if "disabled" in lower:
        reason = text.split("-", 1)[1].strip() if "-" in text else ""
        return False, f"已停用（{reason}）" if reason else "已停用"
    return False, "打印机不可用"


def _windows_printer_online(name: str) -> tuple[bool, str]:
    from ctypes import wintypes

    class _PRINTER_INFO_2(ctypes.Structure):
        _fields_ = [
            ("pServerName", wintypes.LPWSTR),
            ("pPrinterName", wintypes.LPWSTR),
            ("pShareName", wintypes.LPWSTR),
            ("pPortName", wintypes.LPWSTR),
            ("pDriverName", wintypes.LPWSTR),
            ("pComment", wintypes.LPWSTR),
            ("pLocation", wintypes.LPWSTR),
            ("pDevMode", ctypes.c_void_p),
            ("pSepFile", wintypes.LPWSTR),
            ("pPrintProcessor", wintypes.LPWSTR),
            ("pDatatype", wintypes.LPWSTR),
            ("pParameters", wintypes.LPWSTR),
            ("pSecurityDescriptor", ctypes.c_void_p),
            ("Attributes", wintypes.DWORD),
            ("Priority", wintypes.DWORD),
            ("DefaultPriority", wintypes.DWORD),
            ("StartTime", wintypes.DWORD),
            ("UntilTime", wintypes.DWORD),
            ("Status", wintypes.DWORD),
            ("cJobs", wintypes.DWORD),
            ("AveragePPM", wintypes.DWORD),
        ]

    spool = ctypes.WinDLL("winspool.drv", use_last_error=True)
    spool.OpenPrinterW.argtypes = [
        wintypes.LPWSTR,
        ctypes.POINTER(wintypes.HANDLE),
        ctypes.c_void_p,
    ]
    spool.OpenPrinterW.restype = wintypes.BOOL
    spool.GetPrinterW.argtypes = [
        wintypes.HANDLE,
        wintypes.DWORD,
        ctypes.c_void_p,
        wintypes.DWORD,
        ctypes.POINTER(wintypes.DWORD),
    ]
    spool.GetPrinterW.restype = wintypes.BOOL
    spool.ClosePrinter.argtypes = [wintypes.HANDLE]
    spool.ClosePrinter.restype = wintypes.BOOL

    handle = wintypes.HANDLE()
    if not spool.OpenPrinterW(name, ctypes.byref(handle), None):
        return False, f"无法打开打印机（错误码 {ctypes.get_last_error()}）"

    try:
        needed = wintypes.DWORD()
        spool.GetPrinterW(handle, 2, None, 0, ctypes.byref(needed))
        buffer = ctypes.create_string_buffer(needed.value)
        if not spool.GetPrinterW(handle, 2, buffer, needed.value, ctypes.byref(needed)):
            return False, f"读取打印机状态失败（错误码 {ctypes.get_last_error()}）"
        info = ctypes.cast(buffer, ctypes.POINTER(_PRINTER_INFO_2)).contents
        attributes = int(info.Attributes)
        status = int(info.Status)
    finally:
        spool.ClosePrinter(handle)

    reasons: list[str] = []
    if attributes & PRINTER_ATTRIBUTE_WORK_OFFLINE:
        reasons.append("离线")
    reasons.extend(text for bit, text in _STATUS_MESSAGES if status & bit)
    if reasons:
        return False, "、".join(dict.fromkeys(reasons))
    return True, "在线"
