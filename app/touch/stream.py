# SPDX-License-Identifier: GPL-3.0-or-later
# MiHome-Windows: 米家设备的 Windows 桌面控制端
# Copyright (C) 2026 MiHome-Windows contributors
"""摄像机的一次观看：后台线程收流解码，另一个线程发命令和对讲声音。

不依赖界面控件，也不跨线程发信号（理由见 app.core.jobs）：界面用定时器来取最新画面、声音和事件。
画面只在内存里，不落盘。
"""

import fractions
import json
import logging
import queue
import threading

import av
from PySide6.QtGui import QImage

from app.touch import miss

logger = logging.getLogger(__name__)

SD, UHD = 1, 3                 # 摄像机的清晰度档位
AUDIO_RATE = 16000             # 收听与对讲都用 16 kHz 单声道 s16
_TALK_BYTES = 320 * 2          # 对讲每 20 ms 编一帧
_AUDIO_BACKLOG = AUDIO_RATE    # 界面来不及取时最多攒半秒声音（字节）
_CODECS = {miss.CODEC_H264: "h264", miss.CODEC_H265: "hevc"}


def open_session(svc, did: str):
    """向云端换密钥，再直连摄像机。测试时整个替换掉。"""
    ticket = miss.request_ticket(svc.cloud_request, did)
    host = svc.local_ip(did)
    if not host:
        raise miss.MissError("云端没有这台摄像机的局域网地址")
    return miss.Session(host, ticket)


def talk_accepted(body: bytes) -> bool:
    """对讲请求的应答：四个零字节，或带成功标记的 JSON（末尾可能有多余的 NUL）。"""
    if body == bytes(4):
        return True
    try:
        r = json.loads(body.rstrip(b"\x00"))
    except ValueError:
        return False
    return r.get("result") in ("success", 0) or r.get("code") == 0


