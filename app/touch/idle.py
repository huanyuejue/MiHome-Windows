# SPDX-License-Identifier: GPL-3.0-or-later
# MiHome-Windows: 米家设备的 Windows 桌面控制端
# Copyright (C) 2026 MiHome-Windows contributors
"""待机屏：无操作一段时间后盖住整个窗口，显示时间、日期、农历、天气和室内环境。

布局参照 iOS 的待机显示：纯黑底，左右两半屏，右上角显示电量和亮度图标（点开是亮度滑块）。每半屏各自上下滑动切换页面，轻点任意位置退出。
- 左半屏：数字时钟 / 日期大字 / 方形模拟钟 / 圆形模拟钟
- 右半屏：室外天气 / 室内环境 / 月历
竖屏时改为上下两半屏。全部自绘，每秒只重绘变化的那一半（模拟钟要走秒针，其余页面每分钟才变）。
"""

import calendar
import math
import time
from datetime import datetime

from PySide6.QtCore import QPointF, QRectF, Qt, QTimer, Signal
from PySide6.QtGui import QColor, QFont, QFontMetricsF, QPainter, QPainterPath, QPen
from PySide6.QtWidgets import QWidget

from app.touch import i18n, lunar
from app.touch.i18n import tr
from app.touch.weather import aqi_color, aqi_level, cn_aqi, wmo
from app.touch.winutil import battery

LEFT_PAGES = ("time", "date", "square", "round")
RIGHT_PAGES = ("outdoor", "indoor", "calendar")

WHITE, DIM, RED, ORANGE = QColor("#ffffff"), QColor("#8e8e93"), QColor("#ff453a"), QColor("#ff9f0a")
GREEN = QColor("#30d158")
_SWIPE_MIN = 40      # 竖向滑动超过这么多像素算翻页
_TAP_MAX = 20        # 移动不超过这么多像素算轻点
_SLIDER_HIDE_MS = 4000  # 亮度滑块无操作多久后收起
_LEVEL_MIN = 5       # 滑块下限：不让屏幕黑到看不见

_WEEK_ZH = "一二三四五六日"
_WEEK_EN = ("Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun")
_MONTH_EN = ("Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec")


def weekday_text(d: datetime) -> str:
    return "周" + _WEEK_ZH[d.weekday()] if i18n.lang == "zh" else _WEEK_EN[d.weekday()]


def month_text(d: datetime) -> str:
    return f"{d.month}月" if i18n.lang == "zh" else _MONTH_EN[d.month - 1]


def lunar_label(d: datetime) -> str:
    """农历文字；英文模式不显示（农历是中文历法）。"""
    return lunar.lunar_text(d.date()) if i18n.lang == "zh" else ""


class _RoundPen(QPen):
    """圆头画笔（QPen 构造函数不接受线帽参数）。"""

    def __init__(self, color, width):
        super().__init__(QColor(color), width)
        self.setCapStyle(Qt.PenCapStyle.RoundCap)


def _font(px: float, bold: bool = True) -> QFont:
    f = QFont("Microsoft YaHei UI")
    f.setPixelSize(max(8, int(px)))
    f.setBold(bold)
    return f


def _text(p: QPainter, rect: QRectF, s: str, px: float, color=WHITE, align=Qt.AlignmentFlag.AlignCenter, bold=True) -> None:
    p.setFont(_font(px, bold))
    p.setPen(color)
    p.drawText(rect, align, s)


def _fmt_temp(v) -> str:
    return "--" if v is None else f"{round(v)}°"


def _ink_h(s: str, px: float, bold: bool = True) -> float:
    """字形墨迹的实际高度（不含字体行距留白）。"""
    return QFontMetricsF(_font(px, bold)).tightBoundingRect(s).height()


