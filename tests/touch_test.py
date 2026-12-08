# SPDX-License-Identifier: GPL-3.0-or-later
"""Touch 离线回归：假服务驱动登录、加载、排序、开关、详情、自动化、拖动、滚动、夜间模式。"""

import os
import time

os.environ["QT_QPA_PLATFORM"] = "offscreen"
# 离屏平台默认没有系统字体，文字会变成「方框」、宽度严重失真；指向 Windows 字体目录，让文字度量与真机一致
_FONTS = os.path.join(os.environ.get("WINDIR", r"C:\Windows"), "Fonts")
if os.path.isdir(_FONTS):
    os.environ.setdefault("QT_QPA_FONTDIR", _FONTS)

from tests._isolate import isolate

isolate()

from PySide6.QtCore import QEvent, QPointF, Qt
from PySide6.QtGui import QImage
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QLabel, QPushButton, QSlider

app = QApplication([])

from app.touch import store
from app.touch.cards import power_center
from app.touch.fake import FakeService
from app.touch.sheet import Switch
from app.touch.window import PAGE_DEVICES, PAGE_LOGIN, PAGE_SCENES, TouchWindow


def pump(until, timeout=5.0):
    end = time.time() + timeout
    while time.time() < end:
        app.processEvents()
        if until():
            return True
        time.sleep(0.01)
    return False


def wait(sec):
    pump(lambda: False, sec)


def check(cond, msg):
    print(("PASS " if cond else "FAIL ") + msg)
    if not cond:
        raise SystemExit(1)


def new_window(svc, **kw):
    w = TouchWindow(svc, state_refresh_ms=0, list_refresh_ms=0, use_cache=False, **kw)
    w.resize(1000, 700)
    w.show()
    w.start()
    return w


def card_center(grid, i):
    return grid._card_rect(i).center().toPoint()


# ---- 存储层单元：排序与重排 ----
svc0 = FakeService()
power0 = {d.did: svc0.state[d.did] for d in svc0.devices}
by_online = store.sort_devices(svc0.devices, power0, "online", False, [])
check(all(d.online for d in by_online[:30]) and not by_online[-1].online is True, "在线优先：在线设备排在前面")
check(store.sort_devices(svc0.devices, power0, "online", True, [])[0].online is False, "降序：离线在前")
by_state = store.sort_devices(svc0.devices, power0, "state", False, [])
check(by_state[0].online and power0[by_state[0].did] is True, "按状态：开的在最前")
check(store.reslot(["a", "b", "c", "d"], ["c", "a"]) == ["c", "b", "a", "d"], "reslot 只重排可见子集的位置")

# ---- 登录 → 加载 ----
svc = FakeService(logged_in=False, delay=0.05)
w = new_window(svc)
check(pump(lambda: w.login_qr.pixmap() is not None and not w.login_qr.pixmap().isNull()), "显示登录二维码")
check(w.stack.currentIndex() == PAGE_LOGIN, "停在登录页")
check(pump(lambda: w.stack.currentIndex() == PAGE_DEVICES), "扫码后进入设备页")
check(pump(lambda: w.cp.power and not w._state_loading), "设备与开关状态加载完成")
check(len(w.dev_grid.items) == 40, "40 台设备")
check(all(d.online for d in w.dev_grid.items[:5]), "默认在线优先")

# ---- 房间过滤 ----
rooms = {f"{d.home_name}/{d.room_name}" for d in w.all_devices}
w._select_room(sorted(rooms)[0])
n = len(w.dev_grid.items)
check(0 < n < 40, f"房间过滤生效（{n} 台）")
w._select_room("")
check(len(w.dev_grid.items) == 40, "切回全屋")

# ---- 开关：点电源键 → 转圈 → 云端返回后才变化 ----
i = next(i for i, d in enumerate(w.dev_grid.items) if d.online and w.cp.power.get(d.did) is not None)
dev = w.dev_grid.items[i]
before = svc.state[dev.did]
c = power_center(w.dev_grid.cell_w) + w.dev_grid._card_rect(i).topLeft()
QTest.mouseClick(w.dev_grid, Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier, c.toPoint())
check(dev.did in w.cp.busy and w._anim.isActive(), "点电源键后进入忙碌态（转圈）")
check(w.cp.power[dev.did] == before, "云端返回前显示状态不变（无乐观更新）")
check(pump(lambda: dev.did not in w.cp.busy), "操作完成，忙碌态清除")
check(svc.state[dev.did] == (not before) and w.cp.power[dev.did] == (not before), "状态翻转")
check(pump(lambda: not w._anim.isActive()), "忙碌结束后动画定时器停止")

# ---- 点卡片主体：二级弹出详情 ----
i = next(i for i, d in enumerate(w.dev_grid.items) if d.online)
p = w.dev_grid._card_rect(i).topLeft().toPoint() + QPointF(30, 120).toPoint()
QTest.mouseClick(w.dev_grid, Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier, p)
check(w.overlay.isVisible(), "点卡片主体弹出详情")
check(pump(lambda: any(isinstance(x, QSlider) for x in w.overlay.findChildren(QSlider))), "详情生成了数值滑块")
pills = [x for x in w.overlay.findChildren(QPushButton) if x.objectName() == "pill"]
tiles = [x for x in w.overlay.findChildren(QPushButton) if x.objectName() == "tile"]
check(len(pills) == 5 and len(tiles) == 1, f"枚举胶囊 2 + 卡片大小 3 = {len(pills)} 个、动作瓷砖 {len(tiles)} 个")
sw = w.overlay.findChildren(Switch)[0]
sw.click()
check(not sw.isEnabled(), "写入期间开关置灰")
check("亮度" in " ".join(x.text() for x in w.overlay.findChildren(QLabel)) and "Brightness" not in " ".join(
    x.text() for x in w.overlay.findChildren(QLabel)), "中文模式下详情只显示中文")
check(pump(lambda: sw.isEnabled()) and ("on", sw.isChecked()) in svc.writes, "云端返回后恢复并写入成功")
pills[3].click()
check(pump(lambda: ("mode", 0) in svc.writes), "枚举胶囊写入")
tiles[0].click()
check(pump(lambda: ("action", "toggle") in svc.writes), "动作瓷砖执行")
from app.touch.sheet import PowerButton
hero = w.overlay.findChildren(PowerButton)
check(len(hero) == 1, "详情顶部有大电源键")
w.overlay.hide()

# ---- 弹层宽度：在最小值与最大值之间随内容自适应，不需要左右滑动 ----
from app.core.models import DeviceDetail, PropInfo

def open_with(detail):
    svc.device_detail = lambda did: detail
    w.overlay.hide()
    j = next(j for j, d in enumerate(w.dev_grid.items) if d.online)
    QTest.mouseClick(w.dev_grid, Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier,
                     w.dev_grid._card_rect(j).topLeft().toPoint() + QPointF(30, 120).toPoint())
    pump(lambda: False, 0.4)
    QApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
    pump(lambda: False, 0.1)

def wide(label, n_opts=6):
    enum = [{"value": k, "description": f"Option {k}", "desc_zh_cn": "名称比较长的选项" + str(k)} for k in range(n_opts)]
    props = [PropInfo(f"sw{k}", f"{label}{k}", "bool", True, True) for k in range(3)]
    props.append(PropInfo("m", "模式", "uint", True, True, value_list=enum))
    return DeviceDetail("1", "x", "m", props, [])

hbar = w.overlay.scroll.horizontalScrollBar
open_with(wide("开关", 2))
check(w.overlay.panel.width() == 520 and hbar().maximum() == 0, f"内容窄：用最小宽度 520（{w.overlay.panel.width()}）")
open_with(wide("这是一个名字比较长的指示灯开关设置项", 6))
pw = w.overlay.panel.width()
check(520 < pw <= w.overlay.max_width() and hbar().maximum() == 0, f"内容较宽：弹层自动变宽（{pw}），无需左右滑动")
open_with(wide("这是一个名字特别特别特别长的指示灯亮度渐变开关设置项目名称" * 3, 6))
check(w.overlay.panel.width() == w.overlay.max_width() and hbar().maximum() == 0,
      f"内容超宽：用满最大宽度并折行（{w.overlay.panel.width()}），无需左右滑动")
