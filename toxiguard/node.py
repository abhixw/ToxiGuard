"""Virtual soldier node: the software stand-in for the ESP32 wearable.

It moves around the area, breathes the gas field (true physiology), reads it
through imperfect sensors (noise, per-unit calibration drift, response lag,
warm-up), raises a local alarm on hard limits even without the gateway
(autonomous protection), and talks to the gateway with binary LoRa packets.
"""

from __future__ import annotations

import math
import random

from . import config as C
from . import packet as P
from .exposure import Exposure
from .world import World

CALLSIGNS = ["ALPHA", "BRAVO", "CHARLIE", "DELTA", "ECHO", "FOXTROT", "GOLF", "HOTEL"]


def callsign(i: int) -> str:
    return f"{CALLSIGNS[i % len(CALLSIGNS)]}-{i // len(CALLSIGNS) + 1}"


class VirtualSoldier:
    # modes: patrol | evacuate | extracted | down
    def __init__(self, node_id: int, world: World, rng: random.Random, t0: float = 0.0,
                 key: bytes = C.NETWORK_KEY, autonomous: bool = True):
        self.id = node_id
        self.callsign = callsign(node_id - 1)
        self.world = world
        self.rng = rng
        self.key = key
        self.autonomous = autonomous
        zx0, zy0, zx1, zy1 = world.patrol_zone
        self.x, self.y = rng.uniform(zx0, zx1), rng.uniform(zy0, zy1)
        self.waypoint = self._new_waypoint()
        self.mode = "patrol"
        self.truth = Exposure()
        self.true_gas = world.sample(self.x, self.y, t0)
        # sensors
        self.drift = {g: rng.uniform(0.95, 1.05) for g in ("co", "lel", "nh3")}
        self.o2_offset = rng.uniform(-0.15, 0.15)
        self.sensed = dict(self.true_gas)
        self.power_on_t = t0
        # vitals
        self.hr_base = rng.uniform(68, 86)
        self.hr, self.spo2 = self.hr_base, 98.0
        self.battery = rng.uniform(70, 100)
        # radio
        self.seq = rng.randrange(0, 65535)
        self.radio_enabled = True
        self.next_report_t = t0
        self.local_alarm = False
        self.alarm_reason: str | None = None
        self.exit_id: int | None = None       # set by the gateway; None = nearest
        ang, rad = node_id * 2.39996, 3.0 + 2.0 * (node_id % 4)   # spread out at the rally point
        self.rally_offset = (rad * math.cos(ang), rad * math.sin(ang))
        self.display = {"threat": 0, "seconds_left": None, "cmd": None, "exit": None, "t": None}
        self.last_downlink_t: float | None = None

    # ------------------------------------------------------------ movement
    def _new_waypoint(self) -> tuple[float, float]:
        zx0, zy0, zx1, zy1 = self.world.patrol_zone
        return self.rng.uniform(zx0, zx1), self.rng.uniform(zy0, zy1)

    def _exit_index(self) -> int:
        if self.exit_id is not None:
            return self.exit_id
        return min(range(len(C.EXITS)), key=lambda i: math.dist(C.EXITS[i], (self.x, self.y)))

    @property
    def moving(self) -> bool:
        if self.mode == "extracted":
            return math.dist(self._rally(), (self.x, self.y)) > 0.01
        return self.mode in ("patrol", "evacuate")

    def _move(self, dt: float) -> None:
        if self.mode == "patrol":
            target, speed = self.waypoint, C.WALK_SPEED
        elif self.mode == "evacuate":
            target, speed = C.EXITS[self._exit_index()], C.EVAC_SPEED
        elif self.mode == "extracted":
            target, speed = self._rally(), C.WALK_SPEED
            if math.dist(target, (self.x, self.y)) < 0.01:
                return
        else:
            return
        dx, dy = target[0] - self.x, target[1] - self.y
        d = math.hypot(dx, dy)
        step = speed * dt
        if d <= step:
            self.x, self.y = target
            if self.mode == "patrol":
                self.waypoint = self._new_waypoint()
            elif self.mode == "evacuate":
                self.mode = "extracted"
        else:
            self.x += dx / d * step
            self.y += dy / d * step

    def _rally(self) -> tuple[float, float]:
        rx, ry = C.RALLY_POINTS[self._exit_index()]
        return rx + self.rally_offset[0], ry + self.rally_offset[1]

    def evacuate(self) -> None:
        if self.mode == "patrol":
            self.mode = "evacuate"

    def all_clear(self) -> None:
        self.exit_id = None
        if self.mode in ("evacuate", "extracted"):
            self.mode = "patrol"
            self.waypoint = self._new_waypoint()
        self.local_alarm = False
        self.alarm_reason = None

    # ------------------------------------------------------------ physics
    def step(self, t: float, dt: float) -> None:
        self._move(dt)
        g = self.world.sample(self.x, self.y, t)
        self.true_gas = g
        if self.mode != "down":
            self.truth.update(dt, g["co"], g["o2"], g["nh3"], self.moving)
            if self.truth.incapacitated:
                self.mode = "down"
        else:
            self.truth.update(dt, g["co"], g["o2"], g["nh3"], False)

        # sensors: first-order lag (electrochemical T90 ~ 20 s) + drift + noise
        k = 1 - math.exp(-dt / 8.0)
        for gas in ("co", "lel", "nh3"):
            self.sensed[gas] += (g[gas] * self.drift[gas] - self.sensed[gas]) * k
        self.sensed["o2"] += (g["o2"] + self.o2_offset - self.sensed["o2"]) * k

        # vitals. NOTE: pulse oximeters cannot see CO poisoning (COHb reads as
        # oxygenated), so SpO2 only reacts to low O2. CO is tracked via dose.
        hypoxic = max(0.0, 19.5 - g["o2"])
        target_hr = (self.hr_base + (18 if self.mode == "evacuate" else 8 if self.moving else 0)
                     + 0.9 * self.truth.cohb + 6 * hypoxic)
        if self.mode == "down":
            target_hr = self.hr_base + 25 + 0.5 * self.truth.cohb
        self.hr += (target_hr - self.hr) * (1 - math.exp(-dt / 20.0))
        self.spo2 = max(55.0, min(99.0, 98.0 - 2.4 * hypoxic))
        self.battery = max(0.0, self.battery - dt * 0.0015)

        # autonomous protection: hard limits checked on the node itself
        if self.autonomous and not self.warming_up(t):
            r = self.sensed
            reason = None
            if r["co"] >= C.NODE_ALARM["co"]:
                reason = "CO"
            elif r["lel"] >= C.NODE_ALARM["lel"]:
                reason = "CH4 %LEL"
            elif r["nh3"] >= C.NODE_ALARM["nh3"]:
                reason = "NH3"
            elif r["o2"] <= C.NODE_ALARM["o2_low"]:
                reason = "LOW O2"
            if reason and not self.local_alarm:
                self.local_alarm, self.alarm_reason = True, reason
                self.next_report_t = t  # report immediately
                self.evacuate()

    def warming_up(self, t: float) -> bool:
        return t - self.power_on_t < C.SENSOR_WARMUP_S

    def sensor_readings(self) -> dict:
        r = self.rng
        s = self.sensed
        return {
            "co": max(0.0, s["co"] + r.gauss(0, 1.0 + 0.03 * s["co"])),
            "lel": max(0.0, s["lel"] + r.gauss(0, 0.4 + 0.02 * s["lel"])),
            "nh3": max(0.0, s["nh3"] + r.gauss(0, 0.5 + 0.03 * s["nh3"])),
            "o2": max(0.0, s["o2"] + r.gauss(0, 0.05)),
            "hr": self.hr + r.gauss(0, 2.0),
            "spo2": min(100.0, self.spo2 + r.gauss(0, 0.6)),
        }

    # ------------------------------------------------------------ radio
    def due(self, t: float) -> bool:
        return self.radio_enabled and self.battery > 0 and t >= self.next_report_t

    def make_uplink(self, t: float) -> bytes:
        self.next_report_t = max(self.next_report_t + C.REPORT_INTERVAL, t + 1.0)
        self.seq = (self.seq + 1) & 0xFFFF
        flags = 0
        if self.local_alarm:
            flags |= P.F_LOCAL_ALARM
        if self.warming_up(t):
            flags |= P.F_WARMUP
        if self.mode == "down":       # accelerometer no-motion detection
            flags |= P.F_MAN_DOWN
        if self.mode in ("evacuate", "extracted"):
            flags |= P.F_EVACUATING
        if self.battery < 15:
            flags |= P.F_LOW_BATTERY
        r = self.sensor_readings()
        return P.Uplink(self.id, self.seq, flags, r["co"], r["lel"], r["nh3"], r["o2"],
                        r["hr"], r["spo2"], self.x, self.y, self.battery).encode(self.key)

    def receive(self, raw: bytes, t: float) -> None:
        try:
            d = P.Downlink.decode(raw, self.key)
        except P.PacketError:
            return
        if d.node_id != self.id:
            return
        self.last_downlink_t = t
        exit_id = None if d.exit_id >= len(C.EXITS) else d.exit_id
        self.display = {"threat": d.threat,
                        "seconds_left": None if d.seconds_left == 65535 else d.seconds_left,
                        "cmd": d.cmd, "exit": exit_id, "t": t}
        if exit_id is not None and self.mode == "evacuate":
            self.exit_id = exit_id        # re-route to the exit the gateway says is safest
        if d.cmd == P.CMD_EVACUATE:
            self.evacuate()
            if exit_id is not None:
                self.exit_id = exit_id
        elif d.cmd == P.CMD_ALL_CLEAR:
            self.all_clear()

    def to_dict(self) -> dict:
        return {"x": round(self.x, 1), "y": round(self.y, 1), "mode": self.mode,
                "cohb": round(self.truth.cohb, 1), "hypoxia": round(self.truth.hypoxia, 2),
                "gas": {k: round(v, 2) for k, v in self.true_gas.items()},
                "radio_enabled": self.radio_enabled, "local_alarm": self.local_alarm,
                "alarm_reason": self.alarm_reason, "display": self.display,
                "exit_id": self.exit_id}
