# SPDX-License-Identifier: GPL-3.0-or-later
# MiHome-Windows: 米家设备的 Windows 桌面控制端
# Copyright (C) 2026 MiHome-Windows contributors
"""二级弹出卡片：窗口内的浮层（不是新窗口，全屏中控下不会被切走）。

样式参照米家平板版：居中的竖向大圆角卡片，顶部返回 + 居中标题，下面是一块块白色分组，
每行「彩色圆形图标 + 标题 + 右侧控件」。同一个浮层承载「设备详情」和「排序设置」。
详情按设备规格生成：电源键 / 开关 / 滑块 / 枚举胶囊 / 动作瓷砖 / 只读数值条；
写入时控件置灰，云端返回后才算完成。
"""

import math
from types import SimpleNamespace

from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import QColor, QPainter, QPen
from PySide6.QtWidgets import (
    QAbstractButton, QButtonGroup, QFrame, QGridLayout, QHBoxLayout, QLabel,
    QPushButton, QScrollArea, QSlider, QVBoxLayout, QWidget,
)

from app.core.jobs import PRIORITY_CONTROL
from app.touch.grid import touch_scroll
from app.touch import i18n
from app.touch.i18n import opt_label, pick, tr
from app.touch.store import IDLE_MAX, IDLE_STEP
from app.touch.store import SORT_MODES
from app.touch.theme import SHEET_ACCENT

MIN_W, MAX_W = 520, 1000  # 弹层宽度范围（逻辑像素），在其间随内容自适应
COLORS: dict = {}  # 当前主题，由 Overlay.set_theme 写入，自绘控件读取


# ---------- 自绘小部件 ----------

def _glyph(p: QPainter, kind: str, c: QPointF, s: float, color: QColor) -> None:
    """图标字形：power / range / mode / play，s 为缩放（1.0 约 22px 见方）。"""
    pen = QPen(color, 2.4 * s)
    pen.setCapStyle(Qt.PenCapStyle.RoundCap)
    p.setPen(pen)
    p.setBrush(Qt.BrushStyle.NoBrush)
    if kind == "power":
        p.drawArc(QRectF(c.x() - 8 * s, c.y() - 7 * s, 16 * s, 16 * s), 130 * 16, 280 * 16)
        p.drawLine(QPointF(c.x(), c.y() - 10 * s), QPointF(c.x(), c.y() - 1 * s))
    elif kind == "range":
        for dy, kx in ((-5, -3), (5, 4)):
            p.drawLine(QPointF(c.x() - 9 * s, c.y() + dy * s), QPointF(c.x() + 9 * s, c.y() + dy * s))
            p.setBrush(color)
            p.drawEllipse(QPointF(c.x() + kx * s, c.y() + dy * s), 3 * s, 3 * s)
            p.setBrush(Qt.BrushStyle.NoBrush)
    elif kind == "mode":
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(color)
        for dx in (-5, 5):
            for dy in (-5, 5):
                p.drawRoundedRect(QRectF(c.x() + (dx - 3.5) * s, c.y() + (dy - 3.5) * s, 7 * s, 7 * s), 2 * s, 2 * s)
    else:  # play
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(color)
        p.drawPolygon([QPointF(c.x() - 5 * s, c.y() - 8 * s), QPointF(c.x() - 5 * s, c.y() + 8 * s),
                       QPointF(c.x() + 8 * s, c.y())])


class IconCircle(QWidget):
    def __init__(self, kind: str, size: int = 44):
        super().__init__()
        self.kind = kind
        self.setFixedSize(size, size)
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)

    def paintEvent(self, e) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor(SHEET_ACCENT))
        p.drawEllipse(self.rect())
        _glyph(p, self.kind, QPointF(self.rect().center()) + QPointF(0.5, 0.5), self.width() / 44, QColor("white"))


class Switch(QAbstractButton):
    """iOS 式开关。"""

    def __init__(self):
        super().__init__()
        self.setCheckable(True)
        self.setFixedSize(72, 40)

    def paintEvent(self, e) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        if not self.isEnabled():
            p.setOpacity(0.5)
        on = self.isChecked()
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor(SHEET_ACCENT if on else COLORS["sheet_track"]))
        p.drawRoundedRect(self.rect(), 20, 20)
        p.setBrush(QColor("white"))
        p.drawEllipse(QRectF(36 if on else 4, 4, 32, 32))


