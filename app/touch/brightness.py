# SPDX-License-Identifier: GPL-3.0-or-later
# MiHome-Windows: 米家设备的 Windows 桌面控制端
# Copyright (C) 2026 MiHome-Windows contributors
"""屏幕亮度控制（Windows WMI）：待机时调暗、唤醒时恢复，以及待机屏上的亮度滑块。

PowerShell 冷启动在低配平板上要 3.5 秒，如果每次调亮度都启动一次，唤醒后屏幕会暗着等好几秒。
所以后端启动一个**常驻**的 PowerShell 进程，只付一次启动代价，之后每次调整只需几十毫秒；
它只在开启「待机降低亮度」或点了待机屏的亮度图标时才启动；后一种情况用完即关。

控制器在单独的后台线程里按顺序执行命令（调暗、恢复不会乱序，也不会卡住界面）。
调暗前的亮度会通过 on_saved 回调交出去持久化：万一程序在调暗期间崩溃，下次启动能把亮度还原，
不会让屏幕一直暗着。

**读数和设置值不一定是同一个刻度**：在小米平板 2 上实测，设置 100 读回来是 32，设置 50 读回来是 16
（读数 ≈ 0.32 × 设置值，且稳定）。如果照搬「读到 30 就设回 30」，屏幕会被永久调暗到约 30%。
所以恢复时先按「读数 = 设置值」试一次，读回来对不上就设一次 100 测出这台设备的比例系数，再换算。
"""

import queue
import subprocess
import sys
import threading

_GET = "(Get-CimInstance -Namespace root/WMI -ClassName WmiMonitorBrightness | Select-Object -First 1).CurrentBrightness"
_SET = ("Get-CimInstance -Namespace root/WMI -ClassName WmiMonitorBrightnessMethods | Select-Object -First 1 | "
        "Invoke-CimMethod -MethodName WmiSetBrightness -Arguments @{{Timeout=1;Brightness={}}} | Out-Null")
_LOOP = ("$ErrorActionPreference='Stop'; while ($true) { $l=[Console]::In.ReadLine(); if ($null -eq $l) { break }; "
         "try { Invoke-Expression $l } catch { 'ERR' }; '__DONE__' }")
_NO_WINDOW = 0x08000000  # CREATE_NO_WINDOW


class PowerShellBackend:
    """通过常驻 PowerShell 读写 WMI 亮度。get() 读不到（不支持）返回 None。"""

    def __init__(self):
        self._p = None

    def _run(self, line: str) -> list[str]:
        if self._p is None or self._p.poll() is not None:
            self._p = subprocess.Popen(
                ["powershell", "-NoProfile", "-NoLogo", "-NonInteractive", "-Command", _LOOP],
                stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                text=True, encoding="utf-8", bufsize=1,
                creationflags=_NO_WINDOW if sys.platform == "win32" else 0)
        self._p.stdin.write(line + "\n")
        self._p.stdin.flush()
        out = []
        while True:
            s = self._p.stdout.readline()
            if not s or s.strip() == "__DONE__":
                return out
            out.append(s.strip())

    def get(self) -> int | None:
        try:
            for s in self._run(_GET):
                if s.isdigit():
                    return int(s)
        except OSError:  # 没有 powershell
            pass
        return None

    def set(self, level: int) -> None:
        self._run(_SET.format(int(level)))

    def close(self) -> None:
        if self._p is not None and self._p.poll() is None:
            try:
                self._p.stdin.close()
                self._p.wait(2)
            except (OSError, subprocess.TimeoutExpired):
                self._p.kill()


