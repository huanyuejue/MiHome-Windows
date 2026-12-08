# SPDX-License-Identifier: GPL-3.0-or-later
# MiHome-Windows: 米家设备的 Windows 桌面控制端
# Copyright (C) 2026 MiHome-Windows contributors
"""米家摄像机 MISS 协议（局域网 CS2/TCP）：向云端换取会话密钥，再直连摄像机收发音视频。

只实现了本项目需要的子集：握手后走 TCP 的 CS2 传输。画面和声音只在局域网内传输，
云端只负责签发本次会话的密钥。

协议移植自 go2rtc 的 pkg/xiaomi（https://github.com/AlexxIT/go2rtc），原始许可：
    MIT License, Copyright (c) 2022 Alexey Khit
    Permission is hereby granted, free of charge, to any person obtaining a copy of this software and
    associated documentation files (the "Software"), to deal in the Software without restriction,
    including without limitation the rights to use, copy, modify, merge, publish, distribute,
    sublicense, and/or sell copies of the Software, and to permit persons to whom the Software is
    furnished to do so, subject to the following conditions: The above copyright notice and this
    permission notice shall be included in all copies or substantial portions of the Software.
    THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND.
"""

import json
import os
import socket
import struct
import threading
import time
from collections import deque
from dataclasses import dataclass

from Crypto.Cipher import ChaCha20

CODEC_H264, CODEC_H265, CODEC_PCMA, CODEC_OPUS = 4, 5, 1027, 1032

CMD_AUTH, CMD_VIDEO_START, CMD_VIDEO_STOP, CMD_AUDIO_START, CMD_AUDIO_STOP = 0x100, 0x102, 0x103, 0x104, 0x105
CMD_SPEAKER_START, CMD_SPEAKER_STARTED, CMD_SPEAKER_STOP, CMD_MOTOR, CMD_ENCODED = 0x106, 0x107, 0x108, 0x112, 0x1001
PTZ = {"left": 1, "right": 2, "up": 3, "down": 4}

_LAN_PORT = 32108
_MAGIC, _MSG_LAN_SEARCH, _MSG_PUNCH, _MSG_READY_TCP, _MSG_DRW, _MSG_PING, _MSG_PONG, _MSG_CLOSE = (
    0xF1, 0x30, 0x41, 0x43, 0xD0, 0xE0, 0xE1, 0xF0)
_MAX_MESSAGE = 8 * 1024 * 1024
_IDLE_TIMEOUT = 10.0      # 这么久收不到一条完整消息就放弃（心跳会让连接一直活着，不能只靠套接字超时）


class MissError(Exception):
    pass


# ---------- 密钥协商（NaCl box 的 beforenm：X25519 + HSalsa20）----------

def x25519(scalar: bytes, point: bytes) -> bytes:
    """RFC 7748。每次会话只算两次，纯 Python 足够快。"""
    p = 2**255 - 19
    k = int.from_bytes(scalar, "little")
    k = (k & ((1 << 254) - 8)) | (1 << 254)
    u = int.from_bytes(point, "little") & ((1 << 255) - 1)
    x2, z2, x3, z3, swap = 1, 0, u, 1, 0
    for t in range(254, -1, -1):
        bit = (k >> t) & 1
        if swap ^ bit:
            x2, x3, z2, z3 = x3, x2, z3, z2
        swap = bit
        a, b = x2 + z2, x2 - z2
        aa, bb = a * a, b * b
        e = aa - bb
        da, cb = (x3 - z3) * a, (x3 + z3) * b
        x3, z3 = (da + cb) ** 2 % p, u * (da - cb) ** 2 % p
        x2, z2 = aa * bb % p, e * (aa + 121665 * e) % p
    if swap:
        x2, z2 = x3, z3
    return (x2 * pow(z2, p - 2, p) % p).to_bytes(32, "little")


