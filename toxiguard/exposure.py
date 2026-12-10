"""Exposure / dose tracking and the survival timer.

The survival timer is the time until a soldier is expected to become unable to
self-evacuate, given everything they have breathed so far and the current
concentrations. It is the minimum over three mechanisms:

* CO      -> carboxyhaemoglobin (COHb) builds up; limit COHB_INCAPACITATION %
* low O2  -> fraction of the time-to-incapacitation used up (methane etc.
             displace oxygen)
* NH3     -> Haber's-rule dose (concentration x time) against an IDLH budget

Methane has no timer of its own: its immediate danger is explosion (% LEL) and
oxygen displacement, which the O2 term covers. % LEL feeds the threat rules.
"""

from __future__ import annotations

import math
from dataclasses import dataclass

from . import config as C

INF = float("inf")


def hypoxia_minutes(o2: float) -> float:
    """Minutes to incapacitation at this O2 %, or INF if not incapacitating."""
    table = C.HYPOXIA_TABLE
    if o2 >= table[-1][0]:
        return INF
    if o2 <= table[0][0]:
        return table[0][1]
    for (x0, y0), (x1, y1) in zip(table, table[1:]):
        if x0 <= o2 <= x1:
            f = (o2 - x0) / (x1 - x0)  # interpolate in log-time
            return math.exp(math.log(y0) + f * (math.log(y1) - math.log(y0)))
    return INF


@dataclass
class Exposure:
    cohb: float = C.COHB_BASELINE   # %
    hypoxia: float = 0.0            # fraction of incapacitating hypoxic dose
    nh3_dose: float = 0.0           # fraction of NH3 dose budget

    def update(self, dt_s: float, co: float, o2: float, nh3: float, active: bool) -> None:
        dt = dt_s / 60.0
        # CO uptake / washout (first order towards equilibrium)
        eq = C.COHB_BASELINE + C.COHB_PER_PPM * max(co, 0.0)
        tau = C.COHB_TAU_ACTIVE_MIN if active else C.COHB_TAU_REST_MIN
        self.cohb = eq + (self.cohb - eq) * math.exp(-dt / tau)
        # Hypoxia
        t_inc = hypoxia_minutes(o2)
        if t_inc < INF:
            self.hypoxia += dt / t_inc
        else:
            self.hypoxia = max(0.0, self.hypoxia - dt / C.HYPOXIA_RECOVERY_MIN)
        # Ammonia
        if nh3 > C.NH3_NO_EFFECT_PPM:
            self.nh3_dose += nh3 * dt / C.NH3_BUDGET_PPM_MIN
        else:
            self.nh3_dose = max(0.0, self.nh3_dose - dt / C.NH3_RECOVERY_MIN)

    @property
    def incapacitated(self) -> bool:
        return (self.cohb >= C.COHB_INCAPACITATION
                or self.hypoxia >= 1.0 or self.nh3_dose >= 1.0)

    def minutes_remaining(self, co: float, o2: float, nh3: float,
                          active: bool) -> tuple[float, str | None]:
        """(minutes until incapacitation at current conditions, limiting factor)."""
        best, why = INF, None
        # CO
        if self.cohb >= C.COHB_INCAPACITATION:
            return 0.0, "co"
        eq = C.COHB_BASELINE + C.COHB_PER_PPM * max(co, 0.0)
        if eq > C.COHB_INCAPACITATION:
            tau = C.COHB_TAU_ACTIVE_MIN if active else C.COHB_TAU_REST_MIN
            t = -tau * math.log((eq - C.COHB_INCAPACITATION) / (eq - self.cohb))
            if t < best:
                best, why = t, "co"
        # O2
        t_inc = hypoxia_minutes(o2)
        if t_inc < INF:
            t = max(0.0, 1.0 - self.hypoxia) * t_inc
            if t < best:
                best, why = t, "o2"
        # NH3
        if nh3 > C.NH3_NO_EFFECT_PPM:
            t = max(0.0, 1.0 - self.nh3_dose) * C.NH3_BUDGET_PPM_MIN / nh3
            if t < best:
                best, why = t, "nh3"
        return best, why


def rule_threat(r: dict, exp: Exposure, minutes: float, man_down: bool = False) -> int:
    """Deterministic threat level from current readings + exposure state.

    r: dict with co, lel, nh3, o2, hr, spo2.
    This is the safety floor: the ML model may raise the level, never lower it.
    """
    co, lel, nh3, o2 = r["co"], r["lel"], r["nh3"], r["o2"]
    spo2, hr = r.get("spo2", 98), r.get("hr", 80)

    if man_down or exp.incapacitated or minutes < 2 or lel >= 50 or o2 < 10:
        return C.EXTREME
    if minutes < 5 or lel >= 25 or o2 < 14 or spo2 < 85:
        return C.CRITICAL
    if minutes < 15 or lel >= 20 or o2 < 16 or co >= 200 or nh3 >= 150 or spo2 < 90:
        return C.HIGH
    if (minutes < 30 or lel >= 10 or o2 < 19.5 or co >= 100 or nh3 >= 50
            or exp.cohb >= 10 or hr >= 160):
        return C.MODERATE
    if co >= 35 or nh3 >= 25 or lel >= 5 or o2 < 20.3 or exp.cohb >= 5:
        return C.LOW
    return C.SAFE