class Brightness:
    """后台线程里顺序执行：探测 / 调暗 / 恢复。backend 需有 get()->int|None、set(int)、close()。"""

    def __init__(self, backend=None, on_saved=None):
        self._backend = backend or PowerShellBackend()
        self._on_saved = on_saved   # 调暗前的亮度（None 表示已恢复）：交给调用方持久化
        self._q: queue.Queue = queue.Queue()
        self._saved: int | None = None
        self._target = 0                    # 滑块最新的目标值
        self._set_pending = False
        self.available: bool | None = None  # None = 还没探测完
        self._thread: threading.Thread | None = None
        self._done = threading.Event()

    def _ensure_thread(self) -> None:
        if self._thread is None:
            self._thread = threading.Thread(target=self._work, name="touch-brightness", daemon=True)
            self._thread.start()

    def probe(self) -> None:
        """探测是否支持亮度调节，并预热后端（只在用户开启相关选项时调用）。"""
        self._ensure_thread()
        self._q.put(("probe", None))

    def dim(self, level: int) -> None:
        """调暗到 level%；当前亮度本来就更低则不动，调暗前的亮度会被记住。"""
        self._ensure_thread()
        self._q.put(("dim", level))

    def restore(self, value: int | None = None) -> None:
        """恢复亮度；value 给定则恢复到该值（用于崩溃后启动时还原），否则恢复到调暗前记住的值。"""
        self._ensure_thread()
        self._q.put(("restore", value))

    def read(self, callback) -> None:
        """读当前亮度，结果（读数或 None）在后台线程里交给 callback。"""
        self._ensure_thread()
        self._q.put(("read", callback))

    def set(self, level: int) -> None:
        """用户手动设置亮度。拖动时会连续调用，排队中的设置合并成最新值；
        手动设过之后就以它为准，唤醒时不再恢复调暗前的亮度。"""
        self._ensure_thread()
        self._target = level
        if not self._set_pending:
            self._set_pending = True
            self._q.put(("set", None))

    def release(self) -> None:
        """关掉常驻进程省内存，下次用到时自动重新启动。"""
        self._ensure_thread()
        self._q.put(("release", None))

    def wait_idle(self, timeout: float = 5.0) -> bool:
        """等队列里已提交的命令都执行完（测试与退出时用）。"""
        self._ensure_thread()
        self._done.clear()
        self._q.put(("flush", None))
        return self._done.wait(timeout)

    def shutdown(self) -> None:
        """退出：若仍处于调暗状态先恢复，再关闭后端。"""
        if self._thread is None:
            return
        self._q.put(("restore", None))
        self._q.put(("quit", None))
        self._thread.join(8)

    def _restore_reading(self, reading: int) -> None:
        """把屏幕恢复到「读数为 reading」的亮度。

        先假设读数与设置值同刻度，直接设回去；读回来对不上说明本设备两者刻度不一致，
        此时设一次 100 测出比例系数 k（读数 / 100），再设回 reading / k（接近 100 就保持在 100）。
        """
        self._backend.set(reading)
        now = self._backend.get()
        if now is None or abs(now - reading) <= max(2, reading * 0.1):
            return
        self._backend.set(100)
        full = self._backend.get()
        if not full:
            return                       # 读不到就保持在最亮：宁可亮也不要让屏幕一直暗着
        target = min(100, max(1, round(reading * 100 / full)))
        if target < 97:
            self._backend.set(target)

    def _work(self) -> None:
        while True:
            cmd, arg = self._q.get()
            try:
                if cmd == "probe":
                    self.available = self._backend.get() is not None
                elif cmd == "dim":
                    cur = self._backend.get()
                    if cur is None:
                        self.available = False
                    else:
                        self.available = True
                        if self._saved is None and cur > arg:
                            self._saved = cur
                            if self._on_saved:
                                self._on_saved(cur)
                            self._backend.set(arg)
                elif cmd == "restore":
                    target = arg if arg is not None else self._saved
                    if target is not None:
                        self._restore_reading(target)
                    self._saved = None
                    if self._on_saved:
                        self._on_saved(None)
                elif cmd == "read":
                    arg(self._backend.get())
                elif cmd == "set":
                    self._set_pending = False
                    self._backend.set(self._target)
                    if self._saved is not None:
                        self._saved = None
                        if self._on_saved:
                            self._on_saved(None)
                elif cmd == "release":
                    self._backend.close()
                elif cmd == "flush":
                    self._done.set()
                elif cmd == "quit":
                    self._backend.close()
                    return
            except Exception:  # 亮度是锦上添花：后端出错只当作不可用，不影响主程序
                self.available = False
