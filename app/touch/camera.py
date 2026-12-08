# SPDX-License-Identifier: GPL-3.0-or-later
# MiHome-Windows: 米家设备的 Windows 桌面控制端
# Copyright (C) 2026 MiHome-Windows contributors
"""摄像机画面页：盖住整个窗口，实时画面 + 云台 + 清晰度 + 声音 + 按住说话 + 开关。

离开本页（返回、待机屏出现、退出程序）立即断开，后台不收任何画面和声音。
"""

import os
import queue
import sys

# 这里只用 Qt Multimedia 的扬声器和麦克风；选系统自带后端，打包时就不必带 Qt 那套 FFmpeg
if sys.platform == "win32":
    os.environ.setdefault("QT_MEDIA_BACKEND", "windows")

from PySide6.QtCore import QRectF, Qt, QTimer
from PySide6.QtGui import QColor, QPainter
from PySide6.QtMultimedia import QAudio, QAudioFormat, QAudioSink, QAudioSource, QMediaDevices
from PySide6.QtWidgets import QButtonGroup, QHBoxLayout, QLabel, QPushButton, QVBoxLayout, QWidget

from app.core.jobs import PRIORITY_CONTROL
from app.touch.i18n import tr
from app.touch.stream import AUDIO_RATE, SD, UHD, CameraStream

_POLL_MS = 30
_WAKE_MS = 1500      # 刚打开摄像机后等它醒过来再连接
_ARROWS = {"left": "◀", "right": "▶", "up": "▲", "down": "▼"}

_STYLE = """
QWidget { background: #000; color: #fff; font-family: "Microsoft YaHei UI"; font-size: 16px; }
QLabel#ctitle { font-size: 20px; font-weight: bold; }
QPushButton { background: #2c2c2e; border: none; border-radius: 24px; padding: 0 20px; min-height: 48px; }
QPushButton:pressed { background: #48484a; }
QPushButton:checked { background: #5b8def; }
QPushButton:disabled { color: #636366; }
QPushButton#talk:pressed { background: #ff453a; }
QPushButton#ptz { background: rgba(60,60,64,150); border-radius: 30px; padding: 0; min-width: 60px; max-width: 60px;
    min-height: 60px; max-height: 60px; font-size: 22px; }
QPushButton#ptz:pressed { background: rgba(91,141,239,220); }
"""


def _audio_format() -> QAudioFormat:
    f = QAudioFormat()
    f.setSampleRate(AUDIO_RATE)
    f.setChannelCount(1)
    f.setSampleFormat(QAudioFormat.SampleFormat.Int16)
    return f


