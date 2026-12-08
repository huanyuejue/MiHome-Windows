# SPDX-License-Identifier: GPL-3.0-or-later
"""Touch 摄像机：用本机上的假摄像机验证 MISS 协议，再用假会话驱动画面页。不连任何真实设备。"""

import fractions
import json
import os
import queue
import socket
import struct
import threading
import time

os.environ["QT_QPA_PLATFORM"] = "offscreen"
_FONTS = os.path.join(os.environ.get("WINDIR", r"C:\Windows"), "Fonts")
if os.path.isdir(_FONTS):
    os.environ.setdefault("QT_QPA_FONTDIR", _FONTS)

from tests._isolate import isolate

isolate()

import av
from PySide6.QtCore import QBuffer, QEvent, QIODevice, QObject, QPointF, Qt
from PySide6.QtGui import QImage, QKeyEvent, QMouseEvent
from PySide6.QtWidgets import QApplication

app = QApplication([])

from app.touch import camera, miss, store, stream
from app.touch.cards import preview_area, preview_buttons
from app.touch.fake import FakeService
from app.touch.window import PAGE_DEVICES, PAGE_SCENES, TouchWindow


def pump(until, timeout=8.0):
    end = time.time() + timeout
    while time.time() < end:
        app.processEvents()
        if until():
            return True
        time.sleep(0.01)
    return False


def check(cond, msg):
    print(("PASS " if cond else "FAIL ") + msg)
    if not cond:
        raise SystemExit(1)


# ---- 协议：本机假摄像机（UDP 握手 → TCP 鉴权 → 命令、画面、应答、对讲声音） ----

def fake_camera(key, got):
    udp = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    udp.bind(("127.0.0.1", 32108))
    tcp = socket.socket()
    tcp.bind(("127.0.0.1", 0))
    tcp.listen()
    udp2 = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    udp2.bind(("127.0.0.1", tcp.getsockname()[1]))

    def frame(p):
        return struct.pack(">HB5x", len(p), 0x68) + p

    def drw(ch, msg):          # 把一条消息切成多个小包
        data = struct.pack(">I", len(msg)) + msg
        return b"".join(frame(struct.pack(">BBHBBH", 0xF1, 0xD0, 4 + len(part), 0xD1, ch, 0) + part)
                        for part in (data[i:i + 1000] for i in range(0, len(data), 1000)))

    def run():
        d, a = udp.recvfrom(100)
        udp2.sendto(b"\xf1\x41" + bytes(18), a)                  # 从另一个端口回应
        d, a = udp2.recvfrom(100)
        udp2.sendto(b"\xf1\x43" + bytes(18), a)
        c, _ = tcp.accept()
        f = c.makefile("rb")

        def next_drw():
            while True:
                p = f.read(struct.unpack(">H", f.read(8)[:2])[0])
                if p[1] == 0xD0:
                    return p[5], p[12:]

        def next_command():
            _ch, msg = next_drw()
            plain = miss.decrypt(msg[4:], key)
            return struct.unpack(">I", plain[:4])[0], json.loads(plain[4:])

        _ch, auth = next_drw()
        got["auth"] = auth
        c.sendall(drw(0, b"\x00\x00\x01\x01" + b'{"result":"success"}'))
        got["start"] = next_command()
        got["payload"] = os.urandom(5000)
        c.sendall(drw(0, struct.pack(">I", miss.CMD_ENCODED)
                      + miss.encrypt(struct.pack(">I", miss.CMD_SPEAKER_STARTED) + bytes(4), key)))
        hdr = struct.pack("<IIIIQ8x", 0, miss.CODEC_H265, 7, 0, 123456)
        c.sendall(drw(2, hdr + miss.encrypt(got["payload"], key)))
        got["motor"] = next_command()
        got["talk"] = [next_drw() for _ in range(2)]
        for s in (c, tcp, udp, udp2):
            s.close()

    threading.Thread(target=run, daemon=True).start()


