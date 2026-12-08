# SPDX-License-Identifier: GPL-3.0-or-later
# MiHome-Windows: 米家设备的 Windows 桌面控制端
# Copyright (C) 2026 MiHome-Windows contributors
"""Touch 主窗口：参照米家平板版——顶部家庭名与操作、页签（设备 / 自动化）、房间标签、卡片网格。

service 为鸭子类型（MijiaService 或 FakeService）。
开关不做乐观更新：点电源键后该卡片转圈，云端返回后才改状态；点卡片其余部分弹出详情。
"""

import time

from PySide6.QtCore import QEvent, QTimer, Qt, Signal
from PySide6.QtGui import QPixmap
from PySide6.QtWidgets import (
    QApplication, QButtonGroup, QHBoxLayout, QLabel, QMainWindow, QPushButton, QScrollArea,
    QStackedWidget, QVBoxLayout, QWidget,
)

from app.core import name_override_store
from app.core.jobs import PRIORITY_CONTROL, PRIORITY_IDLE, JobExecutor
from app.touch import i18n, names as tnames, sheet, store, weather
from app.touch.cards import PTZ_BUTTONS, SIZES, CardPainter, build_quick, is_camera, power_hit
from app.touch.i18n import tr
from app.touch.brightness import Brightness
from app.touch.grid import CardGrid, touch_scroll
from app.touch.idle import IdleCover
from app.touch.indoor import IndoorReader
from app.touch.qr import render_qr
from app.touch.sheet import Overlay, open_detail, open_sort
from app.touch.theme import DARK, LIGHT, stylesheet
from app.touch.winutil import keep_awake

STATE_REFRESH_MS = 15_000   # 开关状态
LIST_REFRESH_MS = 300_000   # 设备列表 + 场景
STATE_CHUNK = 8             # 小块提交，用户操作可在块间插队

PAGE_LOGIN, PAGE_DEVICES, PAGE_SCENES = 0, 1, 2

# 这些事件算「用户在操作」，会重置待机计时
_INPUT_EVENTS = {QEvent.Type.MouseButtonPress, QEvent.Type.MouseButtonRelease, QEvent.Type.MouseMove,
                 QEvent.Type.KeyPress, QEvent.Type.TouchBegin, QEvent.Type.TouchUpdate, QEvent.Type.Wheel}
WEATHER_REFRESH_S = 1800   # 待机屏显示期间，天气多久刷新一次


def _strip(height: int):
    """横向可触摸滚动的按钮条，返回 (滚动区, 布局)。"""
    sa = QScrollArea()
    sa.setFixedHeight(height)
    sa.setWidgetResizable(True)
    sa.setFrameShape(QScrollArea.Shape.NoFrame)
    sa.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
    sa.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
    touch_scroll(sa.viewport())
    host = QWidget()
    lay = QHBoxLayout(host)
    lay.setContentsMargins(12, 0, 12, 0)
    lay.setSpacing(4)
    sa.setWidget(host)
    return sa, lay


def _clear(lay) -> None:
    while lay.count():
        item = lay.takeAt(0)
        if item.widget():
            item.widget().deleteLater()


