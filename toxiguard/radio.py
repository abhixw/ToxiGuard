"""Simulated LoRa channel.

Models what matters for the system design: time-on-air (from the Semtech
SX127x formula), TDMA slot capacity, distance-based path loss with shadowing,
random loss and occasional bit corruption. Swap this class for a serial/LoRa
gateway adapter to run against real hardware.
"""

from __future__ import annotations

import math
import random
from collections import deque

from . import config as C
from .packet import DOWNLINK_LEN, UPLINK_LEN


def time_on_air(payload_len: int, sf: int = C.LORA_SF, bw: float = C.LORA_BW_HZ,
                cr: int = C.LORA_CR, preamble: int = C.LORA_PREAMBLE,
                crc: bool = True, explicit_header: bool = True) -> float:
    """Seconds on air for one LoRa packet."""
    t_sym = (2 ** sf) / bw
    de = 1 if t_sym > 0.016 else 0          # low data-rate optimisation
    ih = 0 if explicit_header else 1
    num = 8 * payload_len - 4 * sf + 28 + 16 * int(crc) - 20 * ih
    n_payload = 8 + max(math.ceil(num / (4 * (sf - 2 * de))) * (cr + 4), 0)
    return (preamble + 4.25 + n_payload) * t_sym


UPLINK_AIRTIME = time_on_air(UPLINK_LEN)
DOWNLINK_AIRTIME = time_on_air(DOWNLINK_LEN)
SLOT_S = UPLINK_AIRTIME + DOWNLINK_AIRTIME + 2 * C.TDMA_GUARD_S


def tdma_capacity(cycle_s: float = C.REPORT_INTERVAL) -> int:
    """How many nodes fit in one reporting cycle on one channel."""
    return int(cycle_s // SLOT_S)


def min_cycle_for(n_nodes: int) -> float:
    return n_nodes * SLOT_S


class LoRaChannel:
    def __init__(self, rng: random.Random | None = None):
        self.rng = rng or random.Random()
        self.stats = {"tx": 0, "delivered": 0, "lost": 0, "corrupted": 0}
        self._airtime = deque()  # (sim_t, seconds)

    def rssi(self, a: tuple[float, float], b: tuple[float, float]) -> float:
        d = max(1.0, math.dist(a, b))
        fspl_1m = 20 * math.log10(C.LORA_FREQ_MHZ) - 27.55   # free-space loss at 1 m
        pl = fspl_1m + 10 * C.PATH_LOSS_EXPONENT * math.log10(d)
        return C.LORA_TX_DBM - pl + self.rng.gauss(0, C.SHADOWING_SIGMA_DB)

    def transmit(self, raw: bytes, src: tuple[float, float], dst: tuple[float, float],
                 t: float) -> tuple[bytes | None, float]:
        """Send raw bytes. Returns (bytes received or None if lost, rssi)."""
        self.stats["tx"] += 1
        self._airtime.append((t, time_on_air(len(raw))))
        rssi = self.rssi(src, dst)
        if rssi < C.LORA_SENSITIVITY_DBM or self.rng.random() < C.BASE_LOSS_PROB:
            self.stats["lost"] += 1
            return None, rssi
        if self.rng.random() < C.CORRUPTION_PROB:
            buf = bytearray(raw)
            buf[self.rng.randrange(len(buf))] ^= 1 << self.rng.randrange(8)
            self.stats["corrupted"] += 1
            return bytes(buf), rssi
        self.stats["delivered"] += 1
        return raw, rssi

    def utilization(self, t: float, window: float = 60.0) -> float:
        """Fraction of the last `window` seconds the channel was busy."""
        while self._airtime and self._airtime[0][0] < t - window:
            self._airtime.popleft()
        return sum(a for _, a in self._airtime) / window

    def summary(self, t: float, n_nodes: int) -> dict:
        return {
            "freq_mhz": C.LORA_FREQ_MHZ, "sf": C.LORA_SF, "bw_khz": C.LORA_BW_HZ / 1000,
            "uplink_bytes": UPLINK_LEN, "downlink_bytes": DOWNLINK_LEN,
            "uplink_airtime_ms": round(UPLINK_AIRTIME * 1000, 1),
            "downlink_airtime_ms": round(DOWNLINK_AIRTIME * 1000, 1),
            "slot_ms": round(SLOT_S * 1000, 1),
            "cycle_s": C.REPORT_INTERVAL,
            "capacity_nodes": tdma_capacity(),
            "cycle_needed_for_70_s": round(min_cycle_for(70), 1),
            "nodes": n_nodes,
            "utilization": round(self.utilization(t), 3),
            **self.stats,
        }