key, got, replies = os.urandom(32), {}, []
fake_camera(key, got)
s = miss.Session("127.0.0.1", miss.Ticket(key, "P", "S"), timeout=5)
s.start_video(1)
codec, _flags, ts, data = next(s.packets(lambda cmd, body: replies.append((cmd, body))))
check(b'"sign":"S"' in got["auth"], "协议：带签名通过鉴权")
check(got["start"] == (miss.CMD_VIDEO_START, {"videoquality": 1, "enableaudio": 1}), "协议：开流命令能被摄像机解开")
check((codec, ts, data) == (miss.CODEC_H265, 123456, got["payload"]), "协议：分片的画面包拼回并解密")
check(replies == [(miss.CMD_SPEAKER_STARTED, bytes(4))], "协议：命令应答交给回调")
s.command(miss.CMD_MOTOR, {"operation": miss.PTZ["up"]})
s.send_audio(miss.CODEC_OPUS, b"a" * 40)
s.send_audio(miss.CODEC_OPUS, b"b" * 40)
check(pump(lambda: len(got.get("talk", ())) == 2), "协议：摄像机收到云台与对讲数据")
check(got["motor"] == (miss.CMD_MOTOR, {"operation": 3}), "协议：云台指令")
heads = [struct.unpack_from("<III", msg) for _ch, msg in got["talk"]]
check([ch for ch, _ in got["talk"]] == [3, 3] and [h[2] for h in heads] == [0, 1] and heads[0][:2] == (48, miss.CODEC_OPUS),
      "协议：对讲声音走通道 3，序号递增")
check(miss.decrypt(got["talk"][0][1][32:], key) == b"a" * 40, "协议：对讲声音已加密且可还原")
s.close()

check(stream.talk_accepted(bytes(4)) and stream.talk_accepted(b'{"result":"success"}\x00\x00')
      and stream.talk_accepted(b'{"code":0}') and not stream.talk_accepted(b'{"code":-1}')
      and not stream.talk_accepted(b"\x01\x00\x00\x00"), "对讲应答：成功与失败的几种格式")


# ---- 画面页：假会话持续给出真实编码的画面和声音 ----

def encoded(codec_name, **setup):
    enc = av.CodecContext.create(codec_name, "w")
    for k, v in setup.items():
        setattr(enc, k, v)
    return enc


def make_video():
    enc = encoded("libx264", width=640, height=360, pix_fmt="yuv420p")
    enc.time_base = fractions.Fraction(1, 20)
    enc.options = {"preset": "ultrafast", "tune": "zerolatency"}
    out = []
    for i in range(20):
        f = av.VideoFrame(640, 360, "yuv420p")
        for p in f.planes:
            p.update(bytes([60 + i * 4]) * p.buffer_size)
        f.pts = i
        out += [bytes(p) for p in enc.encode(f)]
    return out


def make_audio():
    enc = encoded("libopus", sample_rate=16000, layout="mono", format="s16")
    out = []
    for i in range(10):
        f = av.AudioFrame(format="s16", layout="mono", samples=320)
        f.sample_rate, f.pts = 16000, i * 320
        f.planes[0].update(bytes(f.planes[0].buffer_size))
        out += [bytes(p) for p in enc.encode(f)]
    return out


VIDEO, AUDIO = make_video(), make_audio()
sessions: list = []


class FakeSession:
    def __init__(self):
        self.commands, self.sent, self.closed, self.quality = [], [], False, None
        self.inbox: queue.Queue = queue.Queue()
        sessions.append(self)

    def start_video(self, quality):
        self.quality = quality

    def command(self, cmd, body=None):
        self.commands.append((cmd, body))
        if cmd == miss.CMD_SPEAKER_START:
            self.inbox.put((miss.CMD_SPEAKER_STARTED, bytes(4)))

    def send_audio(self, codec, payload):
        self.sent.append((codec, payload))

    def packets(self, on_reply):
        i = 0
        while not self.closed:
            while not self.inbox.empty():
                on_reply(*self.inbox.get())
            yield miss.CODEC_H264, 0, i, VIDEO[i % len(VIDEO)]
            yield miss.CODEC_OPUS, 0, i, AUDIO[i % len(AUDIO)]
            i += 1
            time.sleep(0.02)

    def close(self):
        self.closed = True