w.resize(700, 700)
pump(lambda: False, 0.2)
check(w.overlay.panel.width() <= 660 and hbar().maximum() == 0, "窗口变窄时弹层不超出窗口")
w.resize(1000, 700)
del svc.device_detail
w.overlay.hide()

# ---- 大卡片：更大的网格，卡片里直接显示控件 ----
from app.touch.cards import CARD_H, SIZES

w.overlay.hide()
g = w.dev_grid
g._set_offset(0)
dev = next(d for d in g.items if d.online)


def idx_of(did):
    return next(i for i, d in enumerate(g.items) if d.did == did)


def no_overlap():
    rects = [g._card_rect(i) for i in range(len(g.items))]
    inside = all(r.left() >= 0 and r.right() <= g.width() + 1 for r in rects)
    clash = any(a.intersects(b.adjusted(2, 2, -2, -2)) for i, a in enumerate(rects) for b in rects[i + 1:])
    return inside and not clash


check(g._card_rect(idx_of(dev.did)).width() == g.cell_w, "默认是标准卡片")
w._on_size(dev.did, "wide")
r = g._card_rect(idx_of(dev.did))
check(r.width() == 2 * g.cell_w and r.height() == CARD_H, "宽卡片占 2 列 1 行")
check(no_overlap(), "宽卡片与其它卡片不重叠，都在网格范围内")
w._on_size(dev.did, "large")
r = g._card_rect(idx_of(dev.did))
check(r.width() == 2 * g.cell_w and r.height() == 2 * CARD_H, "大卡片占 2 列 2 行")
check(no_overlap(), "大卡片与其它卡片不重叠")
check(store.load_settings()["sizes"].get(dev.did) == "large", "卡片大小已持久化")
check(pump(lambda: dev.did in w.cp.quick), "大卡片后台加载了快捷控件")
check([q.kind for q in w.cp.quick[dev.did]] == ["range", "enum"], "快捷控件：滑块 + 枚举（主电源开关不重复）")
check(len(w.cp.quick_rows(dev, r.width(), r.height())) == 2, "大卡片能放下 2 行控件")
w._on_size(dev.did, "wide")
r = g._card_rect(idx_of(dev.did))
check(len(w.cp.quick_rows(dev, r.width(), r.height())) == 1, "宽卡片只放 1 行控件")
w._on_size(dev.did, "large")
r = g._card_rect(idx_of(dev.did))
rows = w.cp.quick_rows(dev, r.width(), r.height())
top = g._card_rect(idx_of(dev.did)).topLeft().toPoint()

# 点卡片里的枚举胶囊：写入属性
q_enum, row = rows[1]
chip = next(c for c in w.cp.chips(q_enum, row) if not c[2])  # 未选中的那个
QTest.mouseClick(g, Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier,
                 top + chip[0].center().toPoint())
check((dev.did, q_enum.name) in w.cp.ctl_busy, "点胶囊后该控件进入等待（变淡）")
check(q_enum.value != chip[3], "云端返回前胶囊选中状态不变")
check(pump(lambda: ("mode", chip[3]) in svc.writes and not w.cp.ctl_busy), "胶囊写入完成")
check(q_enum.value == chip[3], "云端返回后选中状态更新")

# 在卡片里拖滑块：过程中不滚动，松手才写入
q_rng, row = rows[0]
track = w.cp._slider_geom(row)[1]
off0 = g._off
y = int(top.y() + track.center().y())
x1, x2 = int(top.x() + track.left() + track.width() * 0.25), int(top.x() + track.left() + track.width() * 0.75)
n_writes = len(svc.writes)
QTest.mousePress(g, Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier, QPointF(x1, y).toPoint())
QTest.mouseMove(g, QPointF(x2, y - 30).toPoint())
check(g._state == "slider" and w._sliding == dev.did, "按在滑块上进入拖滑块状态")
check(len(svc.writes) == n_writes, "拖动过程中不写云端")
QTest.mouseRelease(g, Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier, QPointF(x2, y - 30).toPoint())
check(pump(lambda: len(svc.writes) > n_writes and not w.cp.ctl_busy), "松手后写入一次")
name, val = svc.writes[-1]
check(name == "brightness" and 74 <= val <= 76, f"滑块值约 75（{val}）")
check(g._off == off0 and q_rng.value == val, "拖滑块没有滚动卡片，数值已更新")

# 恢复标准大小
w._on_size(dev.did, "small")
check(g._card_rect(idx_of(dev.did)).width() == g.cell_w and no_overlap(), "改回标准后恢复布局")
check(dev.did not in store.load_settings()["sizes"], "标准大小不占设置")

# ---- 自动化页 ----
w.tab_scn.click()
check(w.stack.currentIndex() == PAGE_SCENES and len(w.scn_grid.items) == 4, "自动化页显示 4 个场景")
check(w.room_scroll.isHidden() and w.btn_sort.isHidden(), "自动化页隐藏房间标签与排序")
c = power_center(w.scn_grid.cell_w) + w.scn_grid._card_rect(1).topLeft()
QTest.mouseClick(w.scn_grid, Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier, c.toPoint())
check("s1" in w.cp.busy, "场景执行中")
check(pump(lambda: svc.scene_runs == ["s1"] and not w.cp.busy), "场景已执行")
w.tab_dev.click()

# ---- 排序设置 ----
w.settings["sort"], w.settings["desc"] = "type", False
w._sort_changed()
check(len(w.dev_grid.items) == 40, "切换排序后设备数不变")
w.settings["sort"], w.settings["desc"] = "online", False
w._sort_changed()

# ---- 滚动：拖动 + 惯性 ----
g = w.dev_grid
check(g._max_off() > 0, "内容高于视口，可滚动")
QTest.mousePress(g, Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier, QPointF(300, 500).toPoint())
for y in (460, 420, 380, 340):
    QTest.mouseMove(g, QPointF(300, y).toPoint())
    wait(0.01)
QTest.mouseRelease(g, Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier, QPointF(300, 340).toPoint())
check(g._off > 100, f"拖动后内容上移（offset={g._off:.0f}）")
off1 = g._off
wait(0.3)
check(g._off >= off1, "松手后继续惯性滚动")
g._set_offset(0)

# ---- 长按拖动排序 ----
keys0 = [d.did for d in g.items]
a = card_center(g, 0)
b = card_center(g, 2)
QTest.mousePress(g, Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier, a)
wait(0.6)
check(g._state == "drag", "长按进入拖动")
QTest.mouseMove(g, b)
wait(0.05)
QTest.mouseRelease(g, Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier, b)
keys1 = [d.did for d in g.items]
check(keys1[2] == keys0[0] and keys1 != keys0, "拖到第 3 张的位置后换位")
check(w.settings["sort"] == "custom" and w.settings["order"][:3] == keys1[:3], "自动切到自定义排序并记录顺序")
check(store.load_settings()["sort"] == "custom", "排序设置已持久化")

# ---- 夜间模式 ----
bg_before = w.dev_grid.bg.name()
w.btn_theme.click()
check(w.settings["dark"] and w.dev_grid.bg.name() != bg_before and w.btn_theme.text() == "日间", "切换到夜间模式")
check(store.load_settings()["dark"] is True, "夜间模式已持久化")
w.btn_theme.click()

