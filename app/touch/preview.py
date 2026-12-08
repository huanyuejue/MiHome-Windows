# SPDX-License-Identifier: GPL-3.0-or-later
# MiHome-Windows: 米家设备的 Windows 桌面控制端
# Copyright (C) 2026 MiHome-Windows contributors
"""大卡片里的摄像机小画面：点了播放才连接，只看画面（标清、无声音），同时只放一台。

卡片滚出屏幕、切换页面、改小卡片或摄像机被关掉时自动停止。
"""

import queue

from PySide6.QtCore import QObject, QRectF, QTimer

from app.touch.cards import CameraPreview, preview_area
from app.touch.i18n import tr
from app.touch.stream import SD, CameraStream

_POLL_MS = 30


class PreviewPlayer(QObject):
    def __init__(self, parent, svc, grid, cp):
        super().__init__(parent)
        self._svc, self._grid, self._cp = svc, grid, cp
        self.stream = None
        self._timer = QTimer(self, interval=_POLL_MS)
        self._timer.timeout.connect(self.poll)

    def start(self, did: str) -> None:
        self.stop()
        i = self._index(did)
        if i is None:
            return
        r = self._grid._card_rect(i)
        area, dpr = preview_area(r.width(), r.height()), self._grid.devicePixelRatioF()
        self.stream = CameraStream(self._svc, did, SD)
        self.stream.target = (int(area.width() * dpr), int(area.height() * dpr))
        self._cp.preview = CameraPreview(did, note=tr("正在连接摄像机…"), active=True)
        self._grid.invalidate(did)
        self.stream.start()
        self._timer.start()

    def stop(self) -> None:
        """停止并让卡片回到「播放」状态。"""
        self._halt()
        old, self._cp.preview = self._cp.preview, None
        if old is not None:
            self._grid.invalidate(old.did)

    def motor(self, direction: str) -> None:
        if self.stream is not None:
            self.stream.motor(direction)

    def _halt(self) -> None:
        self._timer.stop()
        view = self._cp.preview
        if view is not None and view.image is not None:    # 记下最后一帧作模糊底图
            self._cp.set_cover(view.did, view.image)
        if self.stream is not None:
            self.stream.stop()
            self.stream = None

    def _index(self, did: str):
        return next((i for i, d in enumerate(self._grid.items) if d.did == did), None)

    def _on_screen(self, did: str) -> bool:
        i = self._index(did)
        return (i is not None and self._grid.isVisible() and self._grid.items[i].online
                and self._cp.sizes.get(did) == "large" and self._cp.power.get(did) is not False
                and self._grid._card_rect(i).intersects(QRectF(self._grid.rect())))

    def poll(self) -> None:
        view, stream = self._cp.preview, self.stream
        if stream is None or view is None or not self._on_screen(view.did):
            self.stop()
            return
        image = stream.take_frame()
        if image is not None:
            view.image, view.note = image, ""
            i = self._index(view.did)
            r = self._grid._card_rect(i)
            # 只重绘画面那一块，卡片其余部分不用每帧重画
            self._grid.update(preview_area(r.width(), r.height()).translated(r.topLeft()).toAlignedRect())
        while True:
            try:
                kind, value = stream.events.get_nowait()
            except queue.Empty:
                return
            if kind == "error":            # 留着原因，按钮变回「播放」可重试
                self._halt()
                view.active, view.image, view.note = False, None, value
                self._grid.invalidate(view.did)
                return
