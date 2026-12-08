# SPDX-License-Identifier: GPL-3.0-or-later
# MiHome-Windows: 米家设备的 Windows 桌面控制端
# Copyright (C) 2026 MiHome-Windows contributors
"""室内温度 / 湿度 / PM2.5：从已有设备里读（空气净化器、温湿度计、空气检测仪等），没有对应设备就返回空。

首次会为每台候选设备查一次规格，确定它有哪些读数，之后只读那几个属性。
多台设备的同类读数取中位数，避免个别设备放在窗边、灶台旁带来的偏差。
"""

import statistics
from dataclasses import dataclass

from app.touch.store import device_type

# 可能带室内温湿度 / PM2.5 的设备类型（取自 MIoT 规格的设备类别）
_TYPES = {"air-purifier", "air-monitor", "air-fresh", "temperature-humidity-sensor", "humidifier",
          "thermostat", "air-conditioner", "heater", "dehumidifier"}
_MAX_DEVICES = 8
_HUMIDITY_NAMES = ("relative-humidity", "humidity")


@dataclass
class Indoor:
    temp: float | None = None
    humidity: float | None = None
    pm25: float | None = None

    @property
    def empty(self) -> bool:
        return self.temp is None and self.humidity is None and self.pm25 is None


def _num(v):
    return float(v) if isinstance(v, (int, float)) and not isinstance(v, bool) else None


class IndoorReader:
    def __init__(self, svc):
        self._svc = svc
        self._plan: dict[str, dict[str, str] | None] = {}  # did -> {"temp": 属性名, "hum": ..., "pm25": ...} 或 None（无读数）

    def _discover(self, did: str) -> dict[str, str] | None:
        names = {p.name for p in self._svc.device_detail(did).props if p.readable}
        plan = {}
        if "temperature" in names:
            plan["temp"] = "temperature"
        hum = next((n for n in _HUMIDITY_NAMES if n in names), None)
        if hum:
            plan["hum"] = hum
        if "pm2.5-density" in names:
            plan["pm25"] = "pm2.5-density"
        return plan or None

    def read(self, devices: list) -> Indoor:
        """读取所有候选设备并汇总；单台设备失败（离线、云端出错）只跳过它。"""
        got: dict[str, list[float]] = {"temp": [], "hum": [], "pm25": []}
        for d in [d for d in devices if d.online and device_type(d) in _TYPES][:_MAX_DEVICES]:
            try:
                if d.did not in self._plan:
                    self._plan[d.did] = self._discover(d.did)
                plan = self._plan[d.did]
                if not plan:
                    continue
                vals = self._svc.read_props(d.did, list(plan.values()))
            except Exception:
                continue
            for key, name in plan.items():
                v = _num(vals.get(name))
                if v is not None:
                    got[key].append(v)

        def med(xs):
            return round(statistics.median(xs), 1) if xs else None

        return Indoor(temp=med(got["temp"]), humidity=med(got["hum"]), pm25=med(got["pm25"]))