failures = []


def open_session(svc, did):
    if failures:
        raise miss.MissError(failures.pop())
    return FakeSession()


stream.open_session = open_session

svc = FakeService(count=3)
cam = svc.devices[1]
cam.model, cam.name = "fake.camera.v1", "摄像机"
svc.state[cam.did] = False
w = TouchWindow(svc, state_refresh_ms=0, list_refresh_ms=0, use_cache=False)
w.resize(1024, 768)
w.show()
w.start()
check(pump(lambda: w.stack.currentIndex() == PAGE_DEVICES and w.cp.power and not w._state_loading), "进入设备页")


def tap_camera():
    i = [d.did for d in w.dev_grid.items].index(cam.did)
    w._on_device_tap(i, QPointF(20, 60))


tap_camera()
c = w.camera
check(not store._thumb_file(cam.did).exists(), "看画面之前没有底图")
check(c is not None and c.isVisible() and not w.overlay.isVisible(), "点摄像机卡片打开画面页")
check(pump(lambda: c.view.action.isVisible() and c.view.note.text() == "摄像机已关闭"), "摄像机关着：提示已关闭并给打开按钮")
check(not sessions and c.stream is None, "关着时不建立视频连接")
c.view.action.click()
check(pump(lambda: svc.state[cam.did] is True and w.cp.power[cam.did] is True), "打开摄像机，卡片状态同步")
check(pump(lambda: c.view.image is not None), "打开后出现画面")
check(sessions[-1].quality == stream.SD and c.view.image.width() == 640, "默认标清，画面不放大")
check(not c.view.note.isVisible() and c.view.ptz["left"].isVisible() and c.talk.isEnabled(), "画面出现后可用云台和对讲")
check(c.stream.take_audio() == b"", "默认不开声音、不解码声音")

c.view.ptz["left"].click()
c.view.ptz["down"].click()
check(pump(lambda: [b for cmd, b in sessions[-1].commands if cmd == miss.CMD_MOTOR]
           == [{"operation": 1}, {"operation": 4}]), "云台：左、下")

c.stream.sound = True
c._poll.stop()
got_audio = bytearray()
check(pump(lambda: got_audio.extend(c.stream.take_audio()) or len(got_audio) > 3000), "打开声音后解出 PCM")
c._poll.start()
c.stream.sound = False

st, se = c.stream, sessions[-1]
st.talk_start()
check(pump(lambda: st._talk_ok.is_set()), "对讲：摄像机接受")
st.talk_feed(bytes(640 * 8 + 100))
check(pump(lambda: len(se.sent) >= 6) and all(k == miss.CODEC_OPUS for k, _ in se.sent), "对讲：麦克风声音编成 Opus 发出")
st.talk_stop()
check(pump(lambda: se.commands[-1] == (miss.CMD_SPEAKER_STOP, {"speakerStop": 1})), "松手后发停止对讲")

# 按钮路径：用假的扬声器 / 麦克风替换系统音频设备
class FakeDevice:
    def isNull(self):
        return False


class FakeDevices:
    defaultAudioInput = defaultAudioOutput = staticmethod(FakeDevice)


class FakeSource(QObject):
    def __init__(self, device, fmt, parent):
        super().__init__(parent)
        self.io = QBuffer(self)

    def start(self):
        self.io.setData(bytes(640 * 10))
        self.io.open(QIODevice.OpenModeFlag.ReadOnly)
        return self.io

    def error(self):
        return camera.QAudio.Error.NoError

    def stop(self):
        pass


played = bytearray()


class FakeSink(QObject):
    def __init__(self, device, fmt, parent):
        super().__init__(parent)

    def setBufferSize(self, n):
        pass

    def start(self):
        class IO:
            def write(self, data):
                played.extend(data)
        return IO()

    def bytesFree(self):
        return 16000

    def stop(self):
        pass


