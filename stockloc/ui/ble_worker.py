"""BLE 工作进程：在无 Qt 的独立进程里跑 bleak（避免 WinRT/STA 冲突）。

用法：
  python ble_worker.py scan 6
  python ble_worker.py check <address> 10
  python ble_worker.py send <address> 30      打印数据从 stdin 读，发完退出
  python ble_worker.py serve <address> 20     常驻：连上后不断开，stdin 收 4 字节长度 + 数据
"""

from __future__ import annotations

import asyncio
import json
import sys

WRITE_UUID = "0000ff02-0000-1000-8000-00805f9b34fb"
NOTIFY_UUID = "0000ff01-0000-1000-8000-00805f9b34fb"
CHUNK = 170


async def scan(timeout: float) -> list[tuple[str, str, int]]:
    from bleak import BleakScanner

    found = await BleakScanner.discover(timeout=timeout, return_adv=True)
    items = [
        (dev.address, dev.name or "", int(adv.rssi))
        for dev, adv in found.values()
        if dev.name
    ]
    return sorted(items, key=lambda item: -item[2])


async def check(address: str, timeout: float) -> None:
    from bleak import BleakClient

    async with BleakClient(address, timeout=timeout) as client:
        if not client.is_connected:
            raise RuntimeError("BLE 连接失败")


async def send_payload(client, payload: bytes) -> None:
    for start in range(0, len(payload), CHUNK):
        await asyncio.wait_for(
            client.write_gatt_char(
                WRITE_UUID,
                payload[start : start + CHUNK],
                response=True,
            ),
            timeout=3.0,
        )


async def send(address: str, timeout: float, payload: bytes) -> None:
    from bleak import BleakClient

    async with BleakClient(address, timeout=timeout) as client:
        if not client.is_connected:
            raise RuntimeError("BLE 连接失败")
        await send_payload(client, payload)
        await asyncio.sleep(0.5)


async def serve(address: str, timeout: float) -> None:
    """常驻模式：连接只建立一次，打印任务从 stdin 连续读。"""
    from bleak import BleakClient

    loop = asyncio.get_running_loop()
    done = asyncio.Event()
    has_notify = True
    client = None

    def notify(_char, data) -> None:
        if b"dithering_finish" in bytes(data):
            done.set()

    async def connect() -> BleakClient:
        nonlocal has_notify
        new_client = BleakClient(address, timeout=timeout)
        await new_client.connect()
        if not new_client.is_connected:
            raise RuntimeError("BLE 连接失败")
        try:
            await new_client.start_notify(NOTIFY_UUID, notify)
            has_notify = True
        except Exception:  # noqa: BLE001 - 没有通知也能继续打印
            has_notify = False
        return new_client

    try:
        client = await connect()
        print("READY", flush=True)

        while True:
            header = await loop.run_in_executor(None, sys.stdin.buffer.read, 4)
            if len(header) != 4:
                break
            size = int.from_bytes(header, "big")
            if size <= 0 or size > 20_000_000:
                raise RuntimeError("无效的打印任务长度")
            payload = await loop.run_in_executor(None, sys.stdin.buffer.read, size)
            if len(payload) != size:
                break

            if not client.is_connected:
                client = await connect()

            done.clear()
            try:
                await send_payload(client, payload)
                if has_notify:
                    try:
                        await asyncio.wait_for(done.wait(), timeout=5.0)
                    except asyncio.TimeoutError:
                        pass
                print("OK", flush=True)
                # 连续打印时给走纸/蓝牙缓冲一点时间，否则第二张的写入会卡住。
                await asyncio.sleep(1.0)
            except Exception as exc:  # noqa: BLE001 - 交给父进程
                print(f"ERROR {type(exc).__name__}: {exc}".replace("\n", " "), flush=True)
                return
    finally:
        if client is not None and client.is_connected:
            try:
                await client.disconnect()
            except Exception:  # noqa: BLE001
                pass


def main() -> int:
    if len(sys.argv) < 2:
        print("missing mode", file=sys.stderr)
        return 2
    mode = sys.argv[1]
    if mode == "serve":
        address = sys.argv[2]
        timeout = float(sys.argv[3]) if len(sys.argv) > 3 else 20.0
        try:
            asyncio.run(serve(address, timeout))
        except Exception as exc:  # noqa: BLE001 - 父进程按行读取
            print(f"ERROR {type(exc).__name__}: {exc}".replace("\n", " "), flush=True)
            return 1
        return 0

    try:
        if mode == "scan":
            timeout = float(sys.argv[2]) if len(sys.argv) > 2 else 6.0
            print(json.dumps(asyncio.run(scan(timeout))))
        elif mode == "check":
            address = sys.argv[2]
            timeout = float(sys.argv[3]) if len(sys.argv) > 3 else 10.0
            asyncio.run(asyncio.wait_for(check(address, timeout), timeout=timeout + 5))
            print("ok")
        elif mode == "send":
            address = sys.argv[2]
            timeout = float(sys.argv[3]) if len(sys.argv) > 3 else 30.0
            payload = sys.stdin.buffer.read()
            asyncio.run(
                asyncio.wait_for(send(address, timeout, payload), timeout=timeout + 10)
            )
            print("ok")
        else:
            print("unknown mode", file=sys.stderr)
            return 2
    except Exception as exc:  # noqa: BLE001 - 交给父进程显示
        print(f"{type(exc).__name__}: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
