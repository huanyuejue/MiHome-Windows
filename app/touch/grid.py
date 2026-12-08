# SPDX-License-Identifier: GPL-3.0-or-later
# MiHome-Windows: 米家设备的 Windows 桌面控制端
# Copyright (C) 2026 MiHome-Windows contributors
"""卡片网格：自带触摸滚动（含惯性）、轻点、长按拖动排序、卡片内滑块，支持跨行跨列的大卡片。

为低配平板而写，滚动成本压到最低：
- 每张卡片预渲染成不透明位图缓存，滚动时只做位图拷贝，不再逐帧画圆角和文字；
- 滚动用 QWidget.scroll 平移已有像素，只重绘新露出的一条；
- 手势自己处理（不用 QScroller），轻点 / 滚动 / 长按 / 拖滑块的判定都在这里。

大卡片：span_of(item) 返回 (占几列, 占几行)，布局时从头找第一个放得下的位置，
所以窄卡片会自动补进大卡片留下的空位。
"""

import time

from PySide6.QtCore import QPointF, QRectF, QSize, Qt, QTimer, Signal
from PySide6.QtGui import QColor, QPainter, QPixmap
from PySide6.QtWidgets import QScroller, QScrollerProperties, QWidget

from app.touch.cards import CARD_H, CARD_MIN_W

_MOVE_THRESHOLD = 10      # 超过则判定为滚动
_LONG_PRESS_MS = 450
_FRICTION = 0.94          # 每 16ms 的速度衰减
_MIN_VELOCITY = 40.0      # px/s，低于则停止
_EDGE = 60                # 拖动时靠近上下边缘自动滚动的范围
_EDGE_SPEED = 700.0
_REPEAT_MS = 350          # 按住可连发的按钮时，重复轻点的间隔
_SWAP_DISTANCE = 24       # 拖动换位后，手指再移动这么远才允许下一次换位（防止大小卡片间来回抖动）


def touch_scroll(viewport) -> None:
    """给普通滚动区（房间标签条、详情面板）开启手指滚动；卡片网格自带手势不用它。"""
    QScroller.grabGesture(viewport, QScroller.ScrollerGestureType.TouchGesture)
    sc = QScroller.scroller(viewport)
    props = sc.scrollerProperties()
    props.setScrollMetric(QScrollerProperties.ScrollMetric.DragStartDistance, 0.002)
    props.setScrollMetric(QScrollerProperties.ScrollMetric.MousePressEventDelay, 0.0)
    sc.setScrollerProperties(props)


