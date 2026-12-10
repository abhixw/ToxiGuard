"""The simulated environment: gas leaks that grow and spread over time.

Each leak is a continuous source whose plume is a 2-D Gaussian that widens with
age (a cheap stand-in for diffusion). Methane is tracked in % volume and
displaces oxygen: O2 = 20.9 x (1 - CH4_vol/100).
"""

from __future__ import annotations

import math
import random
from dataclasses import dataclass, field

import numpy as np

from . import config as C

GASES = ("co", "ch4", "nh3")
UNITS = {"co": "ppm", "ch4": "% vol", "nh3": "ppm"}
BACKGROUND = {"co": 0.5, "ch4": 0.0002, "nh3": 0.0}
# default source strength when a leak is placed from the dashboard
DEFAULT_STRENGTH = {"co": 2500.0, "ch4": 35.0, "nh3": 1200.0}


@dataclass
class Leak:
    id: int
    gas: str
    x: float
    y: float
    strength: float          # peak concentration at the source (ppm or % vol)
    start_t: float
    ramp_s: float = 180.0    # time to reach full strength
    sigma0: float = 4.0      # initial plume width (m)
    spread: float = 0.08     # plume widening (m/s)
    max_sigma: float = 30.0
    stop_t: float | None = None
    decay_s: float = 120.0

    def sigma(self, t: float) -> float:
        return min(self.max_sigma, self.sigma0 + self.spread * max(0.0, t - self.start_t))

    def level(self, t: float) -> float:
        age = t - self.start_t
        if age < 0:
            return 0.0
        lvl = self.strength * min(1.0, age / self.ramp_s)
        if self.stop_t is not None and t > self.stop_t:
            lvl *= math.exp(-(t - self.stop_t) / self.decay_s)
        return lvl

    def conc(self, x: float, y: float, t: float) -> float:
        lvl = self.level(t)
        if lvl <= 0:
            return 0.0
        s = self.sigma(t)
        d2 = (x - self.x) ** 2 + (y - self.y) ** 2
        return lvl * math.exp(-d2 / (2 * s * s))

    def to_dict(self, t: float) -> dict:
        return {"id": self.id, "gas": self.gas, "x": self.x, "y": self.y,
                "radius": round(2 * self.sigma(t), 1), "level": round(self.level(t), 2),
                "unit": UNITS[self.gas], "active": self.stop_t is None,
                "started": t >= self.start_t}


@dataclass
class World:
    leaks: list[Leak] = field(default_factory=list)
    patrol_zone: tuple[float, float, float, float] = (20.0, 10.0, 190.0, 110.0)
    _next_id: int = 1

    def add_leak(self, gas: str, x: float, y: float, t: float,
                 strength: float | None = None, **kw) -> Leak:
        if gas not in GASES:
            raise ValueError(f"unknown gas {gas!r}")
        leak = Leak(self._next_id, gas, x, y,
                    DEFAULT_STRENGTH[gas] if strength is None else strength, t, **kw)
        self._next_id += 1
        self.leaks.append(leak)
        return leak

    def stop_leak(self, leak_id: int, t: float) -> bool:
        for lk in self.leaks:
            if lk.id == leak_id and lk.stop_t is None:
                lk.stop_t = t
                return True
        return False

    def sample(self, x: float, y: float, t: float) -> dict:
        """True gas concentrations at a point."""
        c = dict(BACKGROUND)
        for lk in self.leaks:
            c[lk.gas] += lk.conc(x, y, t)
        ch4 = min(c["ch4"], 100.0)
        return {
            "co": c["co"],
            "lel": ch4 / C.CH4_LEL_VOL * 100.0,
            "nh3": c["nh3"],
            "o2": C.O2_NORMAL * (1.0 - ch4 / 100.0),
        }

    def hazard_grid(self, t: float, nx: int = 50, ny: int = 30) -> list[list[float]]:
        """0..1 hazard per cell for the heat map, log-scaled.

        r = concentration / danger threshold (CO 400 ppm, 50 % LEL, NH3 300 ppm,
        O2 8 points below normal). r = 1 maps to ~0.45; r = 20 or more to 1.
        """
        xs = (np.arange(nx) + 0.5) * C.AREA_W / nx
        ys = (np.arange(ny) + 0.5) * C.AREA_H / ny
        X, Y = np.meshgrid(xs, ys)
        acc = {g: np.full(X.shape, BACKGROUND[g]) for g in GASES}
        for lk in self.leaks:
            lvl = lk.level(t)
            if lvl <= 0:
                continue
            s = lk.sigma(t)
            acc[lk.gas] += lvl * np.exp(-((X - lk.x) ** 2 + (Y - lk.y) ** 2) / (2 * s * s))
        lel = acc["ch4"] / C.CH4_LEL_VOL * 100
        o2 = C.O2_NORMAL * (1 - np.minimum(acc["ch4"], 100) / 100)
        r = np.maximum.reduce([acc["co"] / 400, lel / 50, acc["nh3"] / 300,
                               (C.O2_NORMAL - o2) / 8.0])
        h = np.log10(1 + 10 * np.maximum(r, 0)) / np.log10(201)
        return np.round(np.clip(h, 0, 1), 2).tolist()


# ----------------------------------------------------------------- scenarios
SCENARIOS = {
    "cave_methane": "Cave operation: methane seeps in and displaces oxygen "
                    "(modelled on the July 2025 incident)",
    "bunker_co": "Bunker: generator exhaust slowly fills the area with CO",
    "chemical_release": "Ammonia release spreading quickly, plus a CO source",
    "calm": "No leaks: place your own by clicking the map",
}


def build_scenario(name: str, world: World, t: float = 0.0) -> None:
    if name == "cave_methane":
        world.patrol_zone = (90, 25, 185, 100)
        world.add_leak("ch4", 150, 65, t + 20, 45.0, ramp_s=240, spread=0.06, max_sigma=26)
        world.add_leak("ch4", 170, 40, t + 140, 30.0, ramp_s=200, spread=0.05, max_sigma=18)
    elif name == "bunker_co":
        world.patrol_zone = (25, 15, 120, 105)
        world.add_leak("co", 70, 55, t + 10, 2600.0, ramp_s=420, spread=0.05, max_sigma=32)
    elif name == "chemical_release":
        world.patrol_zone = (60, 15, 190, 105)
        world.add_leak("nh3", 165, 85, t + 30, 1500.0, ramp_s=60, spread=0.22, max_sigma=35)
        world.add_leak("co", 95, 30, t + 90, 1800.0, ramp_s=240, spread=0.05, max_sigma=22)
    elif name == "calm":
        world.patrol_zone = (20, 10, 190, 110)
    else:
        raise ValueError(f"unknown scenario {name!r}")


def random_scenario(world: World, rng: random.Random, t: float = 0.0) -> None:
    """Randomised leaks, used to generate ML training data."""
    world.patrol_zone = (20, 10, 190, 110)
    for _ in range(rng.choice([0, 1, 1, 2, 2, 3])):
        gas = rng.choice(GASES)
        strength = {"co": rng.uniform(150, 4000), "ch4": rng.uniform(3, 60),
                    "nh3": rng.uniform(60, 2500)}[gas]
        world.add_leak(gas, rng.uniform(30, 190), rng.uniform(10, 110),
                       t + rng.uniform(0, 400), strength,
                       ramp_s=rng.uniform(30, 500), spread=rng.uniform(0.02, 0.25),
                       max_sigma=rng.uniform(12, 45))
