# SPDX-License-Identifier: GPL-3.0-or-later
# MiHome-Windows: 米家设备的 Windows 桌面控制端
# Copyright (C) 2026 MiHome-Windows contributors
"""中控模式用到的系统功能：阻止熄屏与睡眠、读取电量（仅 Windows）。"""

import ctypes

# ES_CONTINUOUS | ES_SYSTEM_REQUIRED | ES_DISPLAY_REQUIRED
_ON = 0x80000000 | 0x00000001 | 0x00000002
_OFF = 0x80000000


def keep_awake(on: bool) -> None:
    if hasattr(ctypes, "windll"):
        ctypes.windll.kernel32.SetThreadExecutionState(_ON if on else _OFF)


class _PowerStatus(ctypes.Structure):
    """Win32 的 SYSTEM_POWER_STATUS。"""
    _fields_ = [("ac_line", ctypes.c_ubyte), ("flag", ctypes.c_ubyte), ("percent", ctypes.c_ubyte),
                ("system_flag", ctypes.c_ubyte), ("life_time", ctypes.c_uint32), ("full_life_time", ctypes.c_uint32)]


def battery() -> tuple[int, bool] | None:
    """(电量百分比, 是否接着电源)；没有电池、读不到或不是 Windows 时返回 None。"""
    if not hasattr(ctypes, "windll"):
        return None
    s = _PowerStatus()
    if not ctypes.windll.kernel32.GetSystemPowerStatus(ctypes.byref(s)):
        return None
    if s.flag & 128 or s.percent > 100:      # 128 = 无电池；percent 255 = 未知
        return None
    return s.percent, s.ac_line == 1