def hsalsa20(key: bytes, nonce16: bytes) -> bytes:
    sigma = struct.unpack("<4I", b"expand 32-byte k")
    k, n = struct.unpack("<8I", key), struct.unpack("<4I", nonce16)
    x = [sigma[0], *k[:4], sigma[1], *n, sigma[2], *k[4:], sigma[3]]

    def quarter(a, b, c, d):
        for out, s1, s2, r in ((b, a, d, 7), (c, b, a, 9), (d, c, b, 13), (a, d, c, 18)):
            v = (x[s1] + x[s2]) & 0xFFFFFFFF
            x[out] ^= ((v << r) | (v >> (32 - r))) & 0xFFFFFFFF

    for _ in range(10):
        quarter(0, 4, 8, 12)
        quarter(5, 9, 13, 1)
        quarter(10, 14, 2, 6)
        quarter(15, 3, 7, 11)
        quarter(0, 1, 2, 3)
        quarter(5, 6, 7, 4)
        quarter(10, 11, 8, 9)
        quarter(15, 12, 13, 14)
    return struct.pack("<8I", *(x[i] for i in (0, 5, 10, 15, 6, 7, 8, 9)))


def shared_key(device_public: bytes, private: bytes) -> bytes:
    return hsalsa20(x25519(private, device_public), bytes(16))


def encrypt(data: bytes, key: bytes) -> bytes:
    nonce = os.urandom(8)
    return nonce + ChaCha20.new(key=key, nonce=nonce).encrypt(data)


def decrypt(data: bytes, key: bytes) -> bytes:
    return ChaCha20.new(key=key, nonce=data[:8]).decrypt(data[8:])


@dataclass
class Ticket:
    """一次会话需要的材料（云端签发）。"""
    key: bytes
    public: str
    sign: str


def request_ticket(cloud_request, did: str) -> Ticket:
    """cloud_request(uri, data) -> result：用现有登录态签名的米家云请求。"""
    private = os.urandom(32)
    public = x25519(private, (9).to_bytes(32, "little")).hex()
    r = cloud_request("/v2/device/miss_get_vendor",
                      {"app_pubkey": public, "did": did, "support_vendors": "TUTK_CS2_MTP"})
    vendor = (r.get("vendor") or {}).get("vendor")
    if vendor != 4:   # 4 = CS2
        raise MissError(f"摄像机使用的传输协议暂不支持（vendor={vendor}）")
    return Ticket(shared_key(bytes.fromhex(r["public_key"]), private), public, r["sign"])


# ---------- CS2 传输 ----------

def _handshake(host: str, timeout: float) -> tuple[str, int]:
    """UDP 打招呼，返回应当建立 TCP 连接的地址。

    摄像机从另一个端口应答，Windows 防火墙会把它当成陌生来包丢掉；而广播出去的请求允许单播应答。
    所以打招呼时同时广播和单发（这个握手本来就是局域网发现包），只认目标摄像机的回应。
    """
    deadline = time.monotonic() + timeout
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
        s.settimeout(1.0)
        s.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
        send, port, want = bytes((_MAGIC, _MSG_LAN_SEARCH, 0, 0)), _LAN_PORT, _MSG_PUNCH
        while time.monotonic() < deadline:
            s.sendto(send, (host, port))
            if want == _MSG_PUNCH:
                try:
                    s.sendto(send, ("255.255.255.255", port))
                except OSError:        # 没有可广播的网卡时只靠单发
                    pass
            try:
                data, addr = s.recvfrom(1200)
            except (TimeoutError, ConnectionResetError):
                continue
            if addr[0] != host or len(data) < 16 or data[1] != want:
                continue
            port = addr[1]
            if want == _MSG_PUNCH:
                send, want = data, _MSG_READY_TCP
            else:
                return host, port
    raise MissError("摄像机没有应答（不在同一局域网，或被防火墙拦截）" if want == _MSG_PUNCH
                    else "摄像机应答了，但没有提供 TCP 连接")