class CameraStream:
    """事件（events 队列里的 (种类, 值)）：playing / error(说明) / talk(摄像机是否接受对讲)。"""

    def __init__(self, svc, did: str, quality: int = SD):
        self.quality = quality
        self.sound = False             # 打开后才解码声音
        self.target = (1024, 576)      # 画面显示区域的像素大小，解码后缩到不超过它
        self.events: queue.SimpleQueue = queue.SimpleQueue()
        self._svc, self._did = svc, did
        self._stop = threading.Event()
        self._lock = threading.Lock()
        self._session = None
        self._frame = None
        self._audio = bytearray()
        self._out: queue.Queue = queue.Queue()
        self._talking = threading.Event()    # 用户按住中
        self._talk_ok = threading.Event()    # 摄像机已接受，可以发声音

    # ----- 界面线程调用 -----

    def start(self) -> None:
        threading.Thread(target=self._receive, name="camera-recv", daemon=True).start()

    def stop(self) -> None:
        with self._lock:
            self._stop.set()
            session, self._session = self._session, None
        self._out.put(None)
        if session is not None:
            session.close()

    def take_frame(self):
        with self._lock:
            frame, self._frame = self._frame, None
        return frame

    def take_audio(self) -> bytes:
        with self._lock:
            data, self._audio = bytes(self._audio), bytearray()
        return data

    def motor(self, direction: str) -> None:
        self._out.put(("cmd", miss.CMD_MOTOR, {"operation": miss.PTZ[direction]}))

    def talk_start(self) -> None:
        self._talk_ok.clear()
        self._talking.set()
        self._out.put(("cmd", miss.CMD_SPEAKER_START, {"speakerStart": 1}))

    def talk_feed(self, pcm: bytes) -> None:
        if self._talking.is_set() and self._talk_ok.is_set():
            self._out.put(("pcm", pcm))

    def talk_stop(self) -> None:
        if self._talking.is_set():
            self._talking.clear()
            self._out.put(("cmd", miss.CMD_SPEAKER_STOP, {"speakerStop": 1}))

    # ----- 收流线程 -----

    def _receive(self) -> None:
        try:
            session = open_session(self._svc, self._did)
            with self._lock:
                if self._stop.is_set():
                    session.close()
                    return
                self._session = session
            threading.Thread(target=self._send, args=(session,), name="camera-send", daemon=True).start()
            session.start_video(self.quality)
            self._decode(session)
        except Exception as exc:
            if not self._stop.is_set():
                logger.warning("摄像机视频中断: %s", exc)
                self.events.put(("error", str(exc)))
        finally:
            self.stop()

    def _decode(self, session) -> None:
        video = opus = resampler = None
        playing = False
        for codec, _flags, _ts, payload in session.packets(self._on_reply):
            if self._stop.is_set():
                return
            if codec == miss.CODEC_OPUS:
                if not self.sound:
                    continue
                if opus is None:
                    opus = av.CodecContext.create("libopus", "r")
                    resampler = av.AudioResampler(format="s16", layout="mono", rate=AUDIO_RATE)
                for frame in opus.decode(av.Packet(payload)):
                    for out in resampler.resample(frame):
                        with self._lock:
                            self._audio += bytes(out.planes[0])[:out.samples * 2]
                            del self._audio[:-_AUDIO_BACKLOG]
                continue
            if codec not in _CODECS:
                continue
            if video is None:
                video = av.CodecContext.create(_CODECS[codec], "r")
                if self.quality != SD:       # 3K 单线程解不过来；按帧并行会多几帧延迟
                    video.thread_type = "FRAME"
                    video.thread_count = 4
            try:
                frames = video.decode(av.Packet(payload))
            except av.error.InvalidDataError:
                continue
            for frame in frames:
                if self._frame is None:      # 界面还没取走上一帧时只解码、不转换
                    image = self._image(frame)
                    with self._lock:
                        self._frame = image
                if not playing:
                    playing = True
                    self.events.put(("playing", None))
        if not self._stop.is_set():
            raise miss.MissError("摄像机停止了发送")

    def _image(self, frame) -> QImage:
        tw, th = self.target
        scale = min(1.0, tw / frame.width, th / frame.height)
        w, h = (max(2, round(n * scale) // 2 * 2) for n in (frame.width, frame.height))
        out = frame.reformat(width=w, height=h, format="bgra")
        plane = out.planes[0]
        data = bytes(plane)
        return QImage(data, w, h, plane.line_size, QImage.Format.Format_RGB32).copy()

    def _on_reply(self, cmd: int, body: bytes) -> None:
        if cmd == miss.CMD_SPEAKER_STARTED and self._talking.is_set():
            ok = talk_accepted(body)
            if ok:
                self._talk_ok.set()
            self.events.put(("talk", ok))

    # ----- 发送线程 -----

    def _send(self, session) -> None:
        encoder, pcm, pts = None, bytearray(), 0
        try:
            while (item := self._out.get()) is not None and not self._stop.is_set():
                if item[0] == "cmd":
                    if item[1] == miss.CMD_SPEAKER_STOP:
                        pcm.clear()
                    session.command(item[1], item[2])
                    continue
                if encoder is None:
                    encoder = av.CodecContext.create("libopus", "w")
                    encoder.sample_rate = AUDIO_RATE
                    encoder.layout = "mono"
                    encoder.format = "s16"
                    encoder.bit_rate = 32000
                    encoder.time_base = fractions.Fraction(1, AUDIO_RATE)
                    encoder.options = {"frame_duration": "20", "application": "voip"}
                pcm += item[1]
                while len(pcm) >= _TALK_BYTES:
                    frame = av.AudioFrame(format="s16", layout="mono", samples=_TALK_BYTES // 2)
                    frame.sample_rate = AUDIO_RATE
                    frame.pts = pts
                    pts += frame.samples
                    plane = frame.planes[0]
                    plane.update(bytes(pcm[:_TALK_BYTES]).ljust(plane.buffer_size, b"\x00"))
                    del pcm[:_TALK_BYTES]
                    for packet in encoder.encode(frame):
                        session.send_audio(miss.CODEC_OPUS, bytes(packet))
        except Exception as exc:
            if not self._stop.is_set():
                logger.warning("向摄像机发送失败: %s", exc)
                self.events.put(("error", str(exc)))