def _ink_text(p: QPainter, rect: QRectF, s: str, px: float, color=WHITE, align: str = "c", bold: bool = True) -> None:
    """绘制文字，使字形墨迹（而不是字体行框）在 rect 里垂直居中。align: l 靠左 / c 居中 / r 靠右。"""
    f = _font(px, bold)
    fm = QFontMetricsF(f)
    w = fm.horizontalAdvance(s)
    x = rect.left() if align == "l" else rect.right() - w if align == "r" else rect.center().x() - w / 2
    p.setFont(f)
    p.setPen(color)
    p.drawText(QPointF(x, rect.center().y() - fm.tightBoundingRect(s).center().y()), s)


def draw_weather_icon(p: QPainter, r: QRectF, kind: str, is_day: bool = True) -> None:
    """天气图标：晴 / 月 / 多云 / 局部多云 / 雨 / 雪 / 雷 / 雾，全部用基本图形画。"""
    s = min(r.width(), r.height())
    c = r.center()
    p.save()
    p.setRenderHint(QPainter.RenderHint.Antialiasing, True)

    def sun(cx, cy, rad):
        p.setPen(_RoundPen(QColor("#ffd60a"), rad * 0.16))
        for i in range(8):
            a = math.radians(i * 45)
            p.drawLine(QPointF(cx + math.cos(a) * rad * 1.35, cy + math.sin(a) * rad * 1.35),
                       QPointF(cx + math.cos(a) * rad * 1.75, cy + math.sin(a) * rad * 1.75))
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor("#ffd60a"))
        p.drawEllipse(QPointF(cx, cy), rad, rad)

    def moon(cx, cy, rad):
        path = QPainterPath()
        path.addEllipse(QPointF(cx, cy), rad, rad)
        cut = QPainterPath()
        cut.addEllipse(QPointF(cx + rad * 0.55, cy - rad * 0.3), rad * 0.9, rad * 0.9)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor("#f2d98c"))
        p.drawPath(path.subtracted(cut))

    def cloud(cx, cy, w, color="#e5e5ea"):
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor(color))
        h = w * 0.5
        p.drawRoundedRect(QRectF(cx - w / 2, cy - h * 0.2, w, h * 0.7), h * 0.35, h * 0.35)
        p.drawEllipse(QPointF(cx - w * 0.12, cy - h * 0.2), h * 0.42, h * 0.42)
        p.drawEllipse(QPointF(cx + w * 0.16, cy - h * 0.05), h * 0.3, h * 0.3)

    if kind == "clear":
        (sun if is_day else moon)(c.x(), c.y(), s * 0.26)
    elif kind == "partly":
        (sun if is_day else moon)(c.x() + s * 0.14, c.y() - s * 0.14, s * 0.2)
        cloud(c.x() - s * 0.05, c.y() + s * 0.08, s * 0.8)
    elif kind == "cloud":
        cloud(c.x(), c.y(), s * 0.85, "#c7c7cc")
    elif kind == "fog":
        p.setPen(_RoundPen(QColor("#aeaeb2"), s * 0.07))
        for i, k in enumerate((-0.2, 0.0, 0.2)):
            p.drawLine(QPointF(c.x() - s * (0.34 - i * 0.04), c.y() + k * s), QPointF(c.x() + s * (0.34 - i * 0.04), c.y() + k * s))
    else:
        cloud(c.x(), c.y() - s * 0.12, s * 0.85, "#8e8e93" if kind == "thunder" else "#c7c7cc")
        if kind == "rain":
            p.setPen(_RoundPen(QColor("#64d2ff"), s * 0.06))
            for dx in (-0.22, 0.0, 0.22):
                p.drawLine(QPointF(c.x() + dx * s, c.y() + s * 0.22), QPointF(c.x() + dx * s - s * 0.06, c.y() + s * 0.36))
        elif kind == "snow":
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(QColor("#ffffff"))
            for dx in (-0.2, 0.0, 0.2):
                p.drawEllipse(QPointF(c.x() + dx * s, c.y() + s * 0.3), s * 0.04, s * 0.04)
        else:  # thunder
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(QColor("#ffd60a"))
            p.drawPolygon([QPointF(c.x() + s * 0.02, c.y() + s * 0.12), QPointF(c.x() - s * 0.1, c.y() + s * 0.34),
                           QPointF(c.x() + s * 0.0, c.y() + s * 0.32), QPointF(c.x() - s * 0.04, c.y() + s * 0.46),
                           QPointF(c.x() + s * 0.12, c.y() + s * 0.24), QPointF(c.x() + s * 0.02, c.y() + s * 0.26)])
    p.restore()