class PowerButton(QAbstractButton):
    """详情顶部的大圆形电源键。"""

    def __init__(self, on: bool):
        super().__init__()
        self.on = on
        self.setFixedSize(92, 92)

    def paintEvent(self, e) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        if not self.isEnabled():
            p.setOpacity(0.5)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor(SHEET_ACCENT if self.on else COLORS["sheet_track"]))
        p.drawEllipse(self.rect())
        _glyph(p, "power", QPointF(self.rect().center()), 1.9,
               QColor("white") if self.on else QColor(COLORS["dim"]))


# ---------- 浮层 ----------

class Overlay(QWidget):
    def __init__(self, parent):
        super().__init__(parent)
        self.setObjectName("overlay")
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self._pw = MIN_W
        self.token = 0  # 每次打开自增，作废上一次未返回的异步回调
        self.panel = QFrame(self)
        self.panel.setObjectName("panel")
        col = QVBoxLayout(self.panel)
        col.setContentsMargins(18, 14, 18, 18)
        head = QHBoxLayout()
        back = QPushButton("←")
        back.setObjectName("back")
        back.clicked.connect(self.hide)
        mid = QVBoxLayout()
        mid.setSpacing(0)
        self.title = QLabel()
        self.title.setObjectName("ptitle")
        self.title.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.subtitle = QLabel()
        self.subtitle.setObjectName("psub")
        self.subtitle.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.qmark = QPushButton("?")          # 英文设备名后面的提示按钮（只有需要时才显示）
        self.qmark.setObjectName("qmark")
        self.qmark.clicked.connect(self._toggle_help)
        trow = QHBoxLayout()
        trow.setSpacing(8)
        trow.addStretch(1)
        trow.addWidget(self.title)
        trow.addWidget(self.qmark)
        trow.addStretch(1)
        mid.addLayout(trow)
        mid.addWidget(self.subtitle)
        spacer = QWidget()
        spacer.setFixedWidth(56)
        head.addWidget(back)
        head.addLayout(mid, 1)
        head.addWidget(spacer)
        col.addLayout(head)
        self.help_box = QFrame()
        self.help_box.setObjectName("helpbox")
        hl = QVBoxLayout(self.help_box)
        hl.setContentsMargins(16, 12, 16, 12)
        self.help_label = QLabel()
        self.help_label.setObjectName("help")
        self.help_label.setWordWrap(True)
        hl.addWidget(self.help_label)
        self.help_box.hide()
        col.addWidget(self.help_box)
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        scroll.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        touch_scroll(scroll.viewport())
        body = QWidget()
        body.setObjectName("pbody")
        self.lay = QVBoxLayout(body)
        self.lay.setSpacing(12)
        self.lay.setContentsMargins(0, 0, 0, 0)
        scroll.setWidget(body)
        self.scroll = scroll
        col.addWidget(scroll, 1)
        self._tall = True
        self.hide()

    def set_theme(self, theme: dict) -> None:
        COLORS.clear()
        COLORS.update(theme)

    def _toggle_help(self) -> None:
        self.help_box.setVisible(self.help_box.isHidden())

    def open(self, title: str, subtitle: str = "", tall: bool = True, help_text: str = "") -> QVBoxLayout:
        """help_text 非空时，标题后显示「?」按钮，点击展开 / 收起这段说明。"""
        self.token += 1
        self.clear()
        self.help_box.hide()
        self.help_label.setText(help_text)
        self.qmark.setVisible(bool(help_text))
        self.title.setText(title)
        self.subtitle.setText(subtitle)
        self.subtitle.setVisible(bool(subtitle))
        self._tall = tall
        self._pw = MIN_W
        self._place()
        self.show()
        self.raise_()
        return self.lay

    def clear(self) -> None:
        _drop(self.lay)

    def max_width(self) -> int:
        return min(self.width() - 40, MAX_W)

    def fit(self) -> None:
        """内容建好后调用：宽度在最小值与最大值之间随内容自适应。
        内容再宽也放不下时，用满最大宽度并让文字折行，避免左右滑动。"""
        maxw = self.max_width()
        for child in self.panel.findChildren(QWidget):
            child.ensurePolished()  # 样式（字号、内边距）生效后再量，否则会量小
        for child in self.lay.parentWidget().findChildren(QWidget):
            child.show()  # 新建的子控件要到下一轮事件循环才显示，未显示的控件布局当作空，会量成 0（只处理内容区，别把默认隐藏的提示框也显示出来）
        self.lay.invalidate()
        need = lambda: self.lay.totalMinimumSize().width() + 36  # noqa: E731  36 = 面板左右内边距
        if need() > maxw:
            for lb in self.panel.findChildren(QLabel):
                lb.setWordWrap(True)
            self._pw = maxw
        else:
            self._pw = max(MIN_W, need())
        self._place()

    def _place(self) -> None:
        w, h = self.width(), self.height()
        pw = min(self._pw, w - 40)
        ph = min(h - 40, 1100) if self._tall else min(h - 40, 470)
        self.panel.setGeometry((w - pw) // 2, (h - ph) // 2, pw, ph)

    def resizeEvent(self, e) -> None:
        self._place()

    def mousePressEvent(self, e) -> None:
        if not self.panel.geometry().contains(e.position().toPoint()):
            self.hide()


def _drop(lay) -> None:
    while lay.count():
        item = lay.takeAt(0)
        if item.widget():
            item.widget().deleteLater()
        elif item.layout():
            _drop(item.layout())


def _section() -> tuple[QFrame, QVBoxLayout]:
    f = QFrame()
    f.setObjectName("sec")
    v = QVBoxLayout(f)
    v.setContentsMargins(20, 14, 20, 14)
    return f, v


def _label(text: str, name: str = "") -> QLabel:
    lb = QLabel(text)
    if name:
        lb.setObjectName(name)
    return lb


def _pill(text: str, checkable: bool = True) -> QPushButton:
    b = QPushButton(text)
    b.setObjectName("pill")
    b.setCheckable(checkable)
    return b


def _switch_row(kind: str, text: str, on: bool) -> tuple[QWidget, Switch]:
    row = QWidget()
    h = QHBoxLayout(row)
    h.setContentsMargins(0, 4, 0, 4)
    sw = Switch()
    sw.setChecked(on)
    h.addWidget(IconCircle(kind))
    h.addWidget(_label(text, "row"), 1)
    h.addWidget(sw)
    return row, sw


# ---------- 排序 ----------

def open_sort(ov: Overlay, settings: dict, apply) -> None:
    lay = ov.open(tr("排序"), tall=False)
    sec, v = _section()
    grid = QGridLayout()
    group = QButtonGroup(ov)
    for k, (mode, name) in enumerate(SORT_MODES):
        b = _pill(tr(name))
        b.setChecked(settings["sort"] == mode)
        b.clicked.connect(lambda _c=False, m=mode: (settings.__setitem__("sort", m), apply()))
        group.addButton(b)
        grid.addWidget(b, k // 2, k % 2)
    v.addLayout(grid)
    lay.addWidget(sec)
    sec2, v2 = _section()
    row, sw = _switch_row("range", tr("降序"), settings["desc"])
    sw.clicked.connect(lambda c: (settings.__setitem__("desc", c), apply()))
    v2.addWidget(row)
    lay.addWidget(sec2)
    lay.addStretch(1)


# ---------- 设置 ----------

DIM_LEVELS = (5, 10, 20, 30, 50)                # 待机时降到的亮度百分比


def _pill_grid(options, current, on_pick, cols: int):
    """一组互斥胶囊：options 为 [(值, 文字)]。"""
    grid = QGridLayout()
    group = QButtonGroup(grid)
    for k, (value, text) in enumerate(options):
        b = _pill(text)
        b.setChecked(value == current)
        b.clicked.connect(lambda _c=False, v=value: on_pick(v))
        group.addButton(b)
        grid.addWidget(b, k // cols, k % cols)
    return grid


def timeout_text(seconds: int) -> str:
    if not seconds:
        return tr("关闭")
    m, s = divmod(seconds, 60)
    return " ".join(([f"{m} {tr('分钟')}"] if m else []) + ([f"{s} {tr('秒')}"] if s else []))


def _timeout_slider(head: QHBoxLayout, seconds: int, on_set) -> QSlider:
    """待机超时滑块：0 为关闭，每格 IDLE_STEP 秒。拖动时只更新文字，松手才保存。"""
    num = _label(timeout_text(seconds), "row")
    head.addWidget(num)
    slider = QSlider(Qt.Orientation.Horizontal)
    slider.setObjectName("idletimeout")
    slider.setRange(0, IDLE_MAX // IDLE_STEP)
    slider.setPageStep(1)
    slider.setMinimumHeight(48)
    slider.setValue(round(seconds / IDLE_STEP))

    def changed(i):
        num.setText(timeout_text(i * IDLE_STEP))
        if not slider.isSliderDown():          # 点轨道或键盘：直接生效
            on_set(i * IDLE_STEP)

    slider.valueChanged.connect(changed)
    slider.sliderReleased.connect(lambda: on_set(slider.value() * IDLE_STEP))
    return slider


def open_settings(ov: Overlay, settings: dict, on_change, dim_available, preview,
                  locations=None, names=None, place: str = "") -> None:
    """待机屏设置：超时、变暗、室外天气、预览。on_change(键, 值) 由窗口处理并保存；
    dim_available 为 False 表示本设备不支持亮度调节（该选项置灰），None 表示还没探测过。"""
    lay = ov.open(tr("设置"))

    sec, v = _section()
    head = QHBoxLayout()
    head.addWidget(IconCircle("mode"))
    head.addWidget(_label(tr("待机屏幕"), "row"), 1)
    v.addLayout(head)
    v.addWidget(_timeout_slider(head, settings["idle_timeout"], lambda t: on_change("idle_timeout", t)))
    lay.addWidget(sec)

    sec2, v2 = _section()
    row, sw = _switch_row("range", tr("待机时降低屏幕亮度"), bool(settings["idle_dim"]) and dim_available is not False)
    sw.clicked.connect(lambda c: on_change("idle_dim", c))
    v2.addWidget(row)
    if dim_available is False:
        sw.setEnabled(False)
        v2.addWidget(_label(tr("此设备不支持亮度调节"), "psub"))
    else:
        v2.addWidget(_label(tr("降低到"), "psub"))
        v2.addLayout(_pill_grid([(n, f"{n}%") for n in DIM_LEVELS], settings["idle_dim_level"],
                                lambda n: on_change("idle_dim_level", n), 5))
    lay.addWidget(sec2)

    sec3, v3 = _section()
    row, sw3 = _switch_row("power", tr("显示室外天气与空气质量"), bool(settings["outdoor_weather"]))
    sw3.clicked.connect(lambda c: on_change("outdoor_weather", c))
    v3.addWidget(row)
    note = _label(tr("联网获取；只发送取整到约 1 公里的位置"), "psub")
    note.setWordWrap(True)
    v3.addWidget(note)
    v3.addWidget(_label(tr("位置来源"), "psub"))
    # 所有可选位置：自动 / 设备与家庭自带的位置（附地名）/ 网络定位。选哪个就固定用哪个
    options = [("auto", tr("自动"))]
    for lat, lon, label in locations or []:
        key = f"{round(lat, 2)},{round(lon, 2)}"
        name = (names or {}).get(key, "")
        options.append((key, f"{label} · {name}" if label and name else (label or name or key)))
    options.append(("ip", tr("网络定位")))
    v3.addLayout(_pill_grid(options, settings["weather_source"], lambda s: on_change("weather_source", s), 1))
    if locations is None:
        v3.addWidget(_label(tr("正在查找位置…"), "psub"))
    v3.addWidget(_label(tr("当前位置：") + (place or tr("未获取")), "psub"))   # 让用户能看出位置对不对
    lay.addWidget(sec3)

    grid = QGridLayout()
    grid.addWidget(_tile(SimpleNamespace(desc=tr("立即预览待机屏")), lambda _a, _b: (ov.hide(), preview())), 0, 0)
    holder = QWidget()
    holder.setLayout(grid)
    lay.addWidget(holder)
    lay.addStretch(1)


# ---------- 设备详情 ----------

def _rename_hint(name: str) -> str:
    """名字是英文时返回「怎么改名」的说明，否则返回空串（不显示「?」按钮）。"""
    if not (name.isascii() and any(ch.isalpha() for ch in name)):
        return ""
    return tr("这个设备的名称是英文。名称来自米家云端，Touch 里不能直接改名。"
              "请在米家 App 里修改设备名称，再回到这里点「刷新」；"
              "也可以在原版界面里设置本地名称（两边共用）。")


def open_detail(ov: Overlay, svc, jobs, dev, icon, state, on_power, size="small", on_size=None) -> None:
    """icon: 设备图标 QPixmap 或 None；state: 当前开关状态或 None；
    on_power(did, new_state): 电源键写入成功后回调，用来同步卡片；
    size / on_size(key): 当前卡片大小（small/wide/large）与修改回调。"""
    sub = f"{dev.room_name}" + ("" if state is None else f" | {tr('已开' if state else '已关')}")
    lay = ov.open(dev.name, sub, help_text=_rename_hint(dev.name))
    token = ov.token
    note = _label(tr("加载中…"), "psub")
    note.setAlignment(Qt.AlignmentFlag.AlignCenter)
    lay.addWidget(note)

    def alive() -> bool:
        return ov.isVisible() and ov.token == token

    def fail(exc):
        if alive():
            note.setText(str(exc))

    def got_detail(detail):
        if not alive():
            return
        props = [p for p in detail.props if p.writable and
                 (p.value_list or p.type in ("bool", "int", "uint", "float"))]
        stats = [p for p in detail.props if p.readable and not p.writable
                 and p.type in ("int", "uint", "float")][:4]
        names = [p.name for p in props + stats]
        jobs.submit(lambda: svc.read_props(dev.did, names),
                    lambda vals: build(detail, props, stats, vals), fail, priority=PRIORITY_CONTROL)

    def write(widget, name, value, on_error=None):
        """写入期间控件置灰；云端返回后才恢复。"""
        widget.setEnabled(False)

        def done(exc=None):
            if ov.token != token:  # 弹层已换成别的设备，控件已销毁
                return
            widget.setEnabled(True)
            if exc is not None and on_error:
                on_error()
            note.setText("" if exc is None else str(exc))

        jobs.submit(lambda: svc.write_prop(dev.did, name, value),
                    lambda _r: done(), done, priority=PRIORITY_CONTROL)

    def build(detail, props, stats, vals):
        nonlocal note
        if not alive():
            return
        ov.clear()
        note = _label("", "psub")  # 旧的提示标签已随 clear 销毁，重新建一个
        note.setAlignment(Qt.AlignmentFlag.AlignCenter)
        if state is not None:
            lay.addWidget(_hero(dev, icon, state))
        if stats:
            lay.addWidget(_stats(stats, vals))
        if on_size:
            lay.addWidget(_size_card(size, on_size))
        bools = [p for p in props if p.type == "bool" and not p.value_list]
        if bools:
            sec, v = _section()
            for p in bools:
                row, sw = _switch_row("power", pick(p.desc), bool(vals.get(p.name)))
                sw.clicked.connect(lambda c, p=p, sw=sw: write(sw, p.name, c, lambda: sw.setChecked(not c)))
                v.addWidget(row)
            lay.addWidget(sec)
        for p in props:
            if p.value_list:
                lay.addWidget(_enum_card(p, vals.get(p.name), write, ov.max_width() - 76))
            elif p.type != "bool" and p.range:
                lay.addWidget(_range_card(p, vals.get(p.name), write))
        if detail.actions:
            grid = QGridLayout()
            for k, a in enumerate(detail.actions):
                grid.addWidget(_tile(a, run), k // 2, k % 2)
            holder = QWidget()
            holder.setLayout(grid)
            lay.addWidget(holder)
        if not (state is not None or stats or props or detail.actions):
            lay.addWidget(_label(tr("没有可控制的属性"), "psub"))
        lay.addWidget(note)
        lay.addStretch(1)
        ov.fit()

    def run(action, btn):
        btn.setEnabled(False)

        def done(exc=None):
            if ov.token != token:
                return
            btn.setEnabled(True)
            note.setText(str(exc) if exc is not None else tr("已执行：") + pick(action.desc))

        jobs.submit(lambda: svc.run_action(dev.did, action.name),
                    lambda _r: done(), done, priority=PRIORITY_CONTROL)

    def _hero(dev, icon, state):
        w = QWidget()
        h = QHBoxLayout(w)
        h.setContentsMargins(6, 8, 6, 8)
        if icon is not None:
            pic = QLabel()
            pic.setPixmap(icon)
            h.addWidget(pic)
        col = QVBoxLayout()
        status = _label(tr("已开" if state else "已关"), "hero")
        col.addWidget(status)
        col.addWidget(_label(dev.model, "psub"))
        h.addLayout(col, 1)
        btn = PowerButton(state)
        h.addWidget(btn)

        def toggle():
            cur = btn.on
            btn.setEnabled(False)
            status.setText(tr("请稍候…"))

            def ok(new):
                on_power(dev.did, new)  # 云端状态已变，卡片必须同步
                if ov.token != token:
                    return
                btn.on = new
                btn.setEnabled(True)
                status.setText(tr("已开" if new else "已关"))

            def err(exc):
                if ov.token != token:
                    return
                btn.setEnabled(True)
                status.setText(tr("已开" if cur else "已关"))
                note.setText(str(exc))

            jobs.submit(lambda: svc.toggle_power(dev.did, cur), ok, err, priority=PRIORITY_CONTROL)

        btn.clicked.connect(toggle)
        return w

    jobs.submit(lambda: svc.device_detail(dev.did), got_detail, fail, priority=PRIORITY_CONTROL)


def _size_card(size: str, on_size) -> QFrame:
    sec, v = _section()
    head = QHBoxLayout()
    head.addWidget(IconCircle("mode"))
    head.addWidget(_label(tr("卡片大小"), "row"), 1)
    v.addLayout(head)
    row = QHBoxLayout()
    group = QButtonGroup(sec)
    for key, name in (("small", "标准"), ("wide", "宽"), ("large", "大")):
        b = _pill(tr(name))
        b.setChecked(size == key)
        group.addButton(b)
        b.clicked.connect(lambda _c=False, k=key: on_size(k))
        row.addWidget(b)
    v.addLayout(row)
    return sec


def _stats(stats, vals) -> QFrame:
    sec, _ = _section()
    h = QHBoxLayout()
    for p in stats:
        v = vals.get(p.name)
        col = QVBoxLayout()
        text = "--" if v is None else (f"{v:.2f}".rstrip("0").rstrip(".") if isinstance(v, float) else str(v))
        a = _label(text, "stat")
        a.setAlignment(Qt.AlignmentFlag.AlignCenter)
        b = _label(pick(p.desc), "psub")
        b.setAlignment(Qt.AlignmentFlag.AlignCenter)
        b.setWordWrap(True)
        col.addWidget(a)
        col.addWidget(b)
        h.addLayout(col, 1)
    sec.layout().addLayout(h)
    return sec


def _range_card(p, value, write) -> QFrame:
    lo, hi, step = p.range
    step = step or 1
    n = max(1, round((hi - lo) / step))
    val = lambda i: (lo + i * step) if p.type == "float" else int(lo + i * step)  # noqa: E731
    sec, v = _section()
    head = QHBoxLayout()
    head.addWidget(IconCircle("range"))
    head.addWidget(_label(pick(p.desc), "row"), 1)
    num = _label("", "row")
    head.addWidget(num)
    v.addLayout(head)
    slider = QSlider(Qt.Orientation.Horizontal)
    slider.setRange(0, n)
    slider.setMinimumHeight(48)
    slider.setValue(round((value - lo) / step) if value is not None else 0)
    num.setText(str(val(slider.value())))
    slider.valueChanged.connect(lambda i: num.setText(str(val(i))))
    slider.sliderReleased.connect(lambda: write(slider, p.name, val(slider.value())))
    v.addWidget(slider)
    return sec


def _enum_card(p, value, write, avail: int) -> QFrame:
    sec, v = _section()
    head = QHBoxLayout()
    head.addWidget(IconCircle("mode"))
    head.addWidget(_label(pick(p.desc), "row"), 1)
    v.addLayout(head)
    group = QButtonGroup(sec)
    cur = [value]
    pills = []
    for item in p.value_list:
        b = _pill(opt_label(item))
        b.ensurePolished()
        b.setChecked(item["value"] == value)
        group.addButton(b)

        def choose(_c=False, item=item):
            prev, cur[0] = cur[0], item["value"]
            write(sec, p.name, item["value"], lambda: _restore(group, p.value_list, prev, cur))

        b.clicked.connect(choose)
        pills.append(b)
    # 每行放几个：按最宽的胶囊和可用宽度算，最多 3 列，放不下就减列
    wmax = max((b.sizeHint().width() + 6 for b in pills), default=0)
    grid = QGridLayout()
    cols = next((n for n in (3, 2) if n * wmax + (n - 1) * grid.spacing() <= avail), 1)
    for k, b in enumerate(pills):
        grid.addWidget(b, k // cols, k % cols)
    v.addLayout(grid)
    return sec


def _restore(group, value_list, prev, cur) -> None:
    cur[0] = prev
    for b, item in zip(group.buttons(), value_list):
        b.setChecked(item["value"] == prev)


def _tile(action, run) -> QPushButton:
    b = QPushButton()
    b.setObjectName("tile")
    h = QHBoxLayout(b)
    h.setContentsMargins(20, 0, 16, 0)
    h.addWidget(IconCircle("play"))
    lb = _label(pick(action.desc), "row")
    lb.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
    h.addWidget(lb, 1)
    b.clicked.connect(lambda: run(action, b))
    return b