class VideoView(QWidget):
    """画面居中按比例显示；没有画面时显示一段说明和一个按钮。云台箭头浮在四边。"""

    def __init__(self):
        super().__init__()
        self.image = None
        self.setAttribute(Qt.WidgetAttribute.WA_OpaquePaintEvent)
        self.note = QLabel(self)
        self.note.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.note.setWordWrap(True)
        self.note.setStyleSheet("background: transparent; color: #aeaeb2;")
        self.action = QPushButton(self)
        self.ptz = {}
        for name, text in _ARROWS.items():
            b = QPushButton(text, self)
            b.setObjectName("ptz")
            b.setAutoRepeat(True)          # 按住连续转动
            b.setAutoRepeatDelay(500)
            b.setAutoRepeatInterval(350)
            self.ptz[name] = b
        self.show_note("")

    def show_note(self, text: str, button: str = "") -> None:
        """说明文字（空字符串表示正在显示画面）。有说明时去掉旧画面和云台箭头。"""
        if text:
            self.image = None
        self.note.setText(text)
        self.note.setVisible(bool(text))
        self.action.setText(button)
        self.action.setVisible(bool(button))
        for b in self.ptz.values():
            b.setVisible(not text)
        self._place()
        self.update()

    def show_image(self, image) -> None:
        if self.note.text():          # 第一帧：收起说明、显示云台箭头
            self.show_note("")
        self.image = image
        self.update()

    def resizeEvent(self, e) -> None:
        self._place()

    def _place(self) -> None:
        w, h = self.width(), self.height()
        self.note.setGeometry(24, h // 2 - 90, max(0, w - 48), 80)
        self.action.adjustSize()
        self.action.move((w - self.action.width()) // 2, h // 2 + 8)
        for name, (x, y) in {"left": (16, (h - 60) // 2), "right": (w - 76, (h - 60) // 2),
                             "up": ((w - 60) // 2, 16), "down": ((w - 60) // 2, h - 76)}.items():
            self.ptz[name].setGeometry(x, y, 60, 60)

    def paintEvent(self, e) -> None:
        p = QPainter(self)
        p.fillRect(self.rect(), QColor("#000000"))
        if self.image is not None:
            s = min(self.width() / self.image.width(), self.height() / self.image.height())
            w, h = self.image.width() * s, self.image.height() * s
            p.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, True)
            p.drawImage(QRectF((self.width() - w) / 2, (self.height() - h) / 2, w, h), self.image)


class CameraScreen(QWidget):
    def __init__(self, parent, svc, jobs):
        super().__init__(parent)
        self._svc, self._jobs = svc, jobs
        self.dev = None
        self.stream = None
        self.power = None             # True / False / None（读不到时照常尝试连接）
        self._token = 0
        self._quality = SD
        self._sink = self._sink_io = None
        self._mic = self._mic_io = None
        self.on_power = lambda did, on: None
        self.on_settings = lambda dev: None
        self.on_last_frame = lambda did, image: None
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self.setStyleSheet(_STYLE)

        col = QVBoxLayout(self)
        col.setContentsMargins(0, 0, 0, 0)
        col.setSpacing(0)
        head = QHBoxLayout()
        head.setContentsMargins(12, 10, 12, 10)
        head.setSpacing(10)
        self.back = QPushButton("←")
        self.back.clicked.connect(self.close_screen)
        self.title = QLabel()
        self.title.setObjectName("ctitle")
        self.settings_btn = QPushButton()
        self.settings_btn.clicked.connect(lambda: self.on_settings(self.dev))
        self.power_btn = QPushButton()
        self.power_btn.clicked.connect(lambda: self.set_power(not self.power))
        head.addWidget(self.back)
        head.addWidget(self.title, 1)
        head.addWidget(self.power_btn)
        head.addWidget(self.settings_btn)
        col.addLayout(head)

        self.view = VideoView()
        self.view.action.clicked.connect(self._action)
        for name, b in self.view.ptz.items():
            b.clicked.connect(lambda _=False, n=name: self.stream and self.stream.motor(n))
        col.addWidget(self.view, 1)

        bar = QHBoxLayout()
        bar.setContentsMargins(12, 10, 12, 12)
        bar.setSpacing(10)
        self.quality = QButtonGroup(self)
        self.sd, self.uhd = QPushButton(), QPushButton()
        for q, b in ((SD, self.sd), (UHD, self.uhd)):
            b.setCheckable(True)
            self.quality.addButton(b, q)
            bar.addWidget(b)
        self.sd.setChecked(True)
        self.quality.idClicked.connect(self.set_quality)
        bar.addStretch(1)
        self.hint = QLabel()
        bar.addWidget(self.hint)
        bar.addStretch(1)
        self.sound = QPushButton()
        self.sound.setCheckable(True)
        self.sound.toggled.connect(self._set_sound)
        self.talk = QPushButton()
        self.talk.setObjectName("talk")
        self.talk.setMinimumWidth(150)
        self.talk.pressed.connect(self._talk_press)
        self.talk.released.connect(self._talk_release)
        bar.addWidget(self.sound)
        bar.addWidget(self.talk)
        col.addLayout(bar)

        self._poll = QTimer(self, interval=_POLL_MS)
        self._poll.timeout.connect(self.poll)
        self._wake = QTimer(self, singleShot=True, interval=_WAKE_MS)
        self._wake.timeout.connect(self._connect)
        self.hide()

    # ---------- 打开 / 关闭 ----------

    def open(self, dev) -> None:
        self._token += 1
        token = self._token
        self.dev, self.power = dev, None
        self.title.setText(dev.name)
        self.settings_btn.setText(tr("设置"))
        self.sd.setText(tr("标清"))
        self.uhd.setText(tr("超清"))
        self.sound.setText(tr("声音"))
        self.talk.setText(tr("按住说话"))
        self.view.action.setText("")
        self.view.show_note(tr("正在连接摄像机…"))
        self.hint.clear()
        self._enable_live(False)
        self._show_power()
        self.setGeometry(self.parentWidget().rect())
        self.show()
        self.raise_()

        def got(states):
            if token == self._token:
                self.power_changed(states.get(dev.did))

        def fail(exc):
            if token == self._token:
                self.power_changed(None)

        self._jobs.submit(lambda: self._svc.power_states([dev.did]), got, fail, priority=PRIORITY_CONTROL)

    def close_screen(self) -> None:
        self._token += 1
        self._disconnect()
        self.sound.setChecked(False)
        self.view.image = None
        self.dev = None
        self.hide()

    # ---------- 开关 ----------

    def power_changed(self, on) -> None:
        """摄像机开关状态已知：关着就停掉画面并提示，开着就连接。"""
        self.power = on
        self._show_power()
        if on is False:
            self._disconnect()
            self.view.show_note(tr("摄像机已关闭"), tr("打开摄像机"))
        elif self.stream is None:
            self._connect()

    def set_power(self, on: bool) -> None:
        token, did = self._token, self.dev.did
        self.power_btn.setEnabled(False)
        self.view.action.setEnabled(False)

        def done():
            self.power_btn.setEnabled(True)
            self.view.action.setEnabled(True)

        def ok(_):
            self.on_power(did, on)
            if token != self._token:
                return
            done()
            if on:
                self.power = True
                self._show_power()
                self.view.show_note(tr("正在连接摄像机…"))
                self._wake.start()
            else:
                self.power_changed(False)

        def fail(exc):
            if token == self._token:
                done()
                self.hint.setText(str(exc))

        self._jobs.submit(lambda: self._svc.set_power_state(did, on), ok, fail, priority=PRIORITY_CONTROL)

    def _show_power(self) -> None:
        self.power_btn.setVisible(self.power is not None)
        self.power_btn.setText(tr("关闭摄像机" if self.power else "打开摄像机"))

    def _action(self) -> None:
        if self.power is False:
            self.set_power(True)
        else:                                 # 重试
            self.view.show_note(tr("正在连接摄像机…"))
            self._connect()

    # ---------- 连接 ----------

    def _connect(self) -> None:
        if self.dev is None:
            return
        self._disconnect()
        self.stream = CameraStream(self._svc, self.dev.did, self._quality)
        self.stream.sound = self.sound.isChecked()
        self._size_target()
        self.stream.start()
        self._poll.start()

    def _disconnect(self) -> None:
        self._wake.stop()
        self._poll.stop()
        self._stop_mic()
        self._stop_sink()
        if self.dev is not None and self.view.image is not None:
            self.on_last_frame(self.dev.did, self.view.image)
        if self.stream is not None:
            self.stream.stop()
            self.stream = None
        self._enable_live(False)

    def set_quality(self, quality: int) -> None:
        if quality == self._quality:
            return
        self._quality = quality
        if self.stream is not None:
            self.view.show_note(tr("正在连接摄像机…"))
            self._connect()

    def _enable_live(self, on: bool) -> None:
        self.talk.setEnabled(on)

    def _size_target(self) -> None:
        r = self.view.devicePixelRatioF()
        if self.stream is not None:
            self.stream.target = (max(2, int(self.view.width() * r)), max(2, int(self.view.height() * r)))

    def resizeEvent(self, e) -> None:
        super().resizeEvent(e)
        QTimer.singleShot(0, self, self._size_target)

    # ---------- 定时取画面 / 声音 / 事件 ----------

    def poll(self) -> None:
        stream = self.stream
        if stream is None:
            return
        image = stream.take_frame()
        if image is not None:
            self.view.show_image(image)
        pcm = stream.take_audio()
        if pcm and self._sink_io is not None and self._mic is None:   # 说话时不放声音，免得啸叫
            self._sink_io.write(pcm[:self._sink.bytesFree() // 2 * 2])
        if self._mic_io is not None:
            data = bytes(self._mic_io.readAll())
            if data:
                stream.talk_feed(data)
        while True:
            try:
                kind, value = stream.events.get_nowait()
            except queue.Empty:
                return
            if kind == "playing":
                self._enable_live(True)
                if self.sound.isChecked():
                    self._start_sink()
            elif kind == "talk" and self._mic is not None:
                self.hint.setText(tr("请说话" if value else "摄像机拒绝了对讲"))
            elif kind == "error":
                self._disconnect()
                self.view.show_note(value, tr("重试"))
                return

    # ---------- 声音 ----------

    def _set_sound(self, on: bool) -> None:
        if self.stream is not None:
            self.stream.sound = on
        if on and self.talk.isEnabled():
            self._start_sink()
        elif not on:
            self._stop_sink()

    def _start_sink(self) -> None:
        if self._sink is not None:
            return
        device = QMediaDevices.defaultAudioOutput()
        if device.isNull():
            self.hint.setText(tr("没有可用的扬声器"))
            return
        self._sink = QAudioSink(device, _audio_format(), self)
        self._sink.setBufferSize(AUDIO_RATE)           # 半秒
        self._sink_io = self._sink.start()
        if self._sink_io is None:
            self._stop_sink()
            self.hint.setText(tr("无法打开扬声器"))

    def _stop_sink(self) -> None:
        if self._sink is not None:
            self._sink.stop()
            self._sink.deleteLater()
            self._sink = self._sink_io = None

    # ---------- 对讲 ----------

    def _talk_press(self) -> None:
        if self.stream is None or self._mic is not None:
            return
        device = QMediaDevices.defaultAudioInput()
        if device.isNull():
            self.hint.setText(tr("没有可用的麦克风"))
            return
        self._mic = QAudioSource(device, _audio_format(), self)
        self._mic_io = self._mic.start()
        if self._mic_io is None or self._mic.error() != QAudio.Error.NoError:
            self._stop_mic()
            self.hint.setText(tr("无法打开麦克风（检查 Windows 的麦克风权限）"))
            return
        self.hint.setText(tr("正在接通…"))
        self.stream.talk_start()

    def _talk_release(self) -> None:
        if self._mic is not None:
            self._stop_mic()
            self.hint.clear()

    def _stop_mic(self) -> None:
        if self.stream is not None:
            self.stream.talk_stop()
        if self._mic is not None:
            self._mic.stop()
            self._mic.deleteLater()
            self._mic = self._mic_io = None