camera.QMediaDevices, camera.QAudioSource, camera.QAudioSink = FakeDevices, FakeSource, FakeSink
c.sound.click()
check(pump(lambda: len(played) > 3000), "声音按钮：解码后的声音送到扬声器")
se.sent.clear()
c.talk.pressed.emit()
check(pump(lambda: c.hint.text() == "请说话"), "按住说话：接通后提示请说话")
c._mic_io.seek(0)
check(pump(lambda: len(se.sent) >= 5), "按住说话：麦克风声音发给摄像机")
size = len(played)
pump(lambda: False, 0.3)
check(len(played) == size, "说话时暂停播放，避免啸叫")
c.talk.released.emit()
check(c._mic is None and not c.hint.text() and pump(lambda: se.commands[-1][0] == miss.CMD_SPEAKER_STOP), "松手结束对讲")
check(pump(lambda: len(played) > size), "松手后恢复播放")
c.sound.click()
check(c._sink is None and not c.stream.sound, "关掉声音")

first = sessions[-1]
c.uhd.click()
check(pump(lambda: len(sessions) == 2 and sessions[-1].quality == stream.UHD and c.view.image is not None),
      "切换超清：重新连接")
check(first.closed, "旧连接已关闭")

c.settings_btn.click()
check(w.overlay.isVisible() and c.isVisible(), "设置：详情浮层盖在画面页上")
w.overlay.hide()

c.power_btn.click()
check(pump(lambda: svc.state[cam.did] is False and c.view.note.text() == "摄像机已关闭"), "关闭摄像机回到提示页")
check(sessions[-1].closed and c.stream is None, "关闭后断开视频")

c.view.action.click()
check(pump(lambda: c.view.image is not None), "重新打开")
c.back.click()
check(not c.isVisible() and sessions[-1].closed and c.stream is None, "返回：断开视频")

tap_camera()
check(pump(lambda: c.view.image is not None), "再次进入直接出画面")
w.show_cover()
check(not c.isVisible() and sessions[-1].closed, "待机屏出现：断开视频")
w._cover_dismiss()

failures.append("摄像机没有应答")
tap_camera()
check(pump(lambda: c.view.note.text() == "摄像机没有应答" and c.view.action.text() == "重试"), "连接失败显示原因和重试")
c.view.action.click()
check(pump(lambda: c.view.image is not None), "重试成功")
QApplication.sendEvent(w, QKeyEvent(QEvent.Type.KeyPress, Qt.Key.Key_Escape, Qt.KeyboardModifier.NoModifier))
check(not c.isVisible(), "Esc 返回")

c.close_screen()
pump(lambda: False, 0.1)

# ---- 大卡片里的小画面 ----
w._on_size(cam.did, "large")
app.processEvents()
grid = w.dev_grid


def card():
    i = [d.did for d in grid.items].index(cam.did)
    return i, grid.items[i], grid._card_rect(i)


def tap_preview(name):
    i, _dev, r = card()
    w._on_device_tap(i, preview_buttons(r.width(), r.height())[name])


def buttons():
    return w.cp._preview_shown(card()[1])[1]


made = len(sessions)
pump(lambda: False, 0.3)
check(w.cp.preview is None and len(sessions) == made and buttons() == ["play", "zoom"], "小画面默认不播放、不连接")
check(w.cp.quick_rows(card()[1], card()[2].width(), card()[2].height()) == [], "摄像机大卡片不放快捷控件")
tap_preview("play")
check(pump(lambda: w.cp.preview is not None and w.cp.preview.image is not None), "点播放后卡片里出画面")
check(not c.isVisible() and sessions[-1].quality == stream.SD and not w.preview.stream.sound, "停在卡片上：标清、无声音")
area = preview_area(card()[2].width(), card()[2].height())
check(w.cp.preview.image.width() <= area.width() * grid.devicePixelRatioF() + 1, "画面缩到卡片大小")
check(buttons() == ["stop", "zoom", "left", "right", "up", "down"] and grid._live(card()[1]),
      "播放中：停止、放大与云台按钮，卡片不走缓存")