class Session:
    """已通过鉴权的一条会话。read() 只能在一个线程里调用；发送可以跨线程。"""

    def __init__(self, host: str, ticket: Ticket, timeout: float = 8.0):
        addr = _handshake(host, timeout)
        self._sock = socket.create_connection(addr, timeout=timeout)
        self._file = self._sock.makefile("rb")
        self._key = ticket.key
        self._send_lock = threading.Lock()
        self._seq = {0: 0, 3: 0}
        self._buf: dict[int, bytearray] = {}
        self._ready: deque = deque()
        self._ping_at = 0.0
        self._audio_seq = 0
        try:
            self._send_drw(0, struct.pack(">I", CMD_AUTH) + json.dumps(
                {"public_key": ticket.public, "sign": ticket.sign, "uuid": "", "support_encrypt": 0},
                separators=(",", ":")).encode())
            while True:
                channel, data = self.read()
                if channel == 0:
                    if b'"result":"success"' not in data:
                        raise MissError("摄像机拒绝了本次视频会话")
                    break
        except BaseException:
            self.close()
            raise

    # ----- 底层收发 -----

    def _send(self, packet: bytes) -> None:
        self._sock.sendall(struct.pack(">HB5x", len(packet), 0x68) + packet)

    def _send_drw(self, channel: int, message: bytes) -> None:
        with self._send_lock:
            seq = self._seq[channel]
            self._seq[channel] = (seq + 1) & 0xFFFF
            body = struct.pack(">BBHI", 0xD1, channel, seq, len(message)) + message
            self._send(struct.pack(">BBH", _MAGIC, _MSG_DRW, len(body)) + body)

    def _exactly(self, n: int) -> bytes:
        data = self._file.read(n)
        if data is None or len(data) < n:
            raise MissError("摄像机关闭了连接")
        return data

    def read(self) -> tuple[int, bytes]:
        """下一条完整消息 (通道, 内容)。通道 0 是命令应答，2 / 3 是音视频。"""
        deadline = time.monotonic() + _IDLE_TIMEOUT
        while not self._ready:
            if time.monotonic() > deadline:
                raise MissError("摄像机长时间没有发来数据")
            size = struct.unpack(">H", self._exactly(8)[:2])[0]
            packet = self._exactly(size)
            now = time.monotonic()
            if now >= self._ping_at:          # 每秒一个心跳，官方 App 也是这样
                self._ping_at = now + 1.0
                with self._send_lock:
                    self._send(bytes((_MAGIC, _MSG_PING, 0, 0)))
            if len(packet) >= 2 and packet[1] == _MSG_PING:
                with self._send_lock:
                    self._send(bytes((_MAGIC, _MSG_PONG, 0, 0)))
            if len(packet) < 8 or packet[1] != _MSG_DRW:
                continue
            channel = packet[5]
            buf = self._buf.setdefault(channel, bytearray())
            buf += packet[8:]
            while len(buf) >= 4:
                length = struct.unpack_from(">I", buf)[0]
                if length > _MAX_MESSAGE:
                    raise MissError("视频消息长度无效")
                if len(buf) < 4 + length:
                    break
                self._ready.append((channel, bytes(buf[4:4 + length])))
                del buf[:4 + length]
        return self._ready.popleft()

    # ----- 命令与媒体 -----

    def command(self, cmd: int, body: dict | None = None) -> None:
        plain = struct.pack(">I", cmd) + (json.dumps(body, separators=(",", ":")).encode() if body else b"")
        self._send_drw(0, struct.pack(">I", CMD_ENCODED) + encrypt(plain, self._key))

    def start_video(self, quality: int, audio: bool = True) -> None:
        self.command(CMD_VIDEO_START, {"videoquality": quality, "enableaudio": int(audio)})

    def packets(self, on_reply=None):
        """依次产出媒体包 (编码号, 标志, 毫秒时间戳, 数据)。on_reply(命令号, 内容) 接收摄像机的命令应答。"""
        while True:
            channel, data = self.read()
            if channel == 0 and on_reply and len(data) > 12 and data[:4] in (
                    struct.pack(">I", CMD_ENCODED), struct.pack("<I", CMD_ENCODED)):
                plain = decrypt(data[4:], self._key)
                on_reply(int.from_bytes(plain[:4], "big"), plain[4:])
                continue
            if channel not in (2, 3) or len(data) <= 40:
                continue
            codec, _seq, flags, ts = struct.unpack_from("<IIIQ", data, 4)
            yield codec, flags, ts, decrypt(data[32:], self._key)

    def send_audio(self, codec: int, payload: bytes) -> None:
        payload = encrypt(payload, self._key)
        header = struct.pack("<IIIIQ8x", len(payload), codec, self._audio_seq, 0, int(time.time() * 1000))
        self._audio_seq = (self._audio_seq + 1) & 0xFFFFFFFF
        self._send_drw(3, header + payload)

    def close(self) -> None:
        try:
            with self._send_lock:
                self._send(bytes((_MAGIC, _MSG_CLOSE, 0, 0)))   # 让摄像机立即释放这个观看名额
        except OSError:
            pass
        try:
            self._sock.shutdown(socket.SHUT_RDWR)               # 唤醒阻塞中的 read()
        except OSError:
            pass
        self._sock.close()