class IdleCover(QWidget):
    dismissed = Signal()          # 用户轻点退出
    pages_changed = Signal(int, int)  # (左页, 右页)，用于记住停留的页面
    brightness_opened = Signal()      # 亮度滑块打开：需要读当前亮度（用 set_level 回填）
    brightness_changed = Signal(int)  # 拖动中的新亮度
    brightness_released = Signal(int)  # 松手时的亮度
    brightness_closed = Signal()

    def __init__(self, parent):
        super().__init__(parent)
        self.left = self.right = 0
        self.now = datetime.now          # 测试时可替换
        self.battery = battery           # 同上
        self.weather = None              # app.touch.weather.Weather
        self.weather_note = ""           # 取不到天气时显示的说明（如「正在获取天气…」）
        self.show_outdoor = True
        self.place = ""
        self.indoor = None               # app.touch.indoor.Indoor
        self._press: QPointF | None = None
        self._last = None
        self._timer = QTimer(self, interval=1000)
        self._timer.timeout.connect(self._tick)
        self.slider_open = False
        self.level = None                # None 读取中 / False 不支持 / 1–100
        self._dragging = False
        self._slider_timer = QTimer(self, singleShot=True, interval=_SLIDER_HIDE_MS)
        self._slider_timer.timeout.connect(self.close_slider)
        self.setAttribute(Qt.WidgetAttribute.WA_OpaquePaintEvent)
        self.setCursor(Qt.CursorShape.BlankCursor)
        self.hide()

    # ---------- 显示 / 数据 ----------

    def start(self) -> None:
        self.setGeometry(self.parentWidget().rect())
        self._last = None
        self.show()
        self.raise_()
        self._timer.start()

    def stop(self) -> None:
        self.close_slider()
        self._timer.stop()
        self.hide()

    def set_data(self, **kw) -> None:
        """更新天气 / 室内 / 地名等数据并重绘右半屏。"""
        for k, v in kw.items():
            setattr(self, k, v)
        self.update(self._panes()[1].toAlignedRect())

    def _tick(self) -> None:
        n = self.now()
        left, right = self._panes()
        if LEFT_PAGES[self.left] in ("square", "round"):
            self.update(left.toAlignedRect())      # 秒针每秒都动
        key = (n.day, n.hour, n.minute)
        if key != self._last:
            self._last = key
            self.update()                          # 每分钟整体刷新一次

    def _panes(self) -> tuple[QRectF, QRectF]:
        w, h = self.width(), self.height()
        pad = min(w, h) * 0.04
        if w >= h:
            half = w / 2
            return (QRectF(pad, pad, half - pad * 1.5, h - 2 * pad),
                    QRectF(half + pad * 0.5, pad, half - pad * 1.5, h - 2 * pad))
        half = h / 2
        return (QRectF(pad, pad, w - 2 * pad, half - pad * 1.5),
                QRectF(pad, half + pad * 0.5, w - 2 * pad, half - pad * 1.5))

    def resizeEvent(self, e) -> None:
        self.update()

    # ---------- 亮度滑块 ----------

    def _pad(self) -> float:
        return min(self.width(), self.height()) * 0.04

    def sun_center(self) -> QPointF:
        pad = self._pad()
        battery_w = pad * 3.2 if self.battery() is not None else 0     # 给电量留出固定宽度
        return QPointF(self.width() - pad * 1.4 - battery_w, pad * 0.55)

    def slider_rect(self) -> QRectF:
        pad = self._pad()
        w = min(self.width() - 2 * pad, pad * 13)
        return QRectF(self.width() - pad - w, pad * 1.5, w, pad * 2)

    def _track(self) -> QRectF:
        r, pad = self.slider_rect(), self._pad()
        return QRectF(r.left() + pad * 0.8, r.center().y() - pad * 0.15, r.width() - pad * 4.2, pad * 0.3)

    def _update_slider(self) -> None:
        # 只重绘滑块圆角以内的部分：这块完全不透明，不用连带重画下面的半屏内容
        self.update(self.slider_rect().adjusted(self._pad() * 0.6, 1, -self._pad() * 0.6, -1).toAlignedRect())

    def open_slider(self) -> None:
        self.slider_open, self.level = True, None
        self._slider_timer.start()
        self.update(self.slider_rect().toAlignedRect())
        self.brightness_opened.emit()

    def close_slider(self) -> None:
        if not self.slider_open:
            return
        self.slider_open = self._dragging = False
        self._slider_timer.stop()
        self.update()
        self.brightness_closed.emit()

    def set_level(self, level) -> None:
        """回填当前亮度（False = 不支持）；用户已经拖过就不覆盖。"""
        if self.slider_open and self.level is None:
            self.level = level
            self._update_slider()

    def _drag_to(self, x: float) -> None:
        if self.level is False:
            return
        t = self._track()
        level = max(_LEVEL_MIN, min(100, round((x - t.left()) / t.width() * 100)))
        if level != self.level:
            self.level = level
            self._update_slider()
            self.brightness_changed.emit(level)

    # ---------- 手势 ----------

    def mousePressEvent(self, e) -> None:
        at = self._press = e.position()
        d = at - self.sun_center()
        on_sun = max(abs(d.x()), abs(d.y())) <= self._pad() * 1.1     # 点按区域比图标大
        if self.slider_open:
            self._press = None
            if self.slider_rect().contains(at):
                self._dragging = True
                self._slider_timer.stop()
                self._drag_to(at.x())
            else:
                self.close_slider()       # 点别处只收起滑块，不退出待机
        elif on_sun:
            self._press = None
            self.open_slider()

    def mouseMoveEvent(self, e) -> None:
        if self._dragging:
            self._drag_to(e.position().x())

    def mouseReleaseEvent(self, e) -> None:
        if self._dragging:
            self._dragging = False
            self._slider_timer.start()
            if self.level:
                self.brightness_released.emit(self.level)
            return
        if self._press is None:
            return
        p0, self._press = self._press, None
        d = e.position() - p0
        if abs(d.y()) > _SWIPE_MIN and abs(d.y()) > abs(d.x()) * 1.2:
            self._flip(p0, 1 if d.y() < 0 else -1)           # 上滑 = 下一页
        elif d.manhattanLength() < _TAP_MAX:
            self.dismissed.emit()

    def _flip(self, at: QPointF, step: int) -> None:
        left, right = self._panes()
        if self.width() >= self.height():
            in_left = at.x() < self.width() / 2
        else:
            in_left = at.y() < self.height() / 2
        m = self._pad()                                    # 连同半屏外的页码圆点一起重绘
        if in_left:
            self.left = (self.left + step) % len(LEFT_PAGES)
            self.update(left.adjusted(-m, -m, m, m).toAlignedRect())
        else:
            self.right = (self.right + step) % len(RIGHT_PAGES)
            self.update(right.adjusted(-m, -m, m, m).toAlignedRect())
        self.pages_changed.emit(self.left, self.right)

    # ---------- 绘制 ----------

    def paintEvent(self, e) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        p.fillRect(e.rect(), QColor("#000000"))
        if self.slider_open and self.slider_rect().adjusted(self._pad() * 0.5, 0, -self._pad() * 0.5, 0).contains(QRectF(e.rect())):
            self._draw_slider(p)          # 拖动时的局部重绘：只画滑块
            return
        n = self.now()
        left, right = self._panes()
        for rect, page, pages, idx in ((left, LEFT_PAGES[self.left], LEFT_PAGES, self.left),
                                       (right, RIGHT_PAGES[self.right], RIGHT_PAGES, self.right)):
            if not rect.adjusted(-12, -12, 12, 12).intersects(QRectF(e.rect())):
                continue
            getattr(self, "_draw_" + page)(p, rect, n)
            self._dots(p, rect, len(pages), idx)
        if e.rect().top() < left.top():
            self._draw_battery(p, right)
            self._draw_sun(p, self.sun_center(), self._pad() * 0.17, DIM)
        if self.slider_open:
            self._draw_slider(p)

    def _draw_sun(self, p: QPainter, c: QPointF, rad: float, color) -> None:
        p.setPen(_RoundPen(color, rad * 0.35))
        for i in range(8):
            dx, dy = math.cos(math.radians(i * 45)), math.sin(math.radians(i * 45))
            p.drawLine(QPointF(c.x() + dx * rad * 1.5, c.y() + dy * rad * 1.5),
                       QPointF(c.x() + dx * rad * 1.95, c.y() + dy * rad * 1.95))
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor(color))
        p.drawEllipse(c, rad, rad)

    def _draw_slider(self, p: QPainter) -> None:
        r, t, pad = self.slider_rect(), self._track(), self._pad()
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor("#1c1c1e"))
        p.drawRoundedRect(r, pad * 0.6, pad * 0.6)
        if self.level is False:
            _ink_text(p, r, tr("亮度不可调"), pad * 0.65, DIM)
            return
        p.setBrush(QColor("#48484a"))
        p.drawRoundedRect(t, t.height() / 2, t.height() / 2)
        if self.level:
            x = t.left() + t.width() * self.level / 100
            p.setBrush(WHITE)
            p.drawRoundedRect(QRectF(t.left(), t.top(), x - t.left(), t.height()), t.height() / 2, t.height() / 2)
            p.drawEllipse(QPointF(x, t.center().y()), pad * 0.45, pad * 0.45)
        _ink_text(p, QRectF(t.right() + pad * 0.6, r.top(), r.right() - t.right() - pad * 1.3, r.height()),
                  f"{self.level}%" if self.level else "…", pad * 0.65, WHITE, "r")

    def _draw_battery(self, p: QPainter, right: QRectF) -> None:
        """右上角的电量：百分比 + 电池图标。画在半屏上方的留白里，不影响内容排版。"""
        state = self.battery()
        if state is None:
            return
        percent, plugged = state
        pad = self._pad()
        h = pad * 0.46                                      # 图标高度
        x1, cy = self.width() - pad, pad * 0.55
        body = QRectF(x1 - h * 2.1, cy - h / 2, h * 1.9, h)
        color = GREEN if plugged else RED if percent <= 20 else WHITE
        p.setPen(QPen(DIM, max(1.0, h * 0.1)))
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.drawRoundedRect(body, h * 0.25, h * 0.25)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(DIM)
        p.drawRoundedRect(QRectF(body.right() + h * 0.08, cy - h * 0.18, h * 0.14, h * 0.36), h * 0.07, h * 0.07)
        inner = body.adjusted(h * 0.18, h * 0.18, -h * 0.18, -h * 0.18)
        p.setBrush(color)
        p.drawRect(QRectF(inner.left(), inner.top(), inner.width() * percent / 100, inner.height()))
        _ink_text(p, QRectF(right.left(), cy - h, body.left() - h * 0.4 - right.left(), h * 2),
                  f"{percent}%", pad * 0.65, WHITE, "r")

    def _dots(self, p: QPainter, r: QRectF, n: int, cur: int) -> None:
        """每个半屏外侧留白里的小圆点：当前页亮，其余暗；横屏竖排，竖屏横排。画在半屏之外，不压住内容。"""
        horizontal = self.width() < self.height()
        step = min(r.width(), r.height()) * 0.04
        rad = step * 0.28
        p.setPen(Qt.PenStyle.NoPen)
        for i in range(n):
            off = (i - (n - 1) / 2) * step
            c = QPointF(r.center().x() + off, r.bottom() + 4) if horizontal else QPointF(r.right() + self._pad() * 0.5, r.center().y() + off)
            p.setBrush(WHITE if i == cur else QColor("#48484a"))
            p.drawEllipse(c, rad, rad)

    # ---- 左半屏 ----

    def _stack(self, p, r: QRectF, rows: list, block: bool = False) -> None:
        """把若干行（墨迹高度, 绘制函数[, 宽度]）整块垂直居中地排在半屏里。

        行高就是字形墨迹的实际高度，所以「内容块的中线」就是肉眼看到的中线；
        左右两半屏的矩形上下边相同，每页的内容块中线都落在同一条水平线上。
        绘制函数接收这一行的矩形，为 None 表示留白。

        block=True（竖屏时的右侧页面）：先取最宽一行的宽度作为整块的宽度，把这个块水平居中放置，
        块里每一行仍然靠左对齐；block=False 时每行占满半屏宽度、由各行自己决定对齐。
        """
        widths = [row[2] for row in rows if len(row) > 2]
        bw = max(widths) if block and widths else None
        # 整块居中，但左边界不越过半屏左边（某行比半屏还宽时宁可靠左，也不要把窄行推到屏幕外面去）
        left = max(r.left(), r.center().x() - bw / 2) if bw else r.left()
        y = r.center().y() - sum(row[0] for row in rows) / 2
        for row in rows:
            h, draw = row[0], row[1]
            if draw is not None:
                draw(QRectF(left, y, bw or r.width(), h))
            y += h

    def _portrait(self) -> bool:
        return self.width() < self.height()

    def _row(self, p, s: str, px: float, color=WHITE, align: str = "l", bold: bool = True) -> tuple:
        w = QFontMetricsF(_font(px, bold)).horizontalAdvance(s)
        return (_ink_h(s, px, bold), lambda rc: _ink_text(p, rc, s, px, color, align, bold), w)

    def _row2(self, p, a: str, b: str, px: float, ca, cb) -> tuple:
        """一行里两段不同颜色的文字（如「12月1日  周二」），整行水平居中、共用同一条基线。"""
        fm = QFontMetricsF(_font(px))
        wa, wb = fm.horizontalAdvance(a + "  "), fm.horizontalAdvance(b)
        tb = fm.tightBoundingRect(a + b)

        def draw(rc):
            base = rc.center().y() - tb.center().y()
            x = rc.center().x() - (wa + wb) / 2
            p.setFont(_font(px))
            p.setPen(ca)
            p.drawText(QPointF(x, base), a)
            p.setPen(cb)
            p.drawText(QPointF(x + wa, base), b)

        return (tb.height(), draw, wa + wb)

    def _draw_time(self, p, r, n) -> None:
        u = min(r.width(), r.height())
        px = min(r.height() * 0.4, r.width() * 0.3)
        date = f"{n.month}月{n.day}日" if i18n.lang == "zh" else f"{_MONTH_EN[n.month - 1]} {n.day}"
        rows = [self._row(p, n.strftime("%H:%M"), px, WHITE, "c"), (u * 0.07, None),
                self._row2(p, date, weekday_text(n), u * 0.085, DIM, RED)]
        lt = lunar_label(n)
        if lt:
            rows += [(u * 0.05, None), self._row(p, lt, u * 0.075, DIM, "c", False)]
        self._stack(p, r, rows)

    def _draw_date(self, p, r, n) -> None:
        u = min(r.width(), r.height())
        big = u * 0.62
        num, lt = str(n.day), lunar_label(n)
        nw = QFontMetricsF(_font(big)).horizontalAdvance(num)
        col_w = big * 0.17 if lt else 0
        num_h = _ink_h(num, big)

        def number(rc):
            x0 = rc.center().x() - (nw + col_w * 1.4) / 2
            _ink_text(p, QRectF(x0, rc.top(), nw, rc.height()), num, big, WHITE, "l")
            step = rc.height() / max(1, len(lt))                    # 竖排农历，与数字墨迹等高、逐字居中
            for i, ch in enumerate(lt):
                _ink_text(p, QRectF(x0 + nw + col_w * 0.3, rc.top() + i * step, col_w, step), ch, big * 0.17)

        self._stack(p, r, [self._row2(p, weekday_text(n), month_text(n), u * 0.13, RED, DIM), (u * 0.06, None), (num_h, number)])

    def _draw_analog(self, p, r, n, square: bool) -> None:
        R = min(r.width(), r.height()) * 0.47
        c = r.center()
        p.save()
        p.translate(c)
        # 刻度
        for i in range(60):
            a = math.radians(i * 6)
            sx, sy = math.sin(a), -math.cos(a)
            k = R / max(abs(sx), abs(sy)) if square else R
            major = i % 5 == 0
            inner = k - R * (0.12 if major else 0.06)
            p.setPen(_RoundPen(WHITE if major else QColor("#636366"), R * (0.022 if major else 0.016)))
            p.drawLine(QPointF(sx * inner, sy * inner), QPointF(sx * k, sy * k))
        # 数字
        nums = (12, 3, 6, 9) if square else range(1, 13)
        for h in nums:
            a = math.radians(h * 30)
            rad = R * (0.62 if square else 0.72)
            _text(p, QRectF(math.sin(a) * rad - R * 0.15, -math.cos(a) * rad - R * 0.12, R * 0.3, R * 0.24), str(h), R * 0.2)
        hh, mm, ss = n.hour % 12, n.minute, n.second

        def hand(angle, length, width, color, tail=0.0):
            p.save()
            p.rotate(angle)
            p.setPen(_RoundPen(color, width))
            p.drawLine(QPointF(0, R * tail), QPointF(0, -R * length))
            p.restore()

        hand((hh + mm / 60) * 30, 0.5, R * 0.065, QColor("#f2f2f7"), 0.1)
        hand((mm + ss / 60) * 6, 0.78, R * 0.05, QColor("#f2f2f7"), 0.1)
        hand(ss * 6, 0.86, R * 0.014, ORANGE, 0.16)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(ORANGE)
        p.drawEllipse(QPointF(0, 0), R * 0.04, R * 0.04)
        p.setBrush(QColor("#000000"))
        p.drawEllipse(QPointF(0, 0), R * 0.015, R * 0.015)
        p.restore()

    def _draw_square(self, p, r, n) -> None:
        self._draw_analog(p, r, n, True)

    def _draw_round(self, p, r, n) -> None:
        self._draw_analog(p, r, n, False)

    # ---- 右半屏 ----

    def _draw_outdoor(self, p, r, n) -> None:
        u = min(r.width(), r.height())
        w = self.weather
        if not self.show_outdoor or w is None or w.temp is None:
            note = self.weather_note or (tr("天气不可用") if self.show_outdoor else tr("已关闭室外天气"))
            self._stack(p, r, [self._row(p, note, u * 0.07, DIM, "c")])
            return
        kind, desc = wmo(w.code, i18n.lang)
        hl = f"{tr('最高')} {_fmt_temp(w.high)}   {tr('最低')} {_fmt_temp(w.low)}"
        icon = u * 0.13
        rows = [self._row(p, self.place or tr("室外"), u * 0.1), (u * 0.04, None),
                self._row(p, _fmt_temp(w.temp), u * 0.38), (u * 0.04, None),
                (icon, lambda rc: draw_weather_icon(p, QRectF(rc.left(), rc.top(), icon, icon), kind, w.is_day), icon),
                (u * 0.025, None), self._row(p, desc, u * 0.075), (u * 0.03, None), self._row(p, hl, u * 0.065, DIM)]
        if w.pm25 is not None:
            rows += [(u * 0.03, None), self._aqi_row(p, w.pm25, u * 0.065)]
        self._stack(p, r, rows, block=self._portrait())

    def _draw_indoor(self, p, r, n) -> None:
        u = min(r.width(), r.height())
        d = self.indoor
        title = self._row(p, tr("室内"), u * 0.1)
        if d is None or d.empty:
            msg = self._row(p, tr("未找到室内传感器") if d is not None else tr("正在读取…"), u * 0.07, DIM)
            self._stack(p, r, [title, (u * 0.05, None), msg], block=self._portrait())
            return
        rows = [title, (u * 0.04, None), self._row(p, f"{d.temp:.1f}°" if d.temp is not None else "--", u * 0.38), (u * 0.04, None)]
        if d.humidity is not None:
            rows += [self._row(p, f"{tr('湿度')} {round(d.humidity)}%", u * 0.075), (u * 0.03, None)]
        if d.pm25 is not None:
            rows += [self._aqi_row(p, d.pm25, u * 0.075), (u * 0.02, None),
                     self._row(p, f"PM2.5 {round(d.pm25)} µg/m³", u * 0.065, DIM)]
        self._stack(p, r, rows, block=self._portrait())

    def _aqi_row(self, p, pm25: float, px: float) -> tuple:
        """彩色圆点 + 「AQI 59  良」，靠左排列。"""
        aqi = cn_aqi(pm25)
        text = f"AQI {aqi}  {aqi_level(aqi, i18n.lang)}"
        lead = px * 0.8                                   # 圆点占的宽度

        def draw(rc):
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(QColor(aqi_color(aqi)))
            p.drawEllipse(QPointF(rc.left() + px * 0.3, rc.center().y()), px * 0.28, px * 0.28)
            _ink_text(p, QRectF(rc.left() + lead, rc.top(), rc.width(), rc.height()), text, px, WHITE, "l")

        return (_ink_h(text, px), draw, lead + QFontMetricsF(_font(px)).horizontalAdvance(text))

    def _draw_calendar(self, p, r, n) -> None:
        u = min(r.width(), r.height())
        head_h = u * 0.13
        weeks = calendar.Calendar(firstweekday=6).monthdayscalendar(n.year, n.month)   # 周日在前
        row_h = min(u * 0.14, (r.height() - head_h * 1.3) / 7)
        total = head_h * 1.3 + (1 + len(weeks)) * row_h        # 月份有 5 或 6 周，整块按实际行数居中
        y0 = r.center().y() - total / 2
        mon = month_text(n)
        mw = QFontMetricsF(_font(head_h * 0.8)).horizontalAdvance(mon)
        _text(p, QRectF(r.left(), y0, mw, head_h), mon, head_h * 0.8, RED, Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
        lt = lunar_label(n)
        if lt:
            p.setPen(_RoundPen("#3a3a3c", 2))
            p.drawLine(QPointF(r.left() + mw + head_h * 0.3, y0 + head_h * 0.2), QPointF(r.left() + mw + head_h * 0.3, y0 + head_h * 0.8))
            _text(p, QRectF(r.left() + mw + head_h * 0.6, y0, r.width(), head_h), lt, head_h * 0.8, DIM, Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
        top = y0 + head_h * 1.3
        col_w = r.width() / 7
        names = "日一二三四五六" if i18n.lang == "zh" else ("S", "M", "T", "W", "T", "F", "S")
        for c, name in enumerate(names):
            _text(p, QRectF(r.left() + c * col_w, top, col_w, row_h), name, row_h * 0.45, DIM)
        for ri, week in enumerate(weeks):
            for c, day in enumerate(week):
                if not day:
                    continue
                cell = QRectF(r.left() + c * col_w, top + (ri + 1) * row_h, col_w, row_h)
                weekend = c in (0, 6)
                if day == n.day:
                    p.setPen(Qt.PenStyle.NoPen)
                    p.setBrush(RED)
                    rad = min(col_w, row_h) * 0.46
                    p.drawEllipse(cell.center(), rad, rad)
                _text(p, cell, str(day), row_h * 0.5, WHITE if day == n.day else (DIM if weekend else WHITE))