# ---- 语言：英文 / 中文 ----
from app.touch import i18n
check(i18n.pick("Switch Status / 开关状态") == "开关状态", "中文模式只取中文")
w.btn_lang.click()
check(i18n.lang == "en" and w.btn_lang.text() == "中", "切到英文，按钮变为「中」")
check(i18n.pick("Switch Status / 开关状态") == "Switch Status", "英文模式只取英文")
check(w.tab_dev.text() == "Devices" and w.btn_refresh.text() == "Refresh", "界面文字已翻译")
check(w._room_group.buttons()[0].text() == "All", "房间标签已翻译")
i = next(i for i, d in enumerate(w.dev_grid.items) if d.online)
QTest.mouseClick(w.dev_grid, Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier,
                 w.dev_grid._card_rect(i).topLeft().toPoint() + QPointF(30, 120).toPoint())
check(pump(lambda: any("Brightness" in x.text() for x in w.overlay.findChildren(QLabel))), "英文模式下打开详情")
QApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
texts = " ".join(x.text() for x in w.overlay.findChildren(QLabel)) + " ".join(
    x.text() for x in w.overlay.findChildren(QPushButton))
check("Brightness" in texts and "亮度" not in texts and "Toggle" in texts and "Auto" in texts and "自动" not in texts,
      "详情只显示英文（无中文标注）")
w.overlay.hide()
check(store.load_settings()["lang"] == "en", "语言已持久化")
w.btn_lang.click()
check(i18n.lang == "zh" and w.tab_dev.text() == "设备", "切回中文")

# ---- 全屏中控 ----
w.set_fullscreen(True)
app.processEvents()
check(w.isFullScreen() and w.btn_full.text() == "退出全屏", "进入全屏")
check(not w.btn_quit.isHidden(), "全屏下显示退出按钮")
w.set_fullscreen(False)
app.processEvents()
check(not w.isFullScreen() and w.btn_quit.isHidden(), "退出全屏后隐藏退出按钮")

# ======================= 待机屏 =======================
import datetime as _dt
from types import SimpleNamespace

from app.core.models import DeviceInfo as _DeviceInfo
from app.touch import lunar, weather as wx
from app.touch.brightness import Brightness
from app.touch.idle import LEFT_PAGES, RIGHT_PAGES, IdleCover
from app.touch.indoor import Indoor, IndoorReader


class FakeBackend:
    """假亮度后端：绝不触碰真实屏幕。level 是「设置值」（真实亮度百分比），
    get() 返回的读数 = level × scale（scale≠1 模拟小米平板 2：读数 ≈ 0.32 × 设置值）。"""

    def __init__(self, level, scale=1.0):
        self.level, self.log, self.closed, self.scale = level, [], False, scale

    def get(self):
        return None if self.level is None else round(self.level * self.scale)

    def set(self, n):
        self.level = n
        self.log.append(n)

    def close(self):
        self.closed = True


# ---- 农历（开发时已用 zhdate / lunardate 对 1900-2100 每一天逐日比对，0 处不一致）----
check(lunar.lunar_text(_dt.date(2026, 12, 1)) == "十月廿三", "农历：2026-12-01 = 十月廿三")
check(lunar.lunar_text(_dt.date(2025, 1, 29)) == "正月初一", "农历：2025 春节 = 正月初一")
check(lunar.lunar_text(_dt.date(2023, 3, 22)) == "闰二月初一", "农历：2023 闰二月")
check([lunar.day_name(d) for d in (1, 10, 11, 20, 21, 30)] == ["初一", "初十", "十一", "二十", "廿一", "三十"], "农历：日名")
try:
    lunar.solar_to_lunar(_dt.date(2101, 1, 1))
    check(False, "农历：超出范围应抛异常")
except ValueError:
    check(True, "农历：超出范围抛 ValueError")

# ---- 空气质量与天气 ----
check([wx.cn_aqi(x) for x in (0, 35, 75, 115, 150, 250, 350, 500, 900)] == [0, 50, 100, 150, 200, 300, 400, 500, 500],
      "AQI：中国标准分段端点")
check(wx.cn_aqi(42) == 59, "AQI：PM2.5=42 → 59")
check(wx.aqi_level(50) == "优" and wx.aqi_level(59) == "良" and wx.aqi_level(320) == "严重污染" and wx.aqi_level(59, "en") == "Good",
      "AQI：等级文字（中/英）")
check(wx.wmo(2)[0] == "partly" and wx.wmo(2)[1] == "局部多云" and wx.wmo(2, "en")[1] == "Partly cloudy", "天气代码：中/英文")
check(wx.wmo(12345)[0] == "cloud", "天气代码：未知代码不抛错")
check(wx.round_coord(34.267891) == 34.27 and wx.round_coord(108.9444) == 108.94, "坐标取整到 2 位小数")

calls = []


def fake_get(url, params):
    calls.append((url, dict(params)))
    if "air-quality" in url:
        if fake_get.air_fails:
            raise OSError("boom")
        return {"current": {"pm2_5": 42.0}}
    return {"current": {"temperature_2m": 14.2, "weather_code": 2, "is_day": 1},
            "daily": {"temperature_2m_max": [14.0], "temperature_2m_min": [5.0]}}


fake_get.air_fails = False
wth = wx.fetch_weather(34.267891, 108.944412, get_json=fake_get)
check(wth.temp == 14.2 and wth.high == 14.0 and wth.low == 5.0 and wth.pm25 == 42.0, "天气解析：温度、高低、PM2.5")
check(all(c[1]["latitude"] == 34.27 and c[1]["longitude"] == 108.94 for c in calls) and len(calls) == 2,
      "隐私：发给外部服务的坐标已取整到约 1 公里")
check(all(set(c[1]) <= {"latitude", "longitude", "timezone", "forecast_days", "current", "daily"} for c in calls),
      "隐私：请求参数里只有位置与天气字段")
fake_get.air_fails = True
check(wx.fetch_weather(1, 2, get_json=fake_get).pm25 is None, "空气质量请求失败不影响天气")
check(wx.parse_place({"address": {"state": "陕西省", "city_district": "雁塔区", "city": "西安市"}}) == "雁塔区"
      and wx.parse_place({"address": {"state": "X省"}}) == "X省" and wx.parse_place({}) == "", "地名：优先区县级，缺失时退到更大行政区")
# 以下是 Nominatim 对中国地址的真实返回形态：区在 city、街道在 suburb
check(wx.parse_place({"address": {"suburb": "小寨路街道", "city": "雁塔区", "state": "陕西省"}}) == "雁塔区", "地名：中国地址取「区」而不是「街道」")
check(wx.parse_place({"address": {"suburb": "南京东路街道", "city": "上海市", "state": "上海市"}}) == "上海市", "地名：直辖市没有区时取市")


# ---- 地名：BigDataCloud 优先（国内可达），Nominatim 兜底 ----
check(wx.parse_place_bdc({"locality": "東城區", "city": "北京市"}) == "东城区", "地名：繁体转简体（東城區 → 东城区）")
check(wx.parse_place_bdc({"locality": "雁塔區", "city": "西安市"}) == "雁塔区" and wx.parse_place_bdc({"locality": "福田区"}) == "福田区",
      "地名：繁体与简体都能得到简体")
check(wx.parse_place_bdc({"city": "西安市", "principalSubdivision": "陕西省"}) == "西安市" and wx.parse_place_bdc({}) == "", "地名：没有区县时退到市")
check(wx.parse_place_bdc({"locality": "Yanta", "city": "Xian"}, "en") == "Yanta", "地名：英文原样")
seen = []


def place_get(url, params):
    seen.append(url)
    if "bigdatacloud" in url:
        if place_get.bdc_fails:
            raise OSError("blocked")
        return {"locality": "雁塔區", "city": "西安市"}
    return {"address": {"suburb": "小寨路街道", "city": "雁塔区"}}


place_get.bdc_fails = False
check(wx.fetch_place(34.2, 108.9, "zh", get_json=place_get) == "雁塔区" and len(seen) == 1, "地名：BigDataCloud 成功就不再请求 Nominatim")
place_get.bdc_fails = True
seen.clear()
check(wx.fetch_place(34.2, 108.9, "zh", get_json=place_get) == "雁塔区" and len(seen) == 2 and "nominatim" in seen[1],
      "地名：BigDataCloud 失败时退到 Nominatim")