class TouchWindow(QMainWindow):

    bright_read = Signal(int, object)   # 亮度线程读到的值（刚设过的值或 0, 读数）

    def __init__(self, service, state_refresh_ms: int = STATE_REFRESH_MS,
                 list_refresh_ms: int = LIST_REFRESH_MS, use_cache: bool = True):
        super().__init__()
        self.setWindowTitle("米家 Touch")
        self._svc = service
        self._use_cache = use_cache
        self._jobs = JobExecutor(self)
        self._net = JobExecutor(self)   # 联网取天气走单独的队列，不挡住米家云端操作
        self._brightness = None         # 只在用户开启「待机变暗」时才创建（会启动一个常驻 PowerShell）
        self._last_input = time.monotonic()
        self._weather = self._indoor = None
        self._weather_at = 0.0
        self._weather_busy = self._indoor_busy = False
        self._indoor_reader = IndoorReader(service)
        self._fetch_weather = weather.fetch_weather   # 测试时可替换成不联网的版本
        self._fetch_place = weather.fetch_place
        self._fetch_ip = weather.fetch_ip_location
        self._locations = None        # 候选位置 [(纬度, 经度, 名称)]；None = 还没查过
        self._state_loading = False
        self._room_key = ""
        self._in_main = False
        self.settings = store.load_settings()
        self.all_devices: list = []
        self.scenes: list = []
        i18n.lang = self.settings["lang"]
        self.cp = CardPainter(DARK if self.settings["dark"] else LIGHT)
        self.cp.sizes = self.settings["sizes"]  # 与设置共用同一个 dict，改一处两边同步
        self._sliding = None       # 正在拖滑块的设备 did（该卡片要实时重绘）
        self._slide_old = None
        self._quick_req: set[str] = set()  # 已请求过快捷控件的设备

        root = QWidget()
        self.setCentralWidget(root)
        col = QVBoxLayout(root)
        col.setContentsMargins(0, 0, 0, 0)
        col.setSpacing(0)

        # 顶部：家庭名 + 操作
        bar = QHBoxLayout()
        bar.setContentsMargins(8, 10, 8, 0)
        self.home_label = QLabel()
        self.home_label.setObjectName("home")
        self.btn_sort = QPushButton()
        self.btn_sort.clicked.connect(lambda: open_sort(self.overlay, self.settings, self._sort_changed))
        self.btn_theme = QPushButton()
        self.btn_settings = QPushButton()
        self.btn_settings.clicked.connect(self.open_settings)
        self.btn_theme.clicked.connect(self.toggle_dark)
        self.btn_refresh = QPushButton()
        self.btn_refresh.clicked.connect(self.refresh)
        self.btn_full = QPushButton()
        self.btn_full.clicked.connect(self.toggle_fullscreen)
        self.btn_quit = QPushButton()
        self.btn_quit.clicked.connect(self.close)
        self.btn_lang = QPushButton()
        self.btn_lang.clicked.connect(self.toggle_lang)
        bar.addWidget(self.home_label)
        bar.addStretch(1)
        self._bar_buttons = (self.btn_sort, self.btn_theme, self.btn_refresh, self.btn_settings)
        for b in (*self._bar_buttons, self.btn_full, self.btn_quit, self.btn_lang):
            bar.addWidget(b)
        col.addLayout(bar)

        # 页签：设备 / 自动化
        tabs = QHBoxLayout()
        tabs.setContentsMargins(12, 0, 12, 0)
        self.tab_dev = QPushButton()
        self.tab_scn = QPushButton()
        grp = QButtonGroup(self)
        for b in (self.tab_dev, self.tab_scn):
            b.setObjectName("ptab")
            b.setCheckable(True)
            grp.addButton(b)
            tabs.addWidget(b)
        tabs.addStretch(1)
        self.tab_dev.setChecked(True)
        self.tab_dev.clicked.connect(lambda: self._show_page(PAGE_DEVICES))
        self.tab_scn.clicked.connect(lambda: self._show_page(PAGE_SCENES))
        self.tabs_host = QWidget()
        self.tabs_host.setLayout(tabs)
        col.addWidget(self.tabs_host)

        # 房间标签（仅设备页）
        self.room_scroll, self._room_lay = _strip(52)
        self._room_group = QButtonGroup(self)
        col.addWidget(self.room_scroll)

        # 页面：登录 / 设备网格 / 自动化网格
        self.stack = QStackedWidget()
        col.addWidget(self.stack, 1)

        self.login_info = QLabel(tr("正在检查登录状态…"))
        self.login_info.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.login_qr = QLabel()
        self.login_qr.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.login_retry = QPushButton()
        self.login_retry.clicked.connect(self._begin_login)
        self.login_retry.hide()
        login = QWidget()
        lv = QVBoxLayout(login)
        lv.addStretch(1)
        lv.addWidget(self.login_qr)
        lv.addWidget(self.login_info)
        lv.addWidget(self.login_retry, 0, Qt.AlignmentFlag.AlignHCenter)
        lv.addStretch(1)
        self.stack.addWidget(login)

        busy = self.cp.busy
        self.dev_grid = CardGrid(
            lambda d: d.did, self.cp.draw_device, lambda d: (d.did in busy or d.did == self._sliding
                                   or (self.cp.preview is not None and d.did == self.cp.preview.did)),
            span_of=lambda d: SIZES[self.cp.sizes.get(d.did, "small")], slider_at=self._slider_at,
            hold_at=self._ptz_at)
        self.dev_grid.tapped.connect(self._on_device_tap)
        self.dev_grid.slider_changed.connect(self._on_slider)
        self.dev_grid.reordered.connect(self._on_reordered)
        self.stack.addWidget(self.dev_grid)
        self.scn_grid = CardGrid(lambda s: s.scene_id, self.cp.draw_scene,
                                 lambda s: s.scene_id in busy, reorderable=False)
        self.scn_grid.tapped.connect(self._on_scene_tap)
        self.stack.addWidget(self.scn_grid)

        self.status = QLabel("")
        self.status.setObjectName("status")
        col.addWidget(self.status)

        self.overlay = Overlay(root)
        self.overlay.setGeometry(root.rect())
        self._root = root
        self.camera = None      # 摄像机画面页，第一次打开时才创建（连带加载视频解码库）
        self.preview = None     # 大卡片里的小画面播放器，同样第一次播放时才创建
        self.cover = IdleCover(self)
        self.cover.dismissed.connect(self._cover_dismiss)
        self.cover.pages_changed.connect(self._cover_pages)
        self.cover.brightness_opened.connect(self._level_read)
        self.cover.brightness_changed.connect(lambda v: self._bright().set(v))
        self.cover.brightness_released.connect(self._level_learn)
        self.cover.brightness_closed.connect(self._level_done)
        self.bright_read.connect(self._on_bright_read)
        self._apply_theme()
        self._retranslate()
        self._set_chrome(False)

        # 自动刷新
        if state_refresh_ms:
            self._state_timer = QTimer(self, interval=state_refresh_ms)
            self._state_timer.timeout.connect(self._refresh_states)
            self._state_timer.start()
        if list_refresh_ms:
            self._list_timer = QTimer(self, interval=list_refresh_ms)
            self._list_timer.timeout.connect(self.refresh)
            self._list_timer.start()

        # 转圈动画：只重绘忙碌的卡片，无忙碌项时停止
        self._anim = QTimer(self, interval=80)
        self._anim.timeout.connect(self._anim_tick)

        # 待机屏：全局输入事件重置计时，每秒检查一次是否该显示
        QApplication.instance().installEventFilter(self)
        self._idle_timer = QTimer(self, interval=1000)
        self._idle_timer.timeout.connect(self._idle_check)
        self._idle_timer.start()
        self._cover_timer = QTimer(self, interval=60_000)   # 待机屏显示期间刷新室内读数 / 天气
        self._cover_timer.timeout.connect(self._cover_tick)
        self._reopen_timer = QTimer(self, singleShot=True, interval=400)
        self._reopen_timer.timeout.connect(self._reopen_settings)
        if self.settings["dim_restore"] is not None:    # 上次在调暗期间退出（崩溃），先把亮度还原
            self._bright().restore(self.settings["dim_restore"])
        elif self.settings["idle_timeout"] and self.settings["idle_dim"]:
            self._bright().probe()                       # 预热后端，第一次变暗就不用等

    def resizeEvent(self, e) -> None:
        super().resizeEvent(e)
        if self.cover.isVisible():
            self.cover.setGeometry(self.rect())
        self.overlay.setGeometry(self._root.rect())
        if self.camera is not None:
            self.camera.setGeometry(self._root.rect())

    # ---------- 待机屏 ----------

    def eventFilter(self, obj, ev) -> bool:
        if ev.type() in _INPUT_EVENTS:
            self._last_input = time.monotonic()
        return False

    def _idle_check(self) -> None:
        t = self.settings["idle_timeout"]
        if t and self._in_main and not self.cover.isVisible() and time.monotonic() - self._last_input >= t:
            self.show_cover()

    def show_cover(self) -> None:
        self.overlay.hide()
        self._close_camera()
        self._stop_preview()
        c = self.cover
        c.left, c.right = self.settings["idle_left"], self.settings["idle_right"]
        c.set_data(show_outdoor=self.settings["outdoor_weather"], weather=self._weather,
                   weather_note="", indoor=self._indoor)
        c.start()
        self._cover_tick(first=True)
        self._cover_timer.start()
        if self.settings["idle_dim"]:
            self._bright().dim(self.settings["idle_dim_level"])

    def _cover_dismiss(self) -> None:
        self.cover.stop()
        self._cover_timer.stop()
        if self._brightness is not None:
            self._brightness.restore()
        self._last_input = time.monotonic()
        self.refresh()

    def _cover_pages(self, left: int, right: int) -> None:
        self.settings["idle_left"], self.settings["idle_right"] = left, right
        store.save_settings(self.settings)

    def _cover_tick(self, first: bool = False) -> None:
        self._indoor_refresh()
        if first or time.monotonic() - self._weather_at > WEATHER_REFRESH_S:
            self._weather_refresh()

    def _indoor_refresh(self) -> None:
        if self._indoor_busy:
            return
        self._indoor_busy = True

        def ok(v):
            self._indoor_busy = False
            self._indoor = v
            self.cover.set_data(indoor=v)

        self._jobs.submit(lambda: self._indoor_reader.read(self.all_devices), ok,
                          lambda _e: setattr(self, "_indoor_busy", False), priority=PRIORITY_IDLE)

    def _load_weather(self, coord) -> None:
        lat, lon = coord
        self._net.submit(lambda: self._fetch_weather(lat, lon), self._weather_ok, self._weather_failed)

    def _weather_ok(self, w) -> None:
        self._weather_busy = False
        self._weather, self._weather_at = w, time.monotonic()
        self.cover.set_data(weather=w, weather_note="")
        self._apply_place()

    def _weather_failed(self, _exc) -> None:
        self._weather_busy = False
        self.cover.set_data(weather_note=tr("天气不可用"))   # 之前已有天气数据时仍显示旧的

    # ---------- 亮度 ----------

    def _level_read(self, wanted: int = 0) -> None:
        """后台读当前亮度；wanted 非 0 表示刚设过这个值，读数用来校准刻度。"""
        self._bright().read(lambda r: self.bright_read.emit(wanted, r))

    def _level_learn(self, level: int) -> None:
        if level >= 20:                  # 值太小时读数取整误差大，不用来校准
            self._level_read(level)

    def _on_bright_read(self, wanted: int, reading) -> None:
        # 读数和设置值不一定同刻度（见 brightness.py），按这台设备量出的比例换算
        if not wanted:
            scale = self.settings["bright_scale"]
            self.cover.set_level(False if reading is None else max(1, min(100, round(reading / scale))))
        elif reading:
            same = abs(reading - wanted) <= max(2, wanted * 0.1)
            self.settings["bright_scale"] = 1.0 if same else reading / wanted
            store.save_settings(self.settings)

    def _level_done(self) -> None:
        if not (self.settings["idle_timeout"] and self.settings["idle_dim"]):
            self._bright().release()     # 待机调暗用不到它时，不让 PowerShell 常驻

    def _bright(self) -> Brightness:
        if self._brightness is None:
            self._brightness = Brightness(on_saved=self._dim_saved)
        return self._brightness

    def _dim_saved(self, value) -> None:
        """在亮度线程里调用：把调暗前的亮度记下来（None 表示已恢复），崩溃后下次启动据此还原。"""
        self.settings["dim_restore"] = value
        store.save_settings(self.settings)

    def _check_dim(self, tries: int = 3) -> None:
        b = self._brightness
        if b is None or b.available:
            return
        if b.available is None and tries > 1:        # 常驻 PowerShell 还在启动
            QTimer.singleShot(4000, lambda: self._check_dim(tries - 1))
            return
        self.settings["idle_dim"] = False             # 探测完确认不支持：关掉这个选项
        store.save_settings(self.settings)
        self.status.setText(tr("此设备不支持亮度调节"))
        if self.overlay.isVisible():
            self.open_settings()

    def _coord_key(self, coord) -> str:
        return f"{round(coord[0], 2)},{round(coord[1], 2)}"

    def _weather_refresh(self) -> None:
        self.cover.set_data(show_outdoor=self.settings["outdoor_weather"])
        if not self.settings["outdoor_weather"] or self._weather_busy:
            return
        self._weather_busy = True
        coord = self.settings["coord"]
        if coord is not None:
            self._load_weather(coord)
            return
        src = self.settings["weather_source"]
        picked = self._parse_source(src)
        if src == "ip":
            self.cover.set_data(weather_note=tr("正在获取天气…"))
            self._locate_by_ip()
        elif picked is not None:                 # 用户选定的某个候选位置：坐标就存在设置里，不用再查云端
            self._use_coord(picked)
        else:                                    # 自动：取候选里的第一个（排序与云端返回顺序无关），没有就退到网络定位
            self.cover.set_data(weather_note=tr("正在获取天气…"))
            self._jobs.submit(self._svc.device_locations, self._got_auto, lambda _e: self._locate_by_ip(),
                              priority=PRIORITY_IDLE)

    @staticmethod
    def _parse_source(src) -> tuple[float, float] | None:
        """「纬度,经度」形式的来源 -> 坐标；auto / ip / 旧版本留下的无法识别的值都返回 None（按自动处理）。"""
        try:
            lat, lon = (float(x) for x in str(src).split(","))
        except ValueError:
            return None
        return (lat, lon) if -90 <= lat <= 90 and -180 <= lon <= 180 else None

    def _locate_by_ip(self) -> None:
        self._net.submit(self._fetch_ip, self._use_coord, self._weather_failed)

    def _got_auto(self, locs: list) -> None:
        self._locations = list(locs)
        if locs:
            self._use_coord(locs[0][:2])
        else:
            self._locate_by_ip()

    def _use_coord(self, c) -> None:
        self.settings["coord"] = [c[0], c[1]]
        store.save_settings(self.settings)
        self._load_weather(c)

    def _apply_place(self) -> None:
        """当前位置的地名：按坐标和语言缓存在设置里，只在缺失时联网查一次。"""
        coord = self.settings["coord"]
        if not coord:
            return
        name = self._place_name(coord)
        if name:
            self.cover.set_data(place=name)
        else:
            self._resolve_place(coord, lambda n: self.cover.set_data(place=n))

    def _place_name(self, coord) -> str:
        return self.settings["place_names"].get(self._coord_key(coord), {}).get(i18n.lang, "")

    def _resolve_place(self, coord, then=None) -> None:
        lang, key = i18n.lang, self._coord_key(coord)

        def ok(name):
            self.settings["place_names"].setdefault(key, {})[lang] = name
            store.save_settings(self.settings)
            if then:
                then(name)
            self._reopen_settings_soon()

        self._net.submit(lambda: self._fetch_place(coord[0], coord[1], lang), ok, lambda _e: None)

    # ---------- 设置 ----------
    def open_settings(self) -> None:
        avail = self._brightness.available if self._brightness is not None else None
        if self._locations is None:                # 第一次打开：后台查一次候选位置，查到后刷新面板
            self._locations = []
            self._jobs.submit(self._svc.device_locations, self._got_candidates, lambda _e: self._got_candidates([]),
                              priority=PRIORITY_IDLE)
            locs = None
        else:
            locs = self._locations
        names = {self._coord_key(c): self._place_name(c) for c in (locs or [])}
        cur = self.settings["coord"]
        sheet.open_settings(self.overlay, self.settings, self._setting_changed, avail, self.show_cover,
                            locs, names, self._place_name(cur) if cur else "")

    def _got_candidates(self, locs: list) -> None:
        self._locations = list(locs)
        self._resolve_candidates()
        self._reopen_settings_soon()

    def _resolve_candidates(self) -> None:
        """还没有地名的候选位置逐个解析（结果会缓存）。要联网，关了室外天气就不查。"""
        if not self.settings["outdoor_weather"]:
            return
        for c in self._locations or []:
            if not self._place_name(c):
                self._resolve_place(c)

    def _reopen_settings(self) -> None:
        if self.overlay.isVisible() and self.overlay.title.text() == tr("设置"):
            self.open_settings()

    def _reopen_settings_soon(self) -> None:
        """设置面板还开着时，稍后刷新一次（合并短时间内多个地名返回，避免反复重建）。"""
        if self.overlay.isVisible() and self.overlay.title.text() == tr("设置"):
            self._reopen_timer.start()



    def _setting_changed(self, key: str, value) -> None:
        self.settings[key] = value
        store.save_settings(self.settings)
        if key == "idle_dim":
            if value:
                self._bright().probe()
                QTimer.singleShot(4000, self._check_dim)
            elif self._brightness is not None:
                self._brightness.restore()
        elif key == "weather_source":          # 换了位置来源：清掉当前位置和天气，下次重新取（地名按坐标缓存，不用清）
            self.settings["coord"] = None
            store.save_settings(self.settings)
            self._weather, self._weather_at = None, 0.0
            self.cover.set_data(place="")
        elif key == "outdoor_weather" and value:
            self._resolve_candidates()
        elif key == "idle_timeout":
            self._last_input = time.monotonic()
            if value and self.settings["idle_dim"]:
                self._bright().probe()

    # ---------- 语言 ----------

    def _set_home_label(self) -> None:
        self.home_label.setText(self.all_devices[0].home_name if self.all_devices else tr("米家"))

    def _retranslate(self) -> None:
        """按当前语言重设所有界面文字，并让卡片缓存失效重绘。"""
        self.btn_sort.setText(tr("排序"))
        self.btn_refresh.setText(tr("刷新"))
        self.btn_settings.setText(tr("设置"))
        self.btn_quit.setText(tr("退出"))
        self.btn_full.setText(tr("退出全屏" if self.isFullScreen() else "全屏"))
        self.btn_theme.setText(tr("日间" if self.settings["dark"] else "夜间"))
        self.btn_lang.setText("EN" if i18n.lang == "zh" else "中")
        self.tab_dev.setText(tr("设备"))
        self.tab_scn.setText(tr("自动化"))
        self.login_retry.setText(tr("重新获取二维码"))
        self._set_home_label()
        self._rebuild_rooms()
        self.dev_grid.invalidate()
        self.scn_grid.invalidate()

    def toggle_lang(self) -> None:
        i18n.lang = self.settings["lang"] = "en" if i18n.lang == "zh" else "zh"
        store.save_settings(self.settings)
        self.overlay.hide()
        self.status.setText("")
        self._retranslate()

    # ---------- 主题 ----------

    def _apply_theme(self) -> None:
        dark = self.settings["dark"]
        self.cp.theme = DARK if dark else LIGHT
        self.setStyleSheet(stylesheet(self.cp.theme))
        self.btn_theme.setText(tr("日间" if dark else "夜间"))
        self.overlay.set_theme(self.cp.theme)
        for g in (self.dev_grid, self.scn_grid):
            g.set_bg(self.cp.theme["bg"])

    def toggle_dark(self) -> None:
        self.settings["dark"] = not self.settings["dark"]
        store.save_settings(self.settings)
        self._apply_theme()

    # ---------- 生命周期 / 全屏 ----------

    def start(self) -> None:
        # 有缓存先画出来，登录检查与刷新在后台进行
        if self._use_cache:
            devices, power = store.load_cache()
            if devices:
                self.all_devices = devices
                tnames.apply_custom(devices, name_override_store.load_all())
                self.cp.power.update(power)
                self._devices_changed()
                self._enter_main(refresh=False)
        self._jobs.submit(self._svc.login_status, self._on_login_status, self._on_error)

    def closeEvent(self, event) -> None:
        keep_awake(False)
        self._close_camera()
        self._stop_preview()
        self._jobs.shutdown()
        QApplication.instance().removeEventFilter(self)
        self.cover.stop()
        self._net.shutdown()
        if self._brightness is not None:
            self._brightness.shutdown()   # 若仍处于调暗状态，先把亮度恢复再退出
        super().closeEvent(event)

    def keyPressEvent(self, e) -> None:
        if e.key() == Qt.Key.Key_F11:
            self.toggle_fullscreen()
        elif e.key() == Qt.Key.Key_Escape:
            if self.cover.isVisible():
                self._cover_dismiss()
            elif self.overlay.isVisible():
                self.overlay.hide()
            elif self.camera is not None and self.camera.isVisible():
                self._close_camera()
            elif self.isFullScreen():
                self.set_fullscreen(False)

    def set_fullscreen(self, on: bool) -> None:
        self.showFullScreen() if on else self.showNormal()
        keep_awake(on)
        self.btn_full.setText(tr("退出全屏" if on else "全屏"))
        self.btn_quit.setVisible(on and self._in_main)

    def toggle_fullscreen(self) -> None:
        self.set_fullscreen(not self.isFullScreen())

    # ---------- 登录 ----------

    def _on_login_status(self, ok: bool) -> None:
        if not ok:
            self._begin_login()
        elif self._in_main:
            self.refresh()
        else:
            self._enter_main()

    def _begin_login(self) -> None:
        self._in_main = False
        self._set_chrome(False)
        self.stack.setCurrentIndex(PAGE_LOGIN)
        self.login_retry.hide()
        self.login_qr.clear()
        self.login_info.setText(tr("正在获取登录二维码…"))

        def got(data):
            if data is None:  # 本地凭据已自动刷新
                self._enter_main()
                return
            self.login_qr.setPixmap(render_qr(data["loginUrl"], 320))
            self.login_info.setText(tr("请用米家 App 扫码登录"))
            self._jobs.submit(lambda: self._svc.qr_login_wait(data),
                              lambda _r: self._enter_main(), self._login_failed)

        self._jobs.submit(self._svc.qr_login_begin, got, self._login_failed)

    def _login_failed(self, exc: Exception) -> None:
        self.login_qr.clear()
        self.login_info.setText(str(exc) or tr("登录失败"))
        self.login_retry.show()

    # ---------- 页面 / 数据 ----------

    def _enter_main(self, refresh: bool = True) -> None:
        self._in_main = True
        self._set_chrome(True)
        self._show_page(PAGE_DEVICES)
        if refresh:
            self.refresh()

    def _set_chrome(self, on: bool) -> None:
        for b in self._bar_buttons:
            b.setVisible(on)
        self.tabs_host.setVisible(on)
        self.room_scroll.setVisible(on and self.stack.currentIndex() == PAGE_DEVICES)
        self.btn_quit.setVisible(on and self.isFullScreen())

    def _show_page(self, page: int) -> None:
        self.stack.setCurrentIndex(page)
        self.room_scroll.setVisible(page == PAGE_DEVICES)
        self.btn_sort.setVisible(page == PAGE_DEVICES)
        (self.tab_dev if page == PAGE_DEVICES else self.tab_scn).setChecked(True)

    def refresh(self) -> None:
        """设备列表 + 场景 + 开关状态 + 图标。"""
        self.status.setText(tr("正在加载…"))
        self._jobs.submit(self._svc.list_devices, self._on_devices, self._on_error)
        self._jobs.submit(self._svc.scene_list, self._on_scenes, self._on_error)

    def _on_devices(self, devices: list) -> None:
        self.all_devices = devices
        self._apply_names()
        self._set_home_label()
        self._devices_changed()
        self.status.setText("")
        self._refresh_states()
        self._load_icons(devices)

    def _apply_names(self) -> None:
        """显示名：本地自定义名优先，其次未改名英文设备的中文产品名。"""
        tnames.apply_custom(self.all_devices, name_override_store.load_all())
        self._localize_names()

    def _localize_names(self) -> bool:
        """未改名的英文设备用中文产品名替换（只读缓存，不联网；返回是否有变化）。

        数据来源与原版一致：规格缓存里的产品名（状态刷新时会加载），以及原版已解析并落盘的产品页名称。
        规格要等状态刷新加载过才有，所以列表刚到时可能还是英文，状态刷新完成后会再来一次。
        """
        overrides = name_override_store.load_all()
        todo = tnames.candidates(self.all_devices, overrides)
        if not todo:
            return False
        now = {d.did: d.name for d in todo}
        repl = self._svc.localized_product_names(list(now), now)
        by_model = {d.model: d.did for d in todo}
        for model, name in self._svc.cached_product_page_names(sorted(by_model)).items():
            repl[by_model[model]] = name
        if not tnames.apply_localized(self.all_devices, repl, overrides):
            return False
        self.dev_grid.invalidate()
        return True

    def _devices_changed(self) -> None:
        self._rebuild_rooms()
        self._apply_view()

    def _apply_view(self) -> None:
        """按房间过滤 + 排序，刷新设备网格。"""
        s = self.settings
        rows = [d for d in self.all_devices
                if not self._room_key or f"{d.home_name}/{d.room_name}" == self._room_key]
        self.dev_grid.set_items(store.sort_devices(rows, self.cp.power, s["sort"], s["desc"], s["order"]))
        if self._in_main:
            for d in rows:
                if d.online and self.cp.sizes.get(d.did, "small") != "small":
                    self._load_quick(d)

    def _refresh_states(self) -> None:
        """只刷开关状态，切小块提交；正在等写结果的设备不被回读覆盖。"""
        if self._state_loading or not self._in_main:
            return
        dids = [d.did for d in self.all_devices if d.online]
        chunks = [dids[i:i + STATE_CHUNK] for i in range(0, len(dids), STATE_CHUNK)]
        if not chunks:
            return
        self._state_loading = True
        left = [len(chunks)]

        def done():
            left[0] -= 1
            if left[0] == 0:
                self._state_loading = False
                self._localize_names()
                store.save_cache(self.all_devices, self.cp.power)
                self.dev_grid.invalidate()
                self._apply_view()
                self._refresh_quick()

        def ok(states: dict):
            self.cp.power.update({k: v for k, v in states.items() if k not in self.cp.busy})
            done()

        def err(exc: Exception):
            self._on_error(exc)
            done()

        for c in chunks:
            self._jobs.submit(lambda c=c: self._svc.power_states(c), ok, err)

    def _load_icons(self, devices: list) -> None:
        """图标走后台低优先级；core 层已有磁盘缓存，之后启动只读本地文件。"""
        models = sorted({d.model for d in devices if d.model} - set(self.cp.icons))
        if not models:
            return

        def loaded(path, m):
            if path:
                self.cp.set_icon(m, QPixmap(str(path)))
                self.dev_grid.invalidate()

        def got_urls(urls: dict):
            for model, url in urls.items():
                if url:
                    self._jobs.submit(lambda m=model, u=url: self._svc.icon_file(m, u),
                                      lambda path, m=model: loaded(path, m), priority=PRIORITY_IDLE)

        self._jobs.submit(lambda: self._svc.icon_urls(models), got_urls, priority=PRIORITY_IDLE)

    def _on_error(self, exc: Exception) -> None:
        self.status.setText(str(exc))

    def _rebuild_rooms(self) -> None:
        homes = {d.home_name for d in self.all_devices}
        seen: dict[str, str] = {}
        for d in self.all_devices:
            k = f"{d.home_name}/{d.room_name}"
            seen.setdefault(k, d.room_name if len(homes) == 1 else f"{d.home_name} {d.room_name}")
        entries = [("", tr("全屋"))] + list(seen.items())
        if self._room_key not in seen:
            self._room_key = ""
        for b in self._room_group.buttons():
            self._room_group.removeButton(b)
        _clear(self._room_lay)
        for key, name in entries:
            b = QPushButton(name)
            b.setObjectName("tab")
            b.setCheckable(True)
            b.setChecked(key == self._room_key)
            b.clicked.connect(lambda _c=False, k=key: self._select_room(k))
            self._room_group.addButton(b)
            self._room_lay.addWidget(b)
        self._room_lay.addStretch(1)

    def _select_room(self, key: str) -> None:
        self._room_key = key
        self._apply_view()

    def _on_scenes(self, scenes: list) -> None:
        self.scenes = scenes
        self.scn_grid.set_items(scenes)

    # ---------- 排序 ----------

    def _sort_changed(self) -> None:
        store.save_settings(self.settings)
        self._apply_view()

    def _on_reordered(self, keys: list) -> None:
        """拖动排序完成：把可见子集的新顺序写回全量顺序，并切到「自定义」。"""
        s = self.settings
        base = [d.did for d in store.sort_devices(self.all_devices, self.cp.power,
                                                  s["sort"], s["desc"], s["order"])]
        s["order"] = store.reslot(base, keys)
        s["sort"] = "custom"
        store.save_settings(s)
        self.status.setText(tr("已切换为自定义排序"))
        self._apply_view()

    # ---------- 操作 ----------

    def _anim_tick(self) -> None:
        self.cp.phase += 1
        for grid in (self.dev_grid, self.scn_grid):
            for it in grid.items:
                k = grid._key_of(it)
                if k in self.cp.busy:
                    grid.update_key(k)
        if not self.cp.busy:
            self._anim.stop()

    def _set_busy(self, grid, key: str, flag: bool) -> None:
        (self.cp.busy.add if flag else self.cp.busy.discard)(key)
        grid.invalidate(key)
        if flag and not self._anim.isActive():
            self._anim.start()

    def _on_device_tap(self, index: int, pos) -> None:
        dev = self.dev_grid.items[index]
        if not dev.online:
            return
        r = self.dev_grid._card_rect(index)
        if self.cp.sizes.get(dev.did, "small") != "small":
            hit = self.cp.chip_at(dev, r.width(), r.height(), pos)
            if hit:
                self._quick_write(dev, *hit)
                return
        current = self.cp.power.get(dev.did)
        if current is not None and power_hit(pos, r.width()):
            self._toggle(dev, current)
        elif is_camera(dev.model):
            hit = self.cp.preview_hit(dev, r.width(), r.height(), pos)
            if hit == "play":
                self._play_preview(dev)
            elif hit == "stop":
                self._stop_preview()
            elif hit in PTZ_BUTTONS:
                self.preview.motor(hit)
            else:                               # 放大按钮或卡片其它位置：进画面页
                self.open_camera(dev)
        else:
            self._open_detail(dev)

    def _open_detail(self, dev) -> None:
        open_detail(self.overlay, self._svc, self._jobs, dev,
                    self.cp.icons.get(dev.model), self.cp.power.get(dev.did), self._sheet_power,
                    self.cp.sizes.get(dev.did, "small"), lambda k, did=dev.did: self._on_size(did, k))

    # ---------- 摄像机 ----------

    def _play_preview(self, dev) -> None:
        if self.preview is None:
            try:
                from app.touch.preview import PreviewPlayer
            except ImportError as exc:
                self.status.setText(tr("缺少视频组件：") + str(exc))
                return
            self.preview = PreviewPlayer(self, self._svc, self.dev_grid, self.cp)
        self.preview.start(dev.did)

    def _stop_preview(self) -> None:
        if self.preview is not None:
            self.preview.stop()

    def open_camera(self, dev) -> None:
        self._stop_preview()            # 同一时间只连一路
        if self.camera is None:
            try:
                from app.touch.camera import CameraScreen
            except ImportError as exc:          # 没装视频 / 音频组件时退回普通详情
                self.status.setText(tr("缺少视频组件：") + str(exc))
                self._open_detail(dev)
                return
            self.camera = CameraScreen(self._root, self._svc, self._jobs)
            self.camera.on_power = self._sheet_power
            self.camera.on_settings = self._open_detail
            self.camera.on_last_frame = self._camera_frame
        self.camera.open(dev)

    def _camera_frame(self, did: str, image) -> None:
        """画面页断开时的最后一帧：也用作大卡片的模糊底图。"""
        self.cp.set_cover(did, image)
        self.dev_grid.invalidate(did)

    def _close_camera(self) -> None:
        if self.camera is not None and self.camera.isVisible():
            self.camera.close_screen()

    # ---------- 大卡片：卡片上的快捷控件 ----------

    def _on_size(self, did: str, size: str) -> None:
        """详情里改卡片大小：按设备保存，重排网格，需要时加载快捷控件。"""
        if size == "small":
            self.cp.sizes.pop(did, None)
        else:
            self.cp.sizes[did] = size
        store.save_settings(self.settings)
        self._apply_view()
        self.dev_grid.invalidate(did)

    def _load_quick(self, dev) -> None:
        """后台读一次设备规格和当前值，得到大卡片上要显示的控件。"""
        if dev.did in self._quick_req:
            return
        self._quick_req.add(dev.did)

        def job():
            qs = build_quick(self._svc.device_detail(dev.did))
            vals = self._svc.read_props(dev.did, [q.name for q in qs]) if qs else {}
            for q in qs:
                q.value = vals.get(q.name)
            return qs

        def ok(qs):
            self.cp.quick[dev.did] = qs
            self.dev_grid.invalidate(dev.did)

        def err(exc):
            self._quick_req.discard(dev.did)  # 下次视图刷新时重试
            self._on_error(exc)

        self._jobs.submit(job, ok, err)

    def _refresh_quick(self) -> None:
        for d in self.all_devices:
            qs = self.cp.quick.get(d.did)
            if not qs or not d.online or self.cp.sizes.get(d.did, "small") == "small":
                continue

            def ok(vals, did=d.did, qs=qs):
                if self._sliding == did:
                    return
                for q in qs:
                    if (did, q.name) not in self.cp.ctl_busy:
                        q.value = vals.get(q.name)
                self.dev_grid.invalidate(did)

            self._jobs.submit(lambda did=d.did, qs=qs: self._svc.read_props(did, [q.name for q in qs]), ok)

    def _ptz_at(self, index: int, pos) -> bool:
        """按住的是小画面上的云台键：长按时连续转动，而不是拖动卡片。"""
        r = self.dev_grid._card_rect(index)
        return self.cp.preview_hit(self.dev_grid.items[index], r.width(), r.height(), pos) in PTZ_BUTTONS

    def _slider_at(self, index: int, pos):
        dev = self.dev_grid.items[index]
        if not dev.online or self.cp.sizes.get(dev.did, "small") == "small":
            return None
        r = self.dev_grid._card_rect(index)
        hit = self.cp.slider_at(dev, r.width(), r.height(), pos)
        return None if hit is None or (dev.did, hit[0].name) in self.cp.ctl_busy else hit

    def _on_slider(self, index: int, q, ratio: float, final: bool) -> None:
        """拖卡片里的滑块：过程中实时显示，松手后才写入云端（写入期间该控件变淡）。"""
        dev = self.dev_grid.items[index]
        n = max(1, round((q.hi - q.lo) / q.step))
        val = q.lo + round(ratio * n) * q.step
        if q.ptype != "float":
            val = int(val)
        if self._sliding is None:
            self._sliding, self._slide_old = dev.did, q.value
        q.value = val
        if not final:
            self.dev_grid.update_key(dev.did)
            return
        self._sliding = None
        self._quick_write(dev, q, val, old=self._slide_old)

    def _quick_write(self, dev, q, value, old=None) -> None:
        key = (dev.did, q.name)
        if key in self.cp.ctl_busy:
            return
        old = q.value if old is None else old
        self.cp.ctl_busy.add(key)
        self.dev_grid.invalidate(dev.did)

        def done():
            self.cp.ctl_busy.discard(key)
            self.dev_grid.invalidate(dev.did)

        def ok(_r):
            q.value = value
            done()

        def err(exc):
            q.value = old
            done()
            self.status.setText(f"{dev.name}：{exc}")

        self._jobs.submit(lambda: self._svc.write_prop(dev.did, q.name, value),
                          ok, err, priority=PRIORITY_CONTROL)

    def _sheet_power(self, did: str, new_state: bool) -> None:
        """详情里的电源键写入成功后，同步卡片（和打开着的摄像机画面页）。"""
        self.cp.power[did] = new_state
        self.dev_grid.invalidate(did)
        cam = self.camera
        if cam is not None and cam.dev is not None and cam.dev.did == did and cam.power != new_state:
            cam.power_changed(new_state)

    def _toggle(self, dev, current: bool) -> None:
        did = dev.did
        if did in self.cp.busy:
            return
        # 等云端真正返回才更新显示；期间该卡片转圈并忽略重复点击
        self._set_busy(self.dev_grid, did, True)

        def ok(new_state):
            self.cp.power[did] = new_state
            self._set_busy(self.dev_grid, did, False)
            self.status.setText("")

        def err(exc):
            self._set_busy(self.dev_grid, did, False)
            self.status.setText(f"{dev.name}：{exc}")

        self._jobs.submit(lambda: self._svc.toggle_power(did, current),
                          ok, err, priority=PRIORITY_CONTROL)

    def _on_scene_tap(self, index: int, pos) -> None:
        sc = self.scn_grid.items[index]
        if sc.scene_id in self.cp.busy:
            return
        self._set_busy(self.scn_grid, sc.scene_id, True)

        def finish(msg):
            self._set_busy(self.scn_grid, sc.scene_id, False)
            self.status.setText(msg)

        self._jobs.submit(lambda: self._svc.run_scene(sc),
                          lambda _r: finish(tr("已执行：") + sc.name),
                          lambda exc: finish(str(exc)), priority=PRIORITY_CONTROL)
