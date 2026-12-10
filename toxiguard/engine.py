"""Gateway / command-post engine (the Raspberry Pi's job).

For every uplink: verify CRC + MAC, reject replays, update the per-soldier
exposure estimate, compute the survival timer, apply the safety rules, ask the
ML model what the threat will be in ML_HORIZON_S, raise alerts, and answer with
a downlink (status for the wearable display, or an evacuation order).

Safety principles:
* rules are the floor; ML can only raise the threat level, never lower it
* no data is never shown as SAFE: silent nodes go STALE then OFFLINE
* exposure keeps accumulating at the last known concentration while silent
"""

from __future__ import annotations

import math
from collections import deque
from dataclasses import dataclass, field

from . import config as C
from . import packet as P
from .exposure import INF, Exposure, rule_threat

FEATURES = ["co", "lel", "nh3", "o2", "hr", "spo2",
            "d_co", "d_lel", "d_nh3", "d_o2",          # trend over ~1 min (per minute)
            "ds_co", "ds_lel", "ds_nh3", "ds_o2",      # trend over ~15 s (per minute)
            "cohb", "hypoxia", "nh3_dose", "minutes", "rule"]
GASES4 = ("co", "lel", "nh3", "o2")
MINUTES_CAP = 120.0


@dataclass
class Alert:
    id: int
    t: float
    node_id: int | None
    severity: str          # info | warning | critical
    kind: str
    message: str
    acked: bool = False

    def to_dict(self) -> dict:
        return {"id": self.id, "t": round(self.t, 1), "node_id": self.node_id,
                "severity": self.severity, "kind": self.kind, "message": self.message,
                "acked": self.acked}


@dataclass
class NodeTrack:
    node_id: int
    callsign: str
    last_t: float = -INF
    last_seq: int | None = None
    rx: int = 0
    lost: int = 0
    rssi: float | None = None
    readings: dict | None = None
    flags: int = 0
    x: float = 0.0
    y: float = 0.0
    battery: float = 100.0
    exposure: Exposure = field(default_factory=Exposure)
    exposure_t: float | None = None
    history: deque = field(default_factory=lambda: deque(maxlen=360))
    window: deque = field(default_factory=lambda: deque(maxlen=12))
    minutes: float = INF
    limiting: str | None = None
    rule: int = C.SAFE
    ml: int | None = None
    ml_probs: list | None = None
    threat: int = C.SAFE
    link: str = "WAITING"          # WAITING | ONLINE | STALE | OFFLINE
    alerted_level: int = C.SAFE
    evac_ordered: bool = False
    evac_pending: bool = False
    clear_pending: bool = False
    flags_seen: int = 0
    downlink_seq: int = 0
    ml_alerted: bool = False
    moving: bool = True
    exit_id: int | None = None

    def has(self, flag: int) -> bool:
        return bool(self.flags & flag)

    @property
    def state(self) -> str:
        if self.has(P.F_MAN_DOWN):
            return "DOWN"
        if self.has(P.F_EVACUATING):
            outside = not (0 <= self.x <= C.AREA_W and 0 <= self.y <= C.AREA_H)
            near_exit = min(math.dist(e, (self.x, self.y)) for e in C.EXITS) < 3.0
            return "EXTRACTED" if outside or near_exit else "EVACUATING"
        if self.has(P.F_WARMUP):
            return "WARMUP"
        return "ACTIVE" if self.readings else "WAITING"

    def features(self) -> list[float]:
        r = self.readings
        m = min(self.minutes, MINUTES_CAP)
        return ([r["co"], r["lel"], r["nh3"], r["o2"], r["hr"], r["spo2"]]
                + self._rates(len(self.window)) + self._rates(4)
                + [self.exposure.cohb, self.exposure.hypoxia, self.exposure.nh3_dose,
                   m, float(self.rule)])

    def _rates(self, n: int) -> list[float]:
        """Per-minute change of each gas over the last n reports."""
        w = list(self.window)[-n:]
        if len(w) < 2:
            return [0.0] * len(GASES4)
        (t0, r0), (t1, r1) = w[0], w[-1]
        span = max(t1 - t0, 1e-6) / 60.0
        return [(r1[g] - r0[g]) / span for g in GASES4]

    def action(self) -> str:
        st = self.state
        if self.link == "OFFLINE":
            return "No contact: send a team to the last known position"
        if st == "DOWN":
            return C.THREAT_ACTIONS[C.EXTREME]
        if st == "EXTRACTED":
            return "Extracted: hold at rally point until all clear"
        exit_txt = "" if self.exit_id is None else f" via EXIT {self.exit_id + 1}"
        if st == "EVACUATING" and self.threat < C.HIGH:
            return f"Evacuating{exit_txt}"
        if self.threat >= C.HIGH:
            return C.THREAT_ACTIONS[self.threat] + exit_txt
        return C.THREAT_ACTIONS[self.threat]

    def to_dict(self, t: float) -> dict:
        r = self.readings or {}
        return {
            "id": self.node_id, "callsign": self.callsign,
            "link": self.link, "state": self.state,
            "last_seen_s": None if self.last_t == -INF else round(t - self.last_t, 1),
            "rssi": None if self.rssi is None else round(self.rssi, 1),
            "rx": self.rx, "lost": self.lost, "battery": round(self.battery),
            "x": round(self.x, 1), "y": round(self.y, 1),
            "readings": {k: round(v, 2) for k, v in r.items()},
            "cohb": round(self.exposure.cohb, 1),
            "hypoxia": round(self.exposure.hypoxia, 2),
            "nh3_dose": round(self.exposure.nh3_dose, 2),
            "minutes_remaining": None if self.minutes == INF else round(self.minutes, 2),
            "limiting": self.limiting,
            "threat": self.threat, "threat_name": C.THREAT_LEVELS[self.threat],
            "threat_rule": self.rule, "threat_ml": self.ml,
            "ml_probs": self.ml_probs,
            "action": self.action(),
            "evac_ordered": self.evac_ordered, "exit_id": self.exit_id,
            "local_alarm": self.has(P.F_LOCAL_ALARM),
            "man_down": self.has(P.F_MAN_DOWN),
            "low_battery": self.has(P.F_LOW_BATTERY),
        }