check(wx.fetch_ip_location(get_json=lambda u, p: {"loc": "30.5,120.25", "city": "x"}) == (30.5, 120.25), "网络定位：解析 ipinfo 的 loc")

# ---- 设备显示名：自定义名优先，其次未改名英文设备的中文产品名 ----
from app.touch import names as tn


def _nd(did, name, model="m", cloud=""):
    return _DeviceInfo(did=did, name=name, model=model, home_name="h", room_name="r", online=True, cloud_name=cloud)


nd = [_nd("111", "Mi AI Speaker Play Plus", "xiaomi.wifispeaker.l05c"), _nd("222", "客厅灯", "yeelink.light"),
      _nd("333", "F_Office", "router"), _nd("444", "Mi AI Speaker", "xiaomi.wifispeaker.lx06"),
      _nd("555", "Mi AI Speaker", "xiaomi.wifispeaker.lx06"), _nd("666", "NoModel", "")]
tn.apply_custom(nd, {"333": "办公室路由"})
check(nd[2].name == "办公室路由" and nd[2].cloud_name == "F_Office" and nd[0].name == nd[0].cloud_name == "Mi AI Speaker Play Plus",
      "显示名：本地自定义名覆盖显示名，云端名另存")
tn.apply_custom(nd, {})
check(nd[2].name == "F_Office", "显示名：自定义名清除后恢复云端名")
tn.apply_custom(nd, {"333": "办公室路由"})
check([d.did for d in tn.candidates(nd, {"333": "办公室路由"})] == ["111", "444", "555"],
      "显示名：只有纯英文、有型号、没有自定义名的设备才尝试中文化")
check([d.did for d in tn.candidates(nd, {})] == ["111", "444", "555"], "显示名：「F_Office」这类用户自己起的名字不参与中文化（即使没有自定义名）")
check(all(not tn.looks_default(x) for x in ("FLAB", "F_Office", "Nathan", "Nathan@Mi", "Nathan@MiBox3s", "")) and
      all(tn.looks_default(x) for x in ("Mi AI Speaker Play Plus", "Xiaomi Smart Door Lock 2", "TV Remote Control 2")),
      "显示名：单词名、带 @ _ 的视为用户自定名；多词产品名视为默认名")
repl = {"111": "小米小爱音箱 Play 增强版", "444": "小米小爱音箱", "555": "小米小爱音箱", "333": "路由器"}
check(tn.apply_localized(nd, repl, {"333": "办公室路由"}) is True, "显示名：中文化有变化时返回 True")
check(nd[0].name == "小米小爱音箱 Play 增强版" and nd[0].cloud_name == nd[0].name, "显示名：英文默认名换成中文产品名，cloud_name 同步")
check(nd[2].name == "办公室路由", "显示名：有自定义名的设备不会被中文产品名覆盖")
raw = _nd("888", "Nathan@Mi", "xiaomi.router.ra72")
tn.apply_localized([raw], {"888": "小米路由器AX6000"}, {})
check(raw.name == "Nathan@Mi", "显示名：即使替换表里有，用户自己起的英文名也不会被产品名替换")
check(nd[1].name == "客厅灯", "显示名：已是中文的名字不受影响")
check(nd[3].name == "小米小爱音箱·444" and nd[4].name == "小米小爱音箱·555", "显示名：同型号多台同名时追加 did 尾号区分")
check(tn.apply_localized(nd, repl, {"333": "办公室路由"}) is False, "显示名：再次应用没有变化时返回 False")

# 窗口：列表刷新后套用中文名；本地自定义名优先；状态刷新后（规格缓存加载完）再中文化一次
from app.core import name_override_store as _nos

svc_n = FakeService(delay=0.0, count=12)
svc_n.devices[3].name = "Mi AI Speaker Play Plus"
svc_n.devices[5].name = "F_Office"
svc_n.name_map = {svc_n.devices[3].did: "小米小爱音箱 Play 增强版", svc_n.devices[5].did: "小米路由器"}
_nos.set_name(svc_n.devices[5].did, "办公室路由")
wn = LiteWindow if False else TouchWindow
wn = wn(svc_n, state_refresh_ms=0, list_refresh_ms=0, use_cache=False)
wn.resize(1000, 700)
wn.show()
wn.start()
check(pump(lambda: any(d.did == svc_n.devices[3].did and d.name == "小米小爱音箱 Play 增强版" for d in wn.all_devices)),
      "窗口：未改名的英文设备显示中文产品名")
byname = {d.did: d.name for d in wn.all_devices}
check(byname[svc_n.devices[5].did] == "办公室路由", "窗口：本地自定义名优先于中文产品名")
check(byname[svc_n.devices[0].did] == svc_n.devices[0].name, "窗口：其它设备名不变")
check(any(it.name == "小米小爱音箱 Play 增强版" for it in wn.dev_grid.items), "窗口：卡片上显示的是中文名")
# 规格晚到：先是英文，等规格缓存可用后（状态刷新完成）才替换
svc_n.devices[7].name = "Yeelight Strip"
late = svc_n.devices[7].did
wn.refresh()
# refresh 是异步的：要等到新名字真的出现（而不是列表里还是旧名字时就通过），再等状态刷新结束
check(pump(lambda: next(d.name for d in wn.all_devices if d.did == late) == "Yeelight Strip"), "窗口：规格缓存里还没有它时保持云端英文名")
pump(lambda: not wn._state_loading)
svc_n.name_map[late] = "易来灯带"
wn._state_loading = False
wn._refresh_states()
check(pump(lambda: next(d.name for d in wn.all_devices if d.did == late) == "易来灯带"), "窗口：状态刷新后规格可用，英文名换成中文")

# ---- 二级卡片：英文设备名后面的「?」提示 ----
eng = svc_n.devices[9]
eng.name = "Mi Smart Plug"                      # 没有中文名来源，保持英文
wn.refresh()
check(pump(lambda: any(d.did == eng.did and d.name == "Mi Smart Plug" for d in wn.all_devices)), "提示：英文名设备已加载")
pump(lambda: not wn._state_loading)


def open_card(did):
    wn.overlay.hide()
    i = next(k for k, d in enumerate(wn.dev_grid.items) if d.did == did)
    QTest.mouseClick(wn.dev_grid, Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier,
                     wn.dev_grid._card_rect(i).topLeft().toPoint() + QPointF(30, 120).toPoint())
    pump(lambda: False, 0.3)


open_card(eng.did)
ov = wn.overlay
check(ov.isVisible() and ov.title.text() == "Mi Smart Plug", "提示：打开了英文名设备的二级卡片")
check(ov.qmark.isVisible() and ov.help_box.isHidden(), "提示：英文名后显示「?」按钮，说明默认收起")
ov.qmark.click()
check(not ov.help_box.isHidden() and "米家 App" in ov.help_label.text() and "原版" in ov.help_label.text(), "提示：点「?」展开说明（改名的办法）")
check(ov.help_box.isVisible(), "提示：说明框真的可见（没有被布局藏起来）")
ov.qmark.click()
check(ov.help_box.isHidden(), "提示：再点一下收起")
ov.qmark.click()
open_card(next(d.did for d in svc_n.devices if d.online and d.did != eng.did and wn.dev_grid.items and
               next(x for x in wn.all_devices if x.did == d.did).name.startswith("设备")))
check(ov.title.text().startswith("设备") and ov.qmark.isHidden() and ov.help_box.isHidden(), "提示：中文名设备没有「?」按钮，换设备后说明也收起")
from app.touch import i18n as _il

_il.lang = "en"
open_card(eng.did)
ov.qmark.click()
check("Mi Home app" in ov.help_label.text(), "提示：英文界面下说明是英文")
_il.lang = "zh"
ov.hide()
wn.close()
app.processEvents()