class CardGrid(QWidget):
    tapped = Signal(int, QPointF)            # 卡片序号、点击位置（卡片局部坐标）
    reordered = Signal(list)                 # 拖动排序完成后的新 key 顺序
    slider_changed = Signal(int, object, float, bool)  # 卡片序号、滑块描述、0..1 比例、是否松手

    def __init__(self, key_of, draw, live, reorderable: bool = True,
                 span_of=None, slider_at=None, hold_at=None, parent=None):
        """key_of(item)->稳定 key；draw(painter, rect, item, pressed)；
        live(item)->该卡片是否带动画（转圈/拖滑块），带动画的不走缓存；
        span_of(item)->(列数, 行数)；slider_at(index, 卡片局部坐标)->(滑块描述, 轨道矩形) 或 None；
        hold_at(index, 卡片局部坐标)->bool：该处按住时连续发轻点，而不是拖动卡片。"""
        super().__init__(parent)
        self._key_of, self._draw, self._live = key_of, draw, live
        self._span_of = span_of or (lambda item: (1, 1))
        self._slider_at = slider_at
        self._hold_at = hold_at
        self._repeat = QTimer(self, interval=_REPEAT_MS)
        self._repeat.timeout.connect(self._on_repeat)
        self._reorderable = reorderable
        self.bg = QColor("#000000")
        self.items: list = []
        self._pos: list[tuple[int, int, int, int]] = []   # 每张卡片的 (行, 列, 占行, 占列)
        self._cache: dict = {}
        self._off = 0.0
        self._cols, self._cw, self._x0 = 2, CARD_MIN_W, 0
        # 手势状态
        self._state = "idle"        # idle / pending / scroll / drag / slider / repeat
        self._press_pos = QPointF()
        self._press_off = 0.0
        self._pressed = -1
        self._samples: list[tuple[float, float]] = []
        self._vel = 0.0
        self._drag_i = -1
        self._drag_pos = QPointF()
        self._drag_grab = QPointF()
        self._drag_start_keys: list = []
        self._swap_pos = QPointF()
        self._slider = None         # (序号, 描述, 轨道矩形)
        self._last_tick = 0.0
        self._long = QTimer(self, singleShot=True, interval=_LONG_PRESS_MS)
        self._long.timeout.connect(self._begin_drag)
        self._tick = QTimer(self, interval=16)
        self._tick.setTimerType(Qt.TimerType.PreciseTimer)
        self._tick.timeout.connect(self._on_tick)
        self.setAttribute(Qt.WidgetAttribute.WA_OpaquePaintEvent)

    # ---------- 数据与布局 ----------

    @property
    def cell_w(self) -> float:
        return self._cw

    def set_items(self, items: list) -> None:
        self.items = list(items)
        self._layout()
        self._set_offset(self._off)
        self.update()

    def set_bg(self, color: str) -> None:
        self.bg = QColor(color)
        self.invalidate()

    def invalidate(self, key=None) -> None:
        """卡片内容变化后调用：key 为 None 清全部缓存，否则只清该卡片并重绘它。"""
        if key is None:
            self._cache.clear()
            self.update()
            return
        self._cache = {k: v for k, v in self._cache.items() if k[0] != key}
        self.update_key(key)

    def update_key(self, key) -> None:
        for i, it in enumerate(self.items):
            if self._key_of(it) == key:
                self.update(self._card_rect(i).toAlignedRect())
                return

    def _relayout(self) -> None:
        w = self.width()
        self._cols = max(2, w // CARD_MIN_W)
        self._cw = w // self._cols
        self._x0 = (w - self._cw * self._cols) // 2
        self._cache.clear()
        self._layout()

    def _layout(self) -> None:
        """紧凑排布：每张卡片放到从头数第一个放得下的位置。"""
        cols, occ, pos = self._cols, [], []

        def free(r, c, rs, cs):
            return all(not (rr < len(occ) and occ[rr][cc])
                       for rr in range(r, r + rs) for cc in range(c, c + cs))

        for it in self.items:
            cs, rs = self._span_of(it)
            cs = min(cs, cols)
            r = 0
            while True:
                c = next((c for c in range(cols - cs + 1) if free(r, c, rs, cs)), None)
                if c is not None:
                    break
                r += 1
            while len(occ) < r + rs:
                occ.append([False] * cols)
            for rr in range(r, r + rs):
                for cc in range(c, c + cs):
                    occ[rr][cc] = True
            pos.append((r, c, rs, cs))
        self._pos = pos

    def _max_off(self) -> float:
        rows = max((r + rs for r, _c, rs, _cs in self._pos), default=0)
        return max(0.0, rows * CARD_H - self.height())

    def _card_rect(self, i: int) -> QRectF:
        r, c, rs, cs = self._pos[i]
        return QRectF(self._x0 + c * self._cw, r * CARD_H - round(self._off), cs * self._cw, rs * CARD_H)

    def index_at(self, pos: QPointF) -> int:
        for i in range(len(self._pos)):
            if self._card_rect(i).contains(pos):
                return i
        return -1

    def resizeEvent(self, e) -> None:
        self._relayout()
        self._set_offset(self._off)

    # ---------- 绘制 ----------

    def _pixmap(self, i: int, item, w: int, h: int) -> QPixmap:
        k = (self._key_of(item), w, h)
        pix = self._cache.get(k)
        if pix is None:
            dpr = self.devicePixelRatioF()
            pix = QPixmap(int(w * dpr), int(h * dpr))
            pix.setDevicePixelRatio(dpr)
            pix.fill(self.bg)
            p = QPainter(pix)
            self._draw(p, QRectF(0, 0, w, h), item, False)
            p.end()
            self._cache[k] = pix
        return pix

    def paintEvent(self, e) -> None:
        p = QPainter(self)
        rect = e.rect()
        p.fillRect(rect, self.bg)
        off, top, bottom = round(self._off), rect.top(), rect.bottom()
        for i, item in enumerate(self.items):
            if i == self._drag_i:
                continue  # 被拖动的卡片留空位，影子单独画
            r, _c, rs, _cs = self._pos[i]
            y = r * CARD_H - off  # 先用整数判断可见性，屏幕外的卡片不构造矩形（Atom 上 Python 开销不小）
            if y + rs * CARD_H < top or y > bottom:
                continue
            cr = self._card_rect(i)
            w, h = int(cr.width()), int(cr.height())
            if i == self._pressed or self._live(item):
                p.save()
                p.translate(cr.topLeft())
                self._draw(p, QRectF(0, 0, w, h), item, i == self._pressed)
                p.restore()
            else:
                p.drawPixmap(int(cr.x()), int(cr.y()), self._pixmap(i, item, w, h))
        if self._drag_i >= 0:
            cr = self._card_rect(self._drag_i)
            p.setOpacity(0.92)
            p.translate(self._drag_pos - self._drag_grab)
            self._draw(p, QRectF(0, 0, cr.width(), cr.height()), self.items[self._drag_i], True)

    # ---------- 滚动 ----------

    def _set_offset(self, v: float) -> None:
        v = min(max(v, 0.0), self._max_off())
        dy = round(self._off) - round(v)
        self._off = v
        if dy == 0:
            return
        if self._drag_i >= 0:
            self.update()
        else:
            self.scroll(0, dy)  # 平移已有像素，只重绘露出的部分

    def _on_tick(self) -> None:
        now = time.monotonic()
        dt = min(0.05, now - self._last_tick)
        self._last_tick = now
        if self._state == "drag":
            y = self._drag_pos.y()
            v = -_EDGE_SPEED if y < _EDGE else _EDGE_SPEED if y > self.height() - _EDGE else 0.0
            if v:
                self._set_offset(self._off + v * dt)
                self._reorder_to(self._drag_pos)
            return
        self._set_offset(self._off + self._vel * dt)
        self._vel *= _FRICTION ** (dt / 0.016)
        if abs(self._vel) < _MIN_VELOCITY or not 0 < self._off < self._max_off():
            self._vel = 0.0
            self._tick.stop()

    # ---------- 手势 ----------

    def _ratio(self, pos: QPointF) -> float:
        i, _desc, track = self._slider
        x = pos.x() - self._card_rect(i).left()
        return min(max((x - track.left()) / track.width(), 0.0), 1.0)

    def mousePressEvent(self, e) -> None:
        pos = e.position()
        self._tick.stop()
        self._vel = 0.0
        idx = self.index_at(pos)
        if idx >= 0 and self._slider_at is not None:
            hit = self._slider_at(idx, pos - self._card_rect(idx).topLeft())
            if hit:  # 按在卡片内的滑块上：拖滑块，不滚动、不长按
                self._state = "slider"
                self._slider = (idx, hit[0], hit[1])
                self.slider_changed.emit(idx, hit[0], self._ratio(pos), False)
                return
        self._state = "pending"
        self._press_pos, self._press_off = pos, self._off
        self._samples = [(time.monotonic(), pos.y())]
        self._pressed = idx
        self._invalidate_pressed()
        if self._reorderable and self._pressed >= 0:
            self._long.start()

    def mouseMoveEvent(self, e) -> None:
        pos = e.position()
        if self._state == "slider":
            self.slider_changed.emit(self._slider[0], self._slider[1], self._ratio(pos), False)
            return
        if self._state == "pending":
            if abs(pos.y() - self._press_pos.y()) > _MOVE_THRESHOLD or \
                    abs(pos.x() - self._press_pos.x()) > _MOVE_THRESHOLD:
                self._long.stop()
                self._state = "scroll"
                old, self._pressed = self._pressed, -1
                self._invalidate_pressed(old)
        if self._state == "scroll":
            now = time.monotonic()
            self._samples = [s for s in self._samples if now - s[0] < 0.12] + [(now, pos.y())]
            self._set_offset(self._press_off - (pos.y() - self._press_pos.y()))
        elif self._state == "drag":
            self._drag_pos = pos
            self._reorder_to(pos)
            self.update()

    def mouseReleaseEvent(self, e) -> None:
        state, self._state = self._state, "idle"
        self._long.stop()
        self._repeat.stop()
        if state == "slider":
            self.slider_changed.emit(self._slider[0], self._slider[1], self._ratio(e.position()), True)
            self._slider = None
            return
        old, self._pressed = self._pressed, -1
        if state == "repeat":
            self._invalidate_pressed(old)
        elif state == "pending":
            self._invalidate_pressed(old)
            if old >= 0:
                self.tapped.emit(old, e.position() - self._card_rect(old).topLeft())
        elif state == "scroll":
            if len(self._samples) >= 2:
                (t0, y0), (t1, y1) = self._samples[0], self._samples[-1]
                if t1 > t0:
                    self._vel = -(y1 - y0) / (t1 - t0)
            if abs(self._vel) > _MIN_VELOCITY:
                self._last_tick = time.monotonic()
                self._tick.start()
        elif state == "drag":
            self._tick.stop()
            self._drag_i = -1
            self._layout()
            self.update()
            keys = [self._key_of(it) for it in self.items]
            if keys != self._drag_start_keys:
                self.reordered.emit(keys)

    def _invalidate_pressed(self, idx: int | None = None) -> None:
        i = self._pressed if idx is None else idx
        if 0 <= i < len(self.items):
            self.update(self._card_rect(i).toAlignedRect())

    # ---------- 拖动排序 ----------

    def _begin_drag(self) -> None:
        if self._state != "pending" or self._pressed < 0:
            return
        if self._hold_at is not None and self._hold_at(self._pressed, self._press_in_card()):
            self._state = "repeat"
            self._repeat.start()
            self._on_repeat()
            return
        self._state = "drag"
        self._drag_i = self._pressed
        self._pressed = -1
        self._drag_pos = self._swap_pos = self._press_pos
        self._drag_grab = self._press_pos - self._card_rect(self._drag_i).topLeft()
        self._drag_start_keys = [self._key_of(it) for it in self.items]
        self._last_tick = time.monotonic()
        self._tick.start()
        self.update()

    def _press_in_card(self) -> QPointF:
        return self._press_pos - self._card_rect(self._pressed).topLeft()

    def _on_repeat(self) -> None:
        i = self._pressed
        if self._state != "repeat" or not 0 <= i < len(self.items) or not self._hold_at(i, self._press_in_card()):
            self._repeat.stop()      # 按钮没了（比如画面停了）就别再发，免得点到卡片别的地方
            return
        self.tapped.emit(i, self._press_in_card())

    def _reorder_to(self, pos: QPointF) -> None:
        """手指经过别的卡片时，被拖动的卡片实时换到那个位置。"""
        t = self.index_at(pos)
        if t < 0 or t == self._drag_i:
            return
        if (pos - self._swap_pos).manhattanLength() < _SWAP_DISTANCE:
            return
        self.items.insert(t, self.items.pop(self._drag_i))
        self._drag_i = t
        self._swap_pos = pos
        self._layout()
        self.update()

    def sizeHint(self) -> QSize:
        return QSize(CARD_MIN_W * 4, CARD_H * 3)
