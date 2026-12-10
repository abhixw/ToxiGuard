"""Simulation orchestrator: world + soldier nodes + LoRa channel + gateway."""

from __future__ import annotations

import random

from . import config as C
from . import packet as P
from .engine import CommandEngine
from .node import VirtualSoldier
from .radio import LoRaChannel
from .world import SCENARIOS, World, build_scenario, random_scenario


class Simulation:
    def __init__(self, scenario: str = "cave_methane", n_soldiers: int = 8,
                 seed: int | None = None, model=None, storage=None, record: bool = False,
                 autonomous: bool = True, auto_evacuate: bool = True,
                 perfect_radio: bool = False):
        self.rng = random.Random(seed)
        self.t = 0.0
        self.scenario = scenario
        self.perfect_radio = perfect_radio
        self.world = World()
        if scenario == "random":
            random_scenario(self.world, self.rng)
        else:
            build_scenario(scenario, self.world)
        self.channel = LoRaChannel(self.rng)
        self.engine = CommandEngine(model, storage=storage, record=record,
                                    auto_evacuate=auto_evacuate)
        self.nodes: list[VirtualSoldier] = []
        for i in range(n_soldiers):
            node = VirtualSoldier(i + 1, self.world, self.rng, 0.0, autonomous=autonomous)
            node.next_report_t = 1.0 + i * C.REPORT_INTERVAL / max(n_soldiers, 1)  # TDMA slot
            self.nodes.append(node)
            self.engine.register(node.id, node.callsign)

    def node(self, node_id: int) -> VirtualSoldier | None:
        return next((n for n in self.nodes if n.id == node_id), None)

    def _send(self, raw: bytes, src, dst):
        if self.perfect_radio:
            return raw, -60.0
        return self.channel.transmit(raw, src, dst, self.t)

    def step(self) -> None:
        self.t += C.SIM_DT
        t = self.t
        for n in self.nodes:
            n.step(t, C.SIM_DT)
        for n in sorted(self.nodes, key=lambda n: n.next_report_t):
            if not n.due(t):
                continue
            rx, rssi = self._send(n.make_uplink(t), (n.x, n.y), C.GATEWAY_POS)
            if rx is None:
                continue
            reply = self.engine.on_uplink(rx, rssi, t)
            if reply is None:
                continue
            drx, _ = self._send(reply, C.GATEWAY_POS, (n.x, n.y))
            if drx is not None:
                n.receive(drx, t)
        self.engine.tick(t)

    def inject_spoofed_packet(self) -> None:
        """An attacker without the network key claims node 1 is safe."""
        fake = P.Uplink(1, self.rng.randrange(65536), 0, 0, 0, 0, 20.9, 75, 98,
                        50, 50, 100).encode(b"attacker-guess")
        self.engine.on_uplink(fake, -70.0, self.t)

    def snapshot(self, heatmap: bool = False) -> dict:
        snap = self.engine.snapshot(self.t)
        truth = {n.id: n.to_dict() for n in self.nodes}
        for s in snap["soldiers"]:
            s["truth"] = truth.get(s["id"])
        snap.update({
            "t": round(self.t, 1),
            "scenario": self.scenario,
            "scenarios": SCENARIOS,
            "area": {"w": C.AREA_W, "h": C.AREA_H},
            "gateway": {"x": C.GATEWAY_POS[0], "y": C.GATEWAY_POS[1]},
            "exits": [{"x": x, "y": y} for x, y in C.EXITS],
            "leaks": [lk.to_dict(self.t) for lk in self.world.leaks],
            "radio": self.channel.summary(self.t, len(self.nodes)),
            "threat_levels": C.THREAT_LEVELS,
        })
        if heatmap:
            snap["heatmap"] = self.world.hazard_grid(self.t)
        return snap