# ---- 室内读数 ----
class SensorSvc:
    def __init__(self):
        self.detail_calls = []
        self.fail = set()

    def device_detail(self, did):
        self.detail_calls.append(did)
        props = {"p1": ["temperature", "relative-humidity", "pm2.5-density"], "s1": ["temperature", "humidity"],
                 "s2": ["temperature", "humidity"], "x1": ["on"]}[did]
        return SimpleNamespace(props=[SimpleNamespace(name=n, readable=True) for n in props])

    def read_props(self, did, names):
        if did in self.fail:
            raise RuntimeError("offline")
        data = {"p1": {"temperature": 24.0, "relative-humidity": 50, "pm2.5-density": 30},
                "s1": {"temperature": 22.0, "humidity": 44}, "s2": {"temperature": 26.0, "humidity": 46}}
        return {n: data[did].get(n) for n in names}


def _dev(did, spec, online=True):
    return _DeviceInfo(did=did, name=did, model="m", home_name="h", room_name="r", online=online,
                       spec_type=f"urn:miot-spec-v2:device:{spec}:0000A:x:1")


ssvc = SensorSvc()
reader = IndoorReader(ssvc)
devs = [_dev("p1", "air-purifier"), _dev("s1", "temperature-humidity-sensor"), _dev("s2", "temperature-humidity-sensor"),
        _dev("x1", "light"), _dev("off", "air-purifier", online=False)]
ind = reader.read(devs)
check(ind.temp == 24.0 and ind.humidity == 46.0 and ind.pm25 == 30.0, f"室内：多台设备取中位数（{ind}）")
check(sorted(ssvc.detail_calls) == ["p1", "s1", "s2"], "室内：只查候选类型的在线设备，灯和离线设备不查")
reader.read(devs)
check(sorted(ssvc.detail_calls) == ["p1", "s1", "s2"], "室内：设备规格只查一次（之后复用）")
ssvc.fail = {"s1"}
check(reader.read(devs).temp == 25.0, "室内：单台设备读取失败只跳过它")
check(IndoorReader(SensorSvc()).read([_dev("x1", "light")]).empty, "室内：没有传感器时返回空")

# ---- 亮度控制（假后端）----
saved = []
bk = FakeBackend(40)
br = Brightness(bk, on_saved=saved.append)
br.probe()
br.dim(10)
check(br.wait_idle() and br.available is True and bk.level == 10 and saved == [40], "亮度：调暗到 10%，记下原亮度 40")
br.dim(10)
br.wait_idle()
check(bk.log == [10], "亮度：已在调暗状态时不重复调")
br.restore()
check(br.wait_idle() and bk.level == 40 and saved == [40, None], "亮度：恢复到调暗前的 40，并清除记录")
bk2 = FakeBackend(5)
br2 = Brightness(bk2)
br2.dim(10)
br2.wait_idle()
check(bk2.log == [] , "亮度：当前已经比目标更暗时不动（不会反而调亮）")
br3 = Brightness(FakeBackend(None))
br3.probe()
br3.wait_idle()
check(br3.available is False, "亮度：设备不支持时 available=False")
bk4 = FakeBackend(70)
br4 = Brightness(bk4)
br4.restore(55)
br4.wait_idle()
check(bk4.level == 55, "亮度：可按给定值恢复（崩溃后启动时还原）")
bk5 = FakeBackend(60)
br5 = Brightness(bk5)
br5.dim(10)
br5.wait_idle()
br5.shutdown()
check(bk5.level == 60 and bk5.closed, "亮度：退出时若仍在调暗，先恢复再关闭后端")

# 读数与设置值刻度不一致的设备（小米平板 2 实测：读数 ≈ 0.32 × 设置值）
bk6 = FakeBackend(100, scale=0.32)
br6 = Brightness(bk6)
br6.dim(10)
br6.wait_idle()
check(bk6.level == 10, "亮度（刻度不一致的设备）：调暗到 10")
br6.restore()
br6.wait_idle()
check(bk6.level == 100, f"亮度（刻度不一致的设备）：恢复到 100，而不是把读数 32 当设置值设回去（level={bk6.level}）")
bk7 = FakeBackend(50, scale=0.32)
br7 = Brightness(bk7)
br7.dim(10)
br7.wait_idle()
br7.restore()
br7.wait_idle()
check(abs(bk7.level - 50) <= 3, f"亮度（刻度不一致的设备）：原来在 50% 也能换算回 50（level={bk7.level}）")
bk8 = FakeBackend(60, scale=1.0)
br8 = Brightness(bk8)
br8.dim(10)
br8.wait_idle()
br8.restore()
br8.wait_idle()
check(bk8.level == 60 and bk8.log == [10, 60], f"亮度（刻度一致的设备）：直接设回 60，不做多余的 100 校准（{bk8.log}）")

# ---- 待机屏控件：手势 ----
host = QApplication.activeWindow() or w
cv = IdleCover(w)
cv.setGeometry(0, 0, 1000, 500)
pages_log, dismissed = [], []
cv.pages_changed.connect(lambda a, b: pages_log.append((a, b)))
cv.dismissed.connect(lambda: dismissed.append(1))
cv.start()
cv._timer.stop()


def drag(a, b):
    QTest.mousePress(cv, Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier, QPointF(*a).toPoint())
    QTest.mouseRelease(cv, Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier, QPointF(*b).toPoint())


drag((250, 400), (250, 200))
check(cv.left == 1 and cv.right == 0, "待机屏：在左半屏上滑 → 左页+1，右页不变")
drag((750, 400), (750, 200))
check(cv.left == 1 and cv.right == 1, "待机屏：在右半屏上滑 → 右页+1，左页不变")
drag((250, 200), (250, 400))
drag((250, 200), (250, 400))
check(cv.left == len(LEFT_PAGES) - 1, "待机屏：下滑 = 上一页，到头后循环")
drag((750, 300), (755, 296))
check(len(dismissed) == 1, "待机屏：轻点退出")
drag((250, 300), (320, 290))
check(len(dismissed) == 1 and cv.left == len(LEFT_PAGES) - 1, "待机屏：横向拖动既不翻页也不退出")
check(pages_log[-1] == (cv.left, cv.right), "待机屏：翻页时发出 pages_changed")
cv.set_data(weather=wx.Weather(temp=14.2, code=2, high=14, low=5, pm25=42.0), place="示例区",
            indoor=Indoor(temp=23.6, humidity=46, pm25=18.0))
cv.now = lambda: _dt.datetime(2026, 12, 1, 15, 8, 42)
from app.touch import i18n as _i18n
ok_paint = True
for lang in ("zh", "en"):
    _i18n.lang = lang
    for size in ((1000, 500), (500, 900)):
        cv.setGeometry(0, 0, *size)
        for li in range(len(LEFT_PAGES)):
            for ri in range(len(RIGHT_PAGES)):
                cv.left, cv.right = li, ri
                try:
                    cv.grab()
                except Exception as exc:  # noqa: BLE001
                    ok_paint = False
                    print("paint error", lang, size, li, ri, exc)
_i18n.lang = "zh"
check(ok_paint, "待机屏：4×3 种页面组合、中/英文、横/竖屏全部能绘制")


def content_span(img, rect, k=1.0):
    """半屏矩形里非黑色像素的 (最上行, 最下行)，返回逻辑坐标；没有内容返回 None。
    img 须是 8 位灰度图（逐像素、不漏细线）；k 是设备像素比（grab() 得到物理像素，矩形是逻辑像素）。"""
    w, h, bpl = img.width(), img.height(), img.bytesPerLine()
    buf = img.constBits()
    x0, x1 = max(0, int(rect.left() * k)), min(w, int(rect.right() * k))
    top = bottom = None
    for y in range(max(0, int(rect.top() * k)), min(h, int(rect.bottom() * k))):
        if max(bytes(buf[y * bpl + x0: y * bpl + x1])) > 40:
            top = y if top is None else top
            bottom = y
    return None if top is None else (top / k, bottom / k)


