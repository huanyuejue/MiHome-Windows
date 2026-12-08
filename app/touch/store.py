# SPDX-License-Identifier: GPL-3.0-or-later
# MiHome-Windows: 米家设备的 Windows 桌面控制端
# Copyright (C) 2026 MiHome-Windows contributors
"""Touch 的设置与缓存持久化，以及设备排序。"""

import dataclasses
import json

from PySide6.QtCore import Qt
from PySide6.QtGui import QImage

from app.core import _json_store
from app.core.models import DeviceInfo

SORT_MODES = [("online", "在线优先"), ("type", "设备类型"), ("state", "设备状态"), ("custom", "自定义")]

_SETTINGS = "touch_settings.json"
_CACHE = "touch_cache.json"
IDLE_STEP, IDLE_MAX = 10, 300   # 待机超时的步长与上限（秒）
_DEFAULTS = {
    "lang": "zh", "dark": False, "sort": "online", "desc": False, "order": [], "sizes": {},
    # 待机屏幕：默认全部关闭，用户在「设置」里自己打开
    "idle_timeout": 0,        # 多少秒无操作后显示待机屏；0 = 关闭，最长 IDLE_MAX
    "idle_dim": False,        # 待机时是否降低屏幕亮度（Windows 亮度控制，设备不支持则无效）
    "idle_dim_level": 10,     # 降到的亮度百分比
    "bright_scale": 1.0,      # 亮度读数 / 设置值（本机实测校准，小米平板 2 约 0.32）
    "dim_restore": None,      # 调暗期间记下的原亮度；程序若在此期间崩溃，下次启动据此还原
    "outdoor_weather": True,  # 待机屏显示室外天气（联网；只发送取整后的坐标）
    "idle_left": 0, "idle_right": 0,  # 上次停留的左 / 右半屏页面
    "weather_source": "auto",  # 室外天气的位置来源：auto 自动 / ip 网络定位 / "纬度,经度"（选中的某个候选位置）
    "coord": None,            # 缓存的位置 [纬度, 经度]
    "place_names": {},        # 缓存的地名 {"纬度,经度": {"zh": "...", "en": "..."}}，按坐标记，切换来源不会丢
}


def _read(name: str):
    try:
        return json.loads(_json_store.data_file(name).read_text(encoding="utf-8"))
    except Exception:  # 不存在或损坏：当作没有
        return None


def _write(name: str, data) -> None:
    _json_store.data_file(name).write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")


def load_settings() -> dict:
    s = {**_DEFAULTS, **(_read(_SETTINGS) or {})}
    s["order"], s["sizes"], s["place_names"] = list(s["order"]), dict(s["sizes"]), dict(s["place_names"])  # 不与默认值共用同一个对象
    s["idle_timeout"] = min(s["idle_timeout"], IDLE_MAX)    # 旧版本可选到 30 分钟
    return s


def save_settings(s: dict) -> None:
    _write(_SETTINGS, s)


def load_cache():
    raw = _read(_CACHE)
    if not raw:
        return [], {}
    return [DeviceInfo(**d) for d in raw["devices"]], raw["power"]


def save_cache(devices, power) -> None:
    _write(_CACHE, {"devices": [dataclasses.asdict(d) for d in devices], "power": power})


# ---------- 摄像机大卡片的模糊底图 ----------
# 只存缩到几十像素的版本：放大后就是模糊画面，磁盘上看不出细节

_THUMB_W = 32


def _thumb_file(did: str):
    return _json_store.data_file(f"touch_camera_{did}.png")


def save_thumb(did: str, image: QImage) -> QImage:
    """把一帧画面缩小后保存，返回放大好的模糊图。"""
    tiny = image.scaledToWidth(_THUMB_W, Qt.TransformationMode.SmoothTransformation)
    tiny.save(str(_thumb_file(did)))
    return _soften(tiny)


def load_thumb(did: str) -> QImage | None:
    tiny = QImage(str(_thumb_file(did)))
    return None if tiny.isNull() else _soften(tiny)


def _soften(tiny: QImage) -> QImage:
    return tiny.scaledToWidth(_THUMB_W * 6, Qt.TransformationMode.SmoothTransformation)


def device_type(dev) -> str:
    """spec_type 形如 urn:miot-spec-v2:device:light:...，取第 4 段；无规格时取 model 的第二段。"""
    parts = (dev.spec_type or "").split(":")
    if len(parts) > 3 and parts[3]:
        return parts[3]
    m = dev.model.split(".")
    return m[1] if len(m) > 1 else dev.model


def sort_devices(devs, power: dict, mode: str, desc: bool, order: list[str]) -> list:
    """在线优先 / 类型 / 状态 排序；同级内保持自定义顺序（无记录的排在最后，保持原序）。"""
    idx = {did: i for i, did in enumerate(order)}
    far = len(order)

    def pos(d):
        return idx.get(d.did, far)

    def state_rank(d):
        if not d.online:
            return 3
        s = power.get(d.did)
        return 2 if s is None else (0 if s else 1)

    keys = {
        "custom": pos,
        "online": lambda d: (not d.online, pos(d)),
        "type": lambda d: (device_type(d), pos(d)),
        "state": lambda d: (state_rank(d), pos(d)),
    }
    return sorted(devs, key=keys[mode], reverse=desc and mode != "custom")


def reslot(base: list[str], visible_new: list[str]) -> list[str]:
    """把可见子集的新顺序放回它们在全量顺序中原来占的位置，其余设备不动。"""
    vis = set(visible_new)
    slots = [i for i, did in enumerate(base) if did in vis]
    out = list(base)
    for i, did in zip(slots, visible_new):
        out[i] = did
    return out