class CommandEngine:
    def __init__(self, model=None, key: bytes = C.NETWORK_KEY, storage=None,
                 record: bool = False, auto_evacuate: bool = True):
        self.model = model
        self.key = key
        self.storage = storage
        self.record = record
        self.auto_evacuate = auto_evacuate
        self.tracks: dict[int, NodeTrack] = {}
        self.alerts: list[Alert] = []
        self._alert_id = 1
        self.rows: list[tuple] = []        # (node_id, t, features, rule) when record=True
        self.stats = {"accepted": 0, "crc_errors": 0, "auth_failures": 0,
                      "replays": 0, "malformed": 0}
        self._last_security_alert = -INF

    # ------------------------------------------------------------ registry
    def register(self, node_id: int, callsign: str) -> NodeTrack:
        tr = self.tracks.get(node_id)
        if tr is None:
            tr = self.tracks[node_id] = NodeTrack(node_id, callsign)
        return tr

    def alert(self, t: float, node_id: int | None, severity: str, kind: str, msg: str) -> Alert:
        a = Alert(self._alert_id, t, node_id, severity, kind, msg)
        self._alert_id += 1
        self.alerts.append(a)
        if len(self.alerts) > 500:
            self.alerts = self.alerts[-500:]
        if self.storage:
            self.storage.log_alert(a)
        return a

    def _name(self, tr: NodeTrack) -> str:
        return tr.callsign

    # ------------------------------------------------------------ exposure
    def _integrate(self, tr: NodeTrack, t: float) -> None:
        """Advance the exposure estimate to t, holding the last known readings."""
        if tr.readings is None:
            return
        if tr.exposure_t is not None and t > tr.exposure_t:
            r = tr.readings
            tr.exposure.update(t - tr.exposure_t, r["co"], r["o2"], r["nh3"],
                               active=tr.moving and not tr.has(P.F_MAN_DOWN))
        tr.exposure_t = t

    def _assess(self, tr: NodeTrack, t: float) -> None:
        r = tr.readings
        active = tr.moving and not tr.has(P.F_MAN_DOWN)
        tr.minutes, tr.limiting = tr.exposure.minutes_remaining(r["co"], r["o2"], r["nh3"], active)
        tr.rule = rule_threat(r, tr.exposure, tr.minutes, tr.has(P.F_MAN_DOWN))
        feats = tr.features()
        tr.ml, tr.ml_probs = None, None
        if self.model is not None:
            tr.ml, tr.ml_probs = self.model.predict_level(feats)
        level = max(tr.rule, tr.ml if tr.ml is not None else 0)
        if tr.link == "OFFLINE":
            level = max(level, C.MODERATE)
        tr.threat = level
        if self.record:
            self.rows.append((tr.node_id, t, feats, tr.rule))
        self._threat_alerts(tr, t)

    def _threat_alerts(self, tr: NodeTrack, t: float) -> None:
        lvl = tr.threat
        if lvl >= C.MODERATE and lvl > tr.alerted_level:
            sev = "warning" if lvl == C.MODERATE else "critical"
            timer = "" if tr.minutes == INF else f", {fmt_mmss(tr.minutes)} to limit ({tr.limiting})"
            self.alert(t, tr.node_id, sev, "threat",
                       f"{self._name(tr)}: {C.THREAT_LEVELS[lvl]}{timer}")
            tr.alerted_level = lvl
        elif lvl <= C.LOW and tr.alerted_level >= C.MODERATE:
            tr.alerted_level = lvl
            self.alert(t, tr.node_id, "info", "threat", f"{self._name(tr)}: back to {C.THREAT_LEVELS[lvl]}")
        if tr.ml is not None and tr.ml >= C.HIGH and tr.ml > tr.rule:
            if not tr.ml_alerted:
                tr.ml_alerted = True
                self.alert(t, tr.node_id, "warning", "prediction",
                           f"{self._name(tr)}: model predicts {C.THREAT_LEVELS[tr.ml]} within "
                           f"{int(C.ML_HORIZON_S)} s (readings now {C.THREAT_LEVELS[tr.rule]})")
        elif tr.rule < C.HIGH and (tr.ml is None or tr.ml < C.HIGH):
            tr.ml_alerted = False
        if (self.auto_evacuate and lvl >= C.AUTO_EVACUATE_AT and not tr.evac_ordered
                and tr.state not in ("DOWN", "EXTRACTED")):
            self.order_evacuation(tr.node_id, t, reason=f"auto: {C.THREAT_LEVELS[lvl]}")

    # ------------------------------------------------------------ packets
    def on_uplink(self, raw: bytes, rssi: float, t: float) -> bytes | None:
        """Process one received packet; returns the downlink reply (or None)."""
        try:
            up = P.Uplink.decode(raw, self.key)
        except P.CRCError:
            self.stats["crc_errors"] += 1
            return None
        except P.AuthError:
            self.stats["auth_failures"] += 1
            self._security_alert(t, "Rejected packet with invalid signature (possible spoofing)")
            return None
        except P.PacketError:
            self.stats["malformed"] += 1
            return None

        tr = self.tracks.get(up.node_id) or self.register(up.node_id, f"NODE-{up.node_id}")
        if tr.last_seq is not None:
            diff = (up.seq - tr.last_seq) & 0xFFFF
            if diff == 0 or diff > 0x8000:
                self.stats["replays"] += 1
                self._security_alert(t, f"Rejected replayed/duplicate packet for {tr.callsign}")
                return None
            tr.lost += diff - 1
        self.stats["accepted"] += 1

        self._integrate(tr, t)           # close out exposure with previous readings
        old_flags = tr.flags
        tr.last_seq, tr.last_t, tr.rssi, tr.rx = up.seq, t, rssi, tr.rx + 1
        tr.moving = tr.readings is None or math.dist((up.x, up.y), (tr.x, tr.y)) > 0.5
        tr.readings, tr.flags = up.readings(), up.flags
        tr.x, tr.y, tr.battery = up.x, up.y, up.battery
        if tr.exposure_t is None:
            tr.exposure_t = t
        tr.window.append((t, tr.readings))
        if tr.link in ("STALE", "OFFLINE"):
            self.alert(t, tr.node_id, "info", "link", f"{tr.callsign}: contact restored")
        tr.link = "ONLINE"
        self._flag_alerts(tr, old_flags, t)
        if tr.clear_pending:
            if not tr.has(P.F_EVACUATING):
                tr.clear_pending = False      # node confirmed the all-clear
        elif tr.has(P.F_EVACUATING):
            tr.evac_pending = False           # node confirmed (or self-evacuated)
            tr.evac_ordered = True
        self._assess(tr, t)
        tr.history.append({
            "t": round(t, 1), **{k: round(v, 2) for k, v in tr.readings.items()},
            "cohb": round(tr.exposure.cohb, 2),
            "minutes": None if tr.minutes == INF else round(tr.minutes, 2),
            "threat": tr.threat, "rule": tr.rule, "ml": tr.ml,
        })
        if self.storage:
            self.storage.log_reading(t, tr)
        return self._downlink(tr)

    def _flag_alerts(self, tr: NodeTrack, old: int, t: float) -> None:
        new = tr.flags & ~old
        if new & P.F_MAN_DOWN:
            self.alert(t, tr.node_id, "critical", "man_down",
                       f"{tr.callsign}: MAN DOWN at ({tr.x:.0f}, {tr.y:.0f}) - rescue required")
        if new & P.F_LOCAL_ALARM:
            self.alert(t, tr.node_id, "critical", "local_alarm",
                       f"{tr.callsign}: wearable hit a hard limit and is self-evacuating")
        if new & P.F_LOW_BATTERY:
            self.alert(t, tr.node_id, "warning", "battery", f"{tr.callsign}: low battery")

    def _security_alert(self, t: float, msg: str) -> None:
        if t - self._last_security_alert >= 30:
            self._last_security_alert = t
            self.alert(t, None, "warning", "security", msg)

    def _downlink(self, tr: NodeTrack) -> bytes:
        if tr.evac_pending:
            cmd = P.CMD_EVACUATE
        elif tr.clear_pending:
            cmd = P.CMD_ALL_CLEAR
        else:
            cmd = P.CMD_STATUS
        secs = 65535 if tr.minutes == INF else int(min(tr.minutes * 60, 65534))
        tr.downlink_seq = (tr.downlink_seq + 1) & 0xFFFF
        if tr.state != "EXTRACTED":
            tr.exit_id = self.safest_exit(tr)
        return P.Downlink(tr.node_id, tr.downlink_seq, cmd, tr.threat, secs,
                          tr.exit_id).encode(self.key)

    def exit_costs(self, tr: NodeTrack) -> list[float]:
        """Cost of each exit = route length + penalty for gas reported along the route.

        Every soldier's latest readings form a live map of where the gas is, so
        nobody is routed through the plume just because that exit is nearest.
        The soldier's own reading is left out: it sits at the start of every
        route and would not change the choice.
        """
        reports = []
        for o in self.tracks.values():
            if o is tr or o.readings is None or o.link == "OFFLINE":
                continue
            h = hazard_index(o.readings)
            if h > 0.05:
                reports.append(((o.x, o.y), h))
        me = (tr.x, tr.y)
        costs = []
        for ex in C.EXITS:
            danger = 0.0
            for p, h in reports:
                d, ahead = _seg_dist(p, me, ex)
                d = min(d, math.dist(p, ex))
                # gas behind the soldier (relative to this route) matters much less
                danger += h * (1.0 if ahead else 0.25) * math.exp(-d * d / (2 * 25.0 ** 2))
            costs.append(math.dist(ex, me) + 400.0 * danger)
        return costs

    def safest_exit(self, tr: NodeTrack) -> int:
        costs = self.exit_costs(tr)
        best = min(range(len(costs)), key=costs.__getitem__)
        cur = tr.exit_id
        # hysteresis: only re-route when the new exit is clearly better,
        # otherwise a soldier can dither between two exits inside the plume
        if cur is not None and cur != best and costs[best] > 0.7 * costs[cur]:
            return cur
        return best

    # ------------------------------------------------------------ commands
    def order_evacuation(self, node_id: int | None, t: float, reason: str = "commander") -> int:
        n = 0
        for tr in self.tracks.values():
            if node_id is not None and tr.node_id != node_id:
                continue
            if tr.state in ("DOWN", "EXTRACTED") or tr.evac_ordered:
                continue
            tr.evac_ordered, tr.evac_pending, tr.clear_pending = True, True, False
            n += 1
            self.alert(t, tr.node_id, "info", "evacuation",
                       f"{tr.callsign}: evacuation ordered ({reason})")
        return n

    def all_clear(self, node_id: int | None, t: float) -> int:
        n = 0
        for tr in self.tracks.values():
            if node_id is not None and tr.node_id != node_id:
                continue
            tr.evac_ordered, tr.evac_pending, tr.clear_pending = False, False, True
            tr.alerted_level = C.SAFE
            n += 1
        if n:
            self.alert(t, node_id, "info", "evacuation",
                       "All clear sent" + ("" if node_id is None else f" to node {node_id}"))
        return n

    def ack(self, alert_id: int) -> bool:
        for a in self.alerts:
            if a.id == alert_id:
                a.acked = True
                return True
        return False

    # ------------------------------------------------------------ clock
    def tick(self, t: float) -> None:
        for tr in self.tracks.values():
            if tr.readings is None:
                continue
            self._integrate(tr, t)
            silent = t - tr.last_t
            if silent >= C.OFFLINE_AFTER and tr.link != "OFFLINE":
                tr.link = "OFFLINE"
                self.alert(t, tr.node_id, "critical", "link",
                           f"{tr.callsign}: LOST CONTACT - last seen ({tr.x:.0f}, {tr.y:.0f}), "
                           f"{int(silent)} s ago")
            elif C.STALE_AFTER <= silent < C.OFFLINE_AFTER and tr.link == "ONLINE":
                tr.link = "STALE"
                self.alert(t, tr.node_id, "warning", "link", f"{tr.callsign}: no data for {int(silent)} s")
            if tr.link in ("STALE", "OFFLINE"):
                self._assess(tr, t)      # timer keeps running on last known exposure

    def snapshot(self, t: float) -> dict:
        return {
            "soldiers": [tr.to_dict(t) for tr in sorted(self.tracks.values(), key=lambda x: x.node_id)],
            "alerts": [a.to_dict() for a in self.alerts[-60:]][::-1],
            "unacked_critical": sum(1 for a in self.alerts if a.severity == "critical" and not a.acked),
            "gateway_stats": dict(self.stats),
        }


def _seg_dist(p, a, b) -> tuple[float, bool]:
    """(distance from point p to segment a-b, whether p lies ahead of a towards b)."""
    ax, ay = a
    dx, dy = b[0] - ax, b[1] - ay
    L2 = dx * dx + dy * dy
    if L2 == 0:
        return math.dist(p, a), True
    u_raw = ((p[0] - ax) * dx + (p[1] - ay) * dy) / L2
    u = max(0.0, min(1.0, u_raw))
    return math.dist(p, (ax + u * dx, ay + u * dy)), u_raw > 0


def hazard_index(r: dict) -> float:
    """0..1 summary of how dangerous a set of readings is (for routing / heat map)."""
    return max(0.0, min(1.0, max(r["co"] / 400, r["lel"] / 50, r["nh3"] / 300,
                                 (C.O2_NORMAL - r["o2"]) / 8.0)))


def fmt_mmss(minutes: float) -> str:
    if minutes == INF:
        return "--:--"
    s = int(round(minutes * 60))
    return f"{s // 60:02d}:{s % 60:02d}"