worst = (0.0, "")
for lang in ("zh", "en"):
    _i18n.lang = lang
    for size in ((1000, 500), (500, 900)):
        cv.setGeometry(0, 0, *size)
        for day in (_dt.datetime(2026, 12, 1, 15, 8, 42), _dt.datetime(2026, 8, 1, 9, 5, 7)):   # 12 月 5 周，8 月 6 周
            cv.now = lambda d=day: d
            cv.set_data(weather=wx.Weather(temp=14.2, code=2, high=14, low=5, pm25=42.0), place="示例区",
                        indoor=Indoor(temp=23.6, humidity=46, pm25=18.0))
            for li in range(len(LEFT_PAGES)):
                for ri in range(len(RIGHT_PAGES)):
                    cv.left, cv.right = li, ri
                    pm = cv.grab()
                    img = pm.toImage().convertToFormat(QImage.Format.Format_Grayscale8)
                    for name, rect in zip(("左", "右"), cv._panes()):
                        span = content_span(img, rect.adjusted(0, 0, -14, -10), pm.devicePixelRatio())   # 排除页码小圆点那一条边
                        if span is None:
                            continue
                        off = abs((span[0] + span[1]) / 2 - rect.center().y()) / rect.height()
                        if off > worst[0]:
                            worst = (off, f"{lang} {size} {day:%m-%d} 左页={LEFT_PAGES[li]} 右页={RIGHT_PAGES[ri]} {name}半屏")
check(worst[0] <= 0.03, f"待机屏：所有页面的内容（字形墨迹）都垂直居中（最大偏离半屏高度的 {worst[0] * 100:.1f}%：{worst[1]}）")


def content_hspan(img, rect, k=1.0):
    """半屏矩形里有内容的 (最左列, 最右列)，返回逻辑坐标；没有内容返回 None。img 须是 8 位灰度图。"""
    w, h, bpl = img.width(), img.height(), img.bytesPerLine()
    buf = img.constBits()
    x0, x1 = max(0, int(rect.left() * k)), min(w, int(rect.right() * k))
    left = right = None
    for y in range(max(0, int(rect.top() * k)), min(h, int(rect.bottom() * k))):
        row = bytes(buf[y * bpl + x0: y * bpl + x1])
        stripped = row.lstrip(b"\x00")
        if not stripped:
            continue
        lo = len(row) - len(stripped)
        hi = len(row.rstrip(b"\x00")) - 1
        left = lo if left is None else min(left, lo)
        right = hi if right is None else max(right, hi)
    return None if left is None else ((x0 + left) / k, (x0 + right) / k)


# 竖屏：上下两半屏的内容都应水平居中（以前下半屏的天气 / 室内是靠左的，和上半屏对不齐）
worst_h = (0.0, "")
cv.setGeometry(0, 0, 500, 900)
for lang in ("zh", "en"):
    _i18n.lang = lang
    for day in (_dt.datetime(2026, 12, 1, 15, 8, 42), _dt.datetime(2026, 8, 1, 9, 5, 7)):
        cv.now = lambda d=day: d
        cv.set_data(weather=wx.Weather(temp=14.2, code=2, high=14, low=5, pm25=42.0), place="示例区",
                    indoor=Indoor(temp=23.6, humidity=46, pm25=18.0))
        for li in range(len(LEFT_PAGES)):
            for ri in range(len(RIGHT_PAGES)):
                cv.left, cv.right = li, ri
                pm = cv.grab()
                img = pm.toImage().convertToFormat(QImage.Format.Format_Grayscale8)
                for name, rect in zip(("上", "下"), cv._panes()):
                    span = content_hspan(img, rect.adjusted(0, 0, 0, -10), pm.devicePixelRatio())   # 排除页码小圆点那一条边
                    if span is None:
                        continue
                    off = abs((span[0] + span[1]) / 2 - rect.center().x()) / rect.width()
                    if off > worst_h[0]:
                        worst_h = (off, f"{lang} {day:%m-%d} 上页={LEFT_PAGES[li]} 下页={RIGHT_PAGES[ri]} {name}半屏")
check(worst_h[0] <= 0.04, f"待机屏（竖屏）：上下两半屏的内容都水平居中（最大偏离半屏宽度的 {worst_h[0] * 100:.1f}%：{worst_h[1]}）")

_i18n.lang = "zh"
cv.now = lambda: _dt.datetime(2026, 12, 1, 15, 8, 42)
cv.setGeometry(0, 0, 1000, 500)
cv.set_data(weather=None, indoor=Indoor())
cv.right = 1
check(cv.grab() is not None, "待机屏：无天气 / 无室内传感器时显示说明而不报错")