def motors():
    return [b["operation"] for cmd, b in sessions[-1].commands if cmd == miss.CMD_MOTOR]


for name in ("left", "right", "up", "down"):
    tap_preview(name)
check(pump(lambda: motors() == [1, 2, 3, 4]) and not c.isVisible(), "小画面云台：点一下转一步，不会进全屏")


def press(name, kind):
    _i, _dev, r = card()
    at = r.topLeft() + preview_buttons(r.width(), r.height())[name]
    QApplication.sendEvent(grid, QMouseEvent(kind, at, grid.mapToGlobal(at), Qt.MouseButton.LeftButton,
                                             Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier))


sessions[-1].commands.clear()
press("up", QEvent.Type.MouseButtonPress)
pump(lambda: False, 1.3)
check(grid._state == "repeat" and grid._drag_i < 0 and len(motors()) >= 2, "按住云台键连续转动，不会拖动卡片")
press("up", QEvent.Type.MouseButtonRelease)
n = len(motors())
pump(lambda: False, 0.6)
check(len(motors()) == n and not c.isVisible() and w.cp.preview is not None, "松手即停")
if os.environ.get("PREVIEW_SHOT"):
    pump(lambda: False, 0.2)
    w.grab().save(os.environ["PREVIEW_SHOT"])
tap_preview("stop")
check(w.cp.preview is None and sessions[-1].closed and buttons() == ["play", "zoom"], "停止：断开并回到播放按钮")
blurred = w.cp.cover(cam.did)
saved = store.load_thumb(cam.did)
check(blurred is not None and saved is not None and blurred.width() == 192, "停止后用最后一帧做模糊底图，下次启动仍在")
raw = QImage(str(store._thumb_file(cam.did)))
check(raw.width() == 32, "磁盘上只存 32 像素宽的缩略图")
check(w.cp.cover("never-watched") is None, "没看过的摄像机没有底图（画黑色）")
if os.environ.get("COVER_SHOT"):
    app.processEvents()
    w.grab().save(os.environ["COVER_SHOT"])

tap_preview("play")
pump(lambda: w.cp.preview is not None and w.cp.preview.image is not None)
small = sessions[-1]
tap_preview("zoom")
check(c.isVisible() and small.closed and w.cp.preview is None, "放大：停掉小画面，进全屏画面页")
check(pump(lambda: c.view.image is not None), "全屏画面页出画面")
c.close_screen()
check(w.cp.preview is None, "返回后小画面不自动播放")


def playing():
    tap_preview("play")
    return pump(lambda: w.cp.preview is not None and w.cp.preview.image is not None)


check(playing(), "再次播放")
w._show_page(PAGE_SCENES)
check(pump(lambda: w.cp.preview is None) and sessions[-1].closed, "切到别的页签：停止")
w._show_page(PAGE_DEVICES)
app.processEvents()
playing()
w.show_cover()
check(w.cp.preview is None and sessions[-1].closed, "待机屏出现：停止")
w._cover_dismiss()
pump(lambda: not w._state_loading, 2)
playing()
w._on_size(cam.did, "small")
check(pump(lambda: w.cp.preview is None) and sessions[-1].closed, "卡片改小：停止")
w._on_size(cam.did, "large")
app.processEvents()
playing()
w._sheet_power(cam.did, False)
check(pump(lambda: w.cp.preview is None) and sessions[-1].closed, "摄像机被关掉：停止")
check(buttons() == ["zoom"], "关着时只剩放大按钮")
w._sheet_power(cam.did, True)
failures.append("摄像机没有应答")
tap_preview("play")
check(pump(lambda: w.cp.preview is not None and w.cp.preview.note == "摄像机没有应答"), "连接失败写在小画面里")
check(buttons() == ["play", "zoom"], "失败后按钮回到播放")
check(playing(), "重试成功")

tap_preview("zoom")
pump(lambda: c.view.image is not None)
if os.environ.get("CAMERA_SHOT"):
    w.grab().save(os.environ["CAMERA_SHOT"])
w.close()
check(sessions[-1].closed, "退出程序时断开视频")
print("ALL PASS")
