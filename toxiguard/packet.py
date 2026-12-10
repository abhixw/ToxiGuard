"""Binary LoRa packet formats (uplink readings, downlink commands).

Layout: payload | MAC (4 B, truncated HMAC-SHA256) | CRC-16/CCITT (2 B)
The CRC catches radio bit errors; the MAC stops anyone without the network key
from injecting fake "all safe" readings; the sequence number (checked at the
gateway) stops replays.
"""

from __future__ import annotations

import hashlib
import hmac
import struct
from dataclasses import dataclass

VERSION = 1
MAC_LEN = 4
CRC_LEN = 2

# flags (uplink)
F_LOCAL_ALARM = 1 << 0
F_WARMUP = 1 << 1
F_MAN_DOWN = 1 << 2
F_EVACUATING = 1 << 3
F_LOW_BATTERY = 1 << 4

# commands (downlink)
CMD_STATUS = 1
CMD_EVACUATE = 2
CMD_ALL_CLEAR = 3
NO_EXIT = 255

_UP = struct.Struct("<BBHBHHHHBBhhB")   # 20 bytes
_DOWN = struct.Struct("<BBHBBBH")        # 9 bytes

UPLINK_LEN = _UP.size + MAC_LEN + CRC_LEN
DOWNLINK_LEN = _DOWN.size + MAC_LEN + CRC_LEN


class PacketError(ValueError):
    pass


class CRCError(PacketError):
    pass


class AuthError(PacketError):
    pass


def crc16(data: bytes, crc: int = 0xFFFF) -> int:
    for b in data:
        crc ^= b << 8
        for _ in range(8):
            crc = ((crc << 1) ^ 0x1021) if crc & 0x8000 else (crc << 1)
            crc &= 0xFFFF
    return crc


def _seal(payload: bytes, key: bytes) -> bytes:
    mac = hmac.new(key, payload, hashlib.sha256).digest()[:MAC_LEN]
    body = payload + mac
    return body + struct.pack("<H", crc16(body))


def _open(raw: bytes, key: bytes, payload_len: int) -> bytes:
    if len(raw) != payload_len + MAC_LEN + CRC_LEN:
        raise PacketError(f"bad length {len(raw)}")
    body, (crc,) = raw[:-CRC_LEN], struct.unpack("<H", raw[-CRC_LEN:])
    if crc16(body) != crc:
        raise CRCError("CRC mismatch")
    payload, mac = body[:-MAC_LEN], body[-MAC_LEN:]
    expect = hmac.new(key, payload, hashlib.sha256).digest()[:MAC_LEN]
    if not hmac.compare_digest(mac, expect):
        raise AuthError("MAC mismatch")
    return payload


def _u16(v: float) -> int:
    return max(0, min(65535, int(round(v))))


def _u8(v: float) -> int:
    return max(0, min(255, int(round(v))))


def _i16(v: float) -> int:
    return max(-32768, min(32767, int(round(v))))


@dataclass
class Uplink:
    node_id: int
    seq: int
    flags: int
    co: float       # ppm
    lel: float      # % LEL (methane)
    nh3: float      # ppm
    o2: float       # % vol
    hr: float       # bpm
    spo2: float     # %
    x: float        # m
    y: float        # m
    battery: float  # %

    def encode(self, key: bytes) -> bytes:
        payload = _UP.pack(
            VERSION, self.node_id & 0xFF, self.seq & 0xFFFF, self.flags & 0xFF,
            _u16(self.co), _u16(self.lel * 10), _u16(self.nh3 * 10), _u16(self.o2 * 100),
            _u8(self.hr), _u8(self.spo2), _i16(self.x * 10), _i16(self.y * 10),
            _u8(self.battery),
        )
        return _seal(payload, key)

    @classmethod
    def decode(cls, raw: bytes, key: bytes) -> "Uplink":
        p = _open(raw, key, _UP.size)
        (ver, nid, seq, flags, co, lel, nh3, o2, hr, spo2, x, y, batt) = _UP.unpack(p)
        if ver != VERSION:
            raise PacketError(f"unknown version {ver}")
        return cls(nid, seq, flags, float(co), lel / 10, nh3 / 10, o2 / 100,
                   float(hr), float(spo2), x / 10, y / 10, float(batt))

    def readings(self) -> dict:
        return {"co": self.co, "lel": self.lel, "nh3": self.nh3, "o2": self.o2,
                "hr": self.hr, "spo2": self.spo2}


@dataclass
class Downlink:
    node_id: int
    seq: int
    cmd: int
    threat: int
    seconds_left: int  # 65535 = no limit
    exit_id: int = NO_EXIT  # safest exit chosen by the gateway

    def encode(self, key: bytes) -> bytes:
        payload = _DOWN.pack(VERSION, self.node_id & 0xFF, self.seq & 0xFFFF,
                             self.cmd & 0xFF, self.threat & 0xFF, self.exit_id & 0xFF,
                             max(0, min(65535, int(self.seconds_left))))
        return _seal(payload, key)

    @classmethod
    def decode(cls, raw: bytes, key: bytes) -> "Downlink":
        p = _open(raw, key, _DOWN.size)
        ver, nid, seq, cmd, threat, exit_id, secs = _DOWN.unpack(p)
        if ver != VERSION:
            raise PacketError(f"unknown version {ver}")
        return cls(nid, seq, cmd, threat, secs, exit_id)