def corner_pixels():
    """右上角留白（半屏上方）里的像素颜色。"""
    pm = cv.grab()
    img, k = pm.toImage(), pm.devicePixelRatio()
    top = int(cv._panes()[1].top() * k)
    return [img.pixelColor(x, y) for x in range(img.width() * 3 // 4, img.width()) for y in range(top)]


def has_green(pixels):
    return any(c.green() > 150 and c.red() < 100 for c in pixels)


def left_of_sun_blank():
    pm = cv.grab()
    img, k = pm.toImage(), pm.devicePixelRatio()
    x1, top = int((cv.sun_center().x() - cv._pad()) * k), int(cv._panes()[1].top() * k)
    return all(img.pixelColor(x, y).value() == 0 for x in range(img.width() * 3 // 4, x1) for y in range(top))


cv.battery = lambda: None
check(left_of_sun_blank(), "待机屏电量：没有电池时只剩亮度图标")
cv.battery = lambda: (87, True)
px = corner_pixels()
check(any(c.value() > 200 for c in px) and has_green(px), "待机屏电量：右上角显示百分比，接电源时电池为绿色")
cv.battery = lambda: (15, False)
px = corner_pixels()
check(any(c.red() > 200 and c.green() < 100 for c in px) and not has_green(px), "待机屏电量：低电量且未接电源时为红色")

# 亮度滑块
events = []
cv.brightness_opened.connect(lambda: events.append("open"))
cv.brightness_changed.connect(lambda v: events.append(v))
cv.brightness_released.connect(lambda v: events.append(("released", v)))
cv.brightness_closed.connect(lambda: events.append("closed"))
n_dismissed = len(dismissed)
sun = (cv.sun_center().x(), cv.sun_center().y())
drag(sun, sun)
check(cv.slider_open and events == ["open"] and len(dismissed) == n_dismissed, "亮度滑块：点太阳打开，不退出待机")
cv.set_level(40)
check(cv.level == 40 and cv.grab() is not None, "亮度滑块：回填当前亮度")
t = cv._track()
mid = (t.left() + t.width() * 0.7, t.center().y())
drag(mid, mid)
check(cv.level in (69, 70, 71) and events[1:] == [cv.level, ("released", cv.level)], f"亮度滑块：点按轨道设置亮度（{events}）")
drag((t.left() - 5, mid[1]), (t.left() - 5, mid[1]))
check(cv.level == 5, "亮度滑块：最低 5%，不会调到看不见")
cv.set_level(90)
check(cv.level == 5, "亮度滑块：迟到的读数不覆盖用户刚设的值")
drag((100, 300), (100, 300))
check(not cv.slider_open and events[-1] == "closed" and len(dismissed) == n_dismissed, "亮度滑块：点别处只收起滑块")
drag((100, 300), (100, 300))
check(len(dismissed) == n_dismissed + 1, "亮度滑块：收起后轻点照常退出待机")
cv.open_slider()
cv.set_level(False)
drag(mid, mid)
check(cv.level is False and cv.grab() is not None, "亮度滑块：设备不支持时显示说明，拖动无效")
cv.close_slider()

# 页码圆点画在半屏之外，不压住月历和模拟钟
cv.setGeometry(0, 0, 1000, 500)
cv.left, cv.right = LEFT_PAGES.index("round"), RIGHT_PAGES.index("calendar")
pm = cv.grab()
img, k = pm.toImage(), pm.devicePixelRatio()
for pane, n, cur in zip(cv._panes(), (len(LEFT_PAGES), len(RIGHT_PAGES)), (cv.left, cv.right)):
    step = min(pane.width(), pane.height()) * 0.04
    dot = QPointF(pane.right() + cv._pad() * 0.5, pane.center().y() + (cur - (n - 1) / 2) * step)
    check(dot.x() - step * 0.28 > pane.right() and img.pixelColor(int(dot.x() * k), int(dot.y() * k)).value() > 200,
          "待机屏：页码圆点在半屏外侧")
cv.stop()
cv.deleteLater()

# ---- 窗口集成：空闲检测、数据、亮度 ----
import time as _time
import app.touch.window as _wm
from app.touch import store as _store

w.cover.stop()
w._brightness = None
check(w.settings["idle_timeout"] == 0 and not w.cover.isVisible(), "待机：默认关闭")
w._last_input -= 10_000
w._idle_check()
check(not w.cover.isVisible(), "待机：超时设为「从不」时永远不会显示")

fetched, placed = [], []
w._fetch_weather = lambda lat, lon: (fetched.append((lat, lon)), wx.Weather(temp=9.0, code=0, high=11, low=2, pm25=80.0))[1]
w._fetch_place = lambda lat, lon, lang: (placed.append((lat, lon, lang)), "示例区")[1]
w._indoor_reader = SimpleNamespace(read=lambda devices: Indoor(temp=23.5, humidity=40, pm25=20.0))
bk_w = FakeBackend(40)
w._brightness = Brightness(bk_w, on_saved=w._dim_saved)
w._setting_changed("idle_timeout", 60)
w._setting_changed("idle_dim", True)
check(_store.load_settings()["idle_timeout"] == 60 and _store.load_settings()["idle_dim"] is True, "设置：待机超时与变暗开关已保存")
w._last_input = _time.monotonic() - 30
w._idle_check()
check(not w.cover.isVisible(), "待机：未到超时时间不显示")
w._last_input = _time.monotonic() - 61
w._idle_check()
check(w.cover.isVisible() and w.cover.geometry() == w.rect(), "待机：超时后显示，盖住整个窗口")
check(pump(lambda: w.cover.weather is not None and w.cover.indoor is not None and w.cover.place == "示例区"), "待机：天气、地名、室内读数都取到了")
check(fetched == [(34.27, 108.95)], "待机：位置取自设备（小爱音箱优先），只请求一次")
check(w.settings["coord"] == [34.27, 108.95] and w.settings["place_names"].get("34.27,108.95", {}).get("zh") == "示例区",
      "待机：位置与地名缓存到设置（地名按坐标记）")
check(w._brightness.wait_idle() and bk_w.level == 10, "待机：显示时屏幕亮度降到 10%")
check(_store.load_settings()["dim_restore"] == 40, "待机：调暗期间原亮度持久化（崩溃后可还原）")
n_fetch = len(fetched)
w._cover_tick()
pump(lambda: False, 0.2)
check(len(fetched) == n_fetch, "待机：天气 30 分钟内不重复请求")
w._weather_at -= 2000
w._cover_tick()
check(pump(lambda: len(fetched) == n_fetch + 1), "待机：超过 30 分钟再刷新天气")

# 翻页持久化
cw = w.cover.width()
QTest.mousePress(w.cover, Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier, QPointF(cw * 0.75, 400).toPoint())
QTest.mouseRelease(w.cover, Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier, QPointF(cw * 0.75, 200).toPoint())
check(_store.load_settings()["idle_right"] == 1, "待机：停留的页面已保存")

# 轻点退出：恢复亮度、重新加载
QTest.mouseClick(w.cover, Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier, QPointF(100, 100).toPoint())
check(not w.cover.isVisible(), "待机：轻点退出")
check(w._brightness.wait_idle() and bk_w.level == 40, "待机：退出后亮度恢复到 40")
check(_store.load_settings()["dim_restore"] is None, "待机：恢复后清除崩溃保护记录")
check(pump(lambda: w.status.text() == ""), "待机：退出后重新加载设备（加载提示出现后又消失）")

# 用户输入会重置计时
w._last_input = 0.0
QTest.mouseClick(w.dev_grid, Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier, QPointF(5, 5).toPoint())
check(w._last_input > 0 and _time.monotonic() - w._last_input < 2, "待机：任何输入都会重置计时")

# Esc 退出待机
w._last_input = _time.monotonic() - 61
w._idle_check()
check(w.cover.isVisible(), "待机：再次显示")
QTest.keyClick(w, Qt.Key.Key_Escape)
check(not w.cover.isVisible(), "待机：Esc 退出")
w._brightness.wait_idle()

# 关闭室外天气：不联网
w._setting_changed("outdoor_weather", False)
n_fetch = len(fetched)
w._weather_busy = False
w._last_input = _time.monotonic() - 61
w._weather_at = 0
w._idle_check()
pump(lambda: False, 0.3)
check(len(fetched) == n_fetch and w.cover.show_outdoor is False, "待机：关闭室外天气后不联网")
w._cover_dismiss()
w._brightness.wait_idle()

# 待机屏亮度滑块 → 真实控制器（假后端，刻度同小米平板 2）
bk_s = FakeBackend(100, scale=0.32)
w._brightness = Brightness(bk_s, on_saved=w._dim_saved)
w.settings["idle_dim"] = False
w.settings["bright_scale"] = 0.32
w.show_cover()
w.cover.open_slider()
check(pump(lambda: w.cover.level == 100), f"亮度滑块：按校准比例换算当前亮度（{w.cover.level}）")
w.settings["bright_scale"] = 1.0
w.cover.brightness_changed.emit(60)
w.cover.brightness_released.emit(60)
check(pump(lambda: abs(w.settings["bright_scale"] - 0.32) < 0.01) and bk_s.level == 60, "亮度滑块：设置亮度，并从读数校准刻度")
w.cover.close_slider()
w._brightness.wait_idle()
check(bk_s.closed, "亮度滑块：没开待机调暗时，收起后关掉后端进程")
w._cover_dismiss()
w._brightness.wait_idle()
check(bk_s.level == 60, "亮度滑块：退出待机后保留用户设的亮度")

bk_s = FakeBackend(80)
w._brightness = Brightness(bk_s, on_saved=w._dim_saved)
w.settings["idle_dim"], w.settings["bright_scale"] = True, 1.0
w.show_cover()
w.cover.open_slider()
w.cover.brightness_changed.emit(50)
w.cover.close_slider()
w._cover_dismiss()
w._brightness.wait_idle()
check(bk_s.level == 50 and not bk_s.closed and w.settings["dim_restore"] is None,
      "亮度滑块：调暗期间手动设过，唤醒后以手动值为准；后端保持常驻")

# 关了室外天气：打开设置也不为候选位置查地名；重新打开开关后再查
w._setting_changed("outdoor_weather", False)
w._locations, w.settings["place_names"] = None, {}
placed.clear()
w.open_settings()
check(pump(lambda: bool(w._locations)), "设置：候选位置仍然列出")
pump(lambda: False, 0.3)
check(placed == [], f"隐私：室外天气关闭时打开设置不联网查地名（{placed}）")
w._setting_changed("outdoor_weather", True)
check(pump(lambda: all(w._place_name(c) for c in w._locations)) and len(placed) == len(w._locations),
      "设置：打开室外天气后补查候选位置的地名")
w.overlay.hide()
w._locations = None

# ---- 位置来源 ----
w._setting_changed("outdoor_weather", True)
ip_calls = []
w._fetch_ip = lambda: (ip_calls.append(1), (30.0, 120.0))[1]
w._setting_changed("weather_source", "ip")
check(w.settings["coord"] is None and w._weather is None and "34.27,108.95" in w.settings["place_names"],
      "位置来源：切换后清掉当前位置和天气，但地名缓存保留（按坐标记）")
fetched.clear()
w._weather_busy = False
w.show_cover()
check(pump(lambda: fetched == [(30.0, 120.0)]), "位置来源：选「网络定位」时用 IP 坐标取天气")
check(ip_calls == [1] and w.settings["coord"] == [30.0, 120.0], "位置来源：网络定位的坐标已缓存")
check(pump(lambda: w.settings["place_names"].get("30.0,120.0", {}).get("zh") == "示例区"), "位置来源：地名已缓存")
w._cover_dismiss()
w.open_settings()
QApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
from PySide6.QtWidgets import QLabel as _QLabel
check(any("当前位置：示例区" in x.text() for x in w.overlay.findChildren(_QLabel)), "设置：显示「当前位置」，方便用户核对位置对不对")
w.overlay.hide()
# 设备没有坐标 → 自动退到网络定位
w._setting_changed("weather_source", "auto")
svc.device_locations = lambda: []
fetched.clear()
ip_calls.clear()
w._weather_busy = False
w.show_cover()
check(pump(lambda: fetched == [(30.0, 120.0)]) and ip_calls == [1], "位置来源：设备没有坐标时自动退到网络定位")
w._cover_dismiss()
del svc.device_locations
w._setting_changed("weather_source", "auto")

# 兼容：旧版本存过 "device"，无法识别的来源一律按「自动」处理，不能崩溃
for legacy in ("device", "", "abc", "99,500"):
    w.settings["weather_source"] = legacy
    w.settings["coord"] = None
    w._weather_busy = False
    fetched.clear()
    w.show_cover()
    check(pump(lambda: len(fetched) == 1) and w.settings["coord"] == [34.27, 108.95], f"位置来源：无法识别的值 {legacy!r} 按「自动」处理")
    w._cover_dismiss()
w.settings["weather_source"] = "auto"
w.settings["coord"] = None

# ---- 位置候选：列出所有可选位置，选哪个固定用哪个 ----
w._setting_changed("weather_source", "auto")
w._locations = None
w.settings["place_names"].clear()   # 清掉之前步骤缓存的地名，验证候选位置会各自解析
w._fetch_place = lambda lat, lon, lang: {34.27: "雁塔区", 31.23: "黄浦区"}.get(round(lat, 2), "示例区")
svc.location_calls = 0
w.open_settings()
check(pump(lambda: w._locations is not None and len(w._locations) == 2) and svc.location_calls == 1, "位置候选：打开设置后台查出全部候选位置（只查一次云端）")


def location_pills():
    QApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
    texts = [x.text() for x in w.overlay.findChildren(QPushButton) if x.objectName() == "pill"]
    return texts[texts.index("自动"):] if "自动" in texts else []   # 超时、亮度档位胶囊在它前面


check(pump(lambda: location_pills() == ["自动", "客厅音箱 · 雁塔区", "上海的家 · 黄浦区", "网络定位"]),
      f"位置候选：列出 自动 + 每个候选（名称 · 地名）+ 网络定位 {location_pills()}")
check(any("当前位置：" in x.text() for x in w.overlay.findChildren(_QLabel)), "位置候选：显示当前位置")
pick_btn = next(x for x in w.overlay.findChildren(QPushButton) if x.text() == "上海的家 · 黄浦区")
pick_btn.click()
check(w.settings["weather_source"] == "31.23,121.47" and w.settings["coord"] is None, "位置候选：选中后记下该坐标")
w.overlay.hide()
fetched.clear()
w._weather_busy = False
calls_before = svc.location_calls
w.show_cover()
check(pump(lambda: fetched == [(31.23, 121.47)]), "位置候选：选定的位置用于取天气")
check(svc.location_calls == calls_before, "位置候选：选定后不再查云端设备位置")
check(pump(lambda: w.cover.place == "黄浦区"), "位置候选：待机屏显示所选位置的地名")
w._cover_dismiss()
w.open_settings()
QApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
checked = [x.text() for x in w.overlay.findChildren(QPushButton) if x.objectName() == "pill" and x.isChecked()]
check("上海的家 · 黄浦区" in checked, "位置候选：面板里选中项与设置一致")
w.overlay.hide()
w._setting_changed("weather_source", "auto")

# 设备不支持亮度调节：选项自动关闭
w._brightness = Brightness(FakeBackend(None), on_saved=w._dim_saved)
w._setting_changed("idle_dim", True)
w._brightness.wait_idle()
w._check_dim()
check(w.settings["idle_dim"] is False, "亮度：设备不支持时自动关闭该选项")

# 设置面板
w.btn_settings.click()
QApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)   # 先清掉上一个弹层里排队待删的旧控件
pills_s = [x for x in w.overlay.findChildren(QPushButton) if x.objectName() == "pill"]
check(len(pills_s) == 4, f"设置：4 个位置胶囊（自动、2 个候选、网络定位）；设备不支持亮度时不显示降低到的档位（共 {len(pills_s)} 个）")
sl = w.overlay.findChild(QSlider, "idletimeout")
check(sl.minimum() == 0 and sl.maximum() == 30, "设置：待机超时滑块 0–5 分钟，每格 10 秒")
sl.setValue(7)
check(w.settings["idle_timeout"] == 70 and _store.load_settings()["idle_timeout"] == 70, "设置：滑到第 7 格 = 70 秒并保存")
check(any(x.text() == "1 分钟 10 秒" for x in w.overlay.findChildren(QLabel)), "设置：滑块旁显示当前时长")
sl.setSliderDown(True)
sl.setValue(30)
check(w.settings["idle_timeout"] == 70, "设置：拖动过程中不保存")
sl.setSliderDown(False)
check(w.settings["idle_timeout"] == 300, "设置：松手后保存（最长 5 分钟）")
sl.setValue(0)
check(w.settings["idle_timeout"] == 0 and any(x.text() == "关闭" for x in w.overlay.findChildren(QLabel)), "设置：滑到 0 即关闭待机屏")
_store.save_settings({**w.settings, "idle_timeout": 1800})
check(_store.load_settings()["idle_timeout"] == 300, "设置：旧版本存的 30 分钟按上限 5 分钟处理")
_store.save_settings(w.settings)
sw_s = w.overlay.findChildren(Switch)
check(any(not s.isEnabled() for s in sw_s), "设置：设备不支持亮度时，变暗开关置灰")
w.overlay.hide()

# 崩溃恢复：上次在调暗期间退出，启动时把亮度还原
w._setting_changed("idle_timeout", 0)
_store.save_settings({**w.settings, "dim_restore": 33})
bk_c = FakeBackend(5)
_orig_brightness = _wm.Brightness
_wm.Brightness = lambda on_saved=None: _orig_brightness(bk_c, on_saved)
wc = TouchWindow(FakeService(), state_refresh_ms=0, list_refresh_ms=0, use_cache=False)
wc._brightness.wait_idle()
_wm.Brightness = _orig_brightness
check(bk_c.level == 33, "亮度：启动时发现上次调暗期间退出，已把亮度还原到 33")
check(_store.load_settings()["dim_restore"] is None, "亮度：还原后清除记录")
wc.close()
_store.save_settings({**_store.load_settings(), "idle_timeout": 0, "idle_dim": False})
w.settings.update(_store.load_settings())

# ---- 缓存：新窗口不等网络即可显示上次的设备列表 ----
w.close()
app.processEvents()
slow = FakeService(delay=0.5)
w2 = TouchWindow(slow, state_refresh_ms=0, list_refresh_ms=0, use_cache=True)
w2.resize(1000, 700)
w2.show()
w2.start()
check(len(w2.dev_grid.items) == 40 and w2.stack.currentIndex() == PAGE_DEVICES, "启动即显示缓存的设备")
w2.close()
app.processEvents()
print("ALL PASS")
