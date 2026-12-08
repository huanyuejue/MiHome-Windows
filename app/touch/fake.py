# SPDX-License-Identifier: GPL-3.0-or-later
# MiHome-Windows: 米家设备的 Windows 桌面控制端
# Copyright (C) 2026 MiHome-Windows contributors
"""离线假服务：与 MijiaService 的 Touch 所用子集同形，供测试与 --fake 演示。"""

import dataclasses
import time

from app.core.models import ActionInfo, DeviceDetail, DeviceInfo, PropInfo, SceneInfo


class FakeService:
    def __init__(self, logged_in: bool = True, delay: float = 0.0, count: int = 40):
        self.logged_in = logged_in
        self.delay = delay
        rooms = [("我的家", "客厅"), ("我的家", "卧室"), ("我的家", "厨房")]
        self.devices = [
            DeviceInfo(did=str(i), name=f"设备 {i}", model="fake.light.v1",
                       home_name=rooms[i % 3][0], room_name=rooms[i % 3][1],
                       online=(i % 7 != 0))
            for i in range(count)
        ]
        self.state = {d.did: (None if int(d.did) % 11 == 10 else int(d.did) % 2 == 0)
                      for d in self.devices}
        self.scene_runs: list[str] = []
        self.props: dict = {}
        self.writes: list = []

    def _wait(self):
        if self.delay:
            time.sleep(self.delay)

    def login_status(self) -> bool:
        return self.logged_in

    def qr_login_begin(self):
        self._wait()
        return {"loginUrl": "https://example.invalid/fake-login"}

    def qr_login_wait(self, data) -> None:
        self._wait()
        self.logged_in = True

    def list_devices(self):
        self._wait()
        return [dataclasses.replace(d) for d in self.devices]   # 与真实服务一样每次返回全新的对象

    def power_states(self, dids):
        self._wait()
        return {d: self.state.get(d) for d in dids}

    def toggle_power(self, did, current=None):
        self._wait()
        cur = self.state[did] if current is None else current
        self.state[did] = not cur
        return self.state[did]

    def scene_list(self, home_name=None):
        self._wait()
        return [SceneInfo(scene_id=f"s{i}", name=n, home_id="h1", home_name="我的家")
                for i, n in enumerate(["回家", "离家", "睡眠", "观影"])]

    def run_scene(self, scene) -> None:
        self._wait()
        self.scene_runs.append(scene.scene_id)

    def icon_urls(self, models):
        return {m: None for m in models}

    def icon_file(self, model, url):
        return None

    def set_power_state(self, did, state):
        self._wait()
        self.state[did] = state

    def cloud_request(self, uri, data):
        raise RuntimeError("演示数据里没有真实摄像机")

    def local_ip(self, did):
        return ""

    def device_detail(self, did):
        self._wait()
        enum = [{"value": 0, "description": "Auto", "desc_zh_cn": "自动"},
                {"value": 1, "description": "Sleep", "desc_zh_cn": "睡眠"}]
        props = [PropInfo("on", "Switch Status / 开关", "bool", True, True),
                 PropInfo("brightness", "Brightness / 亮度", "int", True, True, range=(1, 100, 1)),
                 PropInfo("mode", "Mode / 模式", "uint", True, True, value_list=enum),
                 PropInfo("temp", "Temperature / 温度", "float", True, False)]
        return DeviceDetail(did, f"设备 {did}", "fake.light.v1", props, [ActionInfo("toggle", "Toggle / 切换")])

    def read_props(self, did, names):
        self._wait()
        return {n: self.props.get(n, {"on": True, "brightness": 40, "mode": 1, "temp": 25.5}.get(n)) for n in names}

    def write_prop(self, did, name, value):
        self._wait()
        self.props[name] = value
        self.writes.append((name, value))

    def run_action(self, did, name, params=None):
        self._wait()
        self.writes.append(("action", name))

    def device_locations(self):
        self.location_calls = getattr(self, "location_calls", 0) + 1
        return [(34.27, 108.95, "客厅音箱"), (31.23, 121.47, "上海的家")]

    def localized_product_names(self, dids, names):
        return {d: self.name_map[d] for d in dids if d in getattr(self, "name_map", {})}

    def cached_product_page_names(self, models):
        return {m: n for m, n in getattr(self, "page_names", {}).items() if m in models}
