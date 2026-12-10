"""Command-post web server: runs the simulation, streams state, takes commands."""

from __future__ import annotations

import asyncio
import contextlib
import json
import math
from dataclasses import dataclass
from pathlib import Path

from fastapi import FastAPI, HTTPException, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from . import config as C
from .model import ThreatModel
from .sim import Simulation
from .storage import Storage
from .world import GASES, SCENARIOS

ROOT = Path(__file__).resolve().parent.parent
DASHBOARD = ROOT / "dashboard"
MAX_FRAMES_PER_S = 5


@dataclass
class Options:
    scenario: str = "cave_methane"
    soldiers: int = 8
    speed: float = 1.0
    use_model: bool = True
    db_path: Path = ROOT / "data" / "toxiguard.db"
    seed: int | None = None


class Hub:
    """Owns the running simulation and the connected dashboards."""

    def __init__(self, opts: Options):
        self.opts = opts
        self.model = ThreatModel.load() if opts.use_model else None
        self.storage = Storage(opts.db_path)
        self.speed = opts.speed
        self.paused = False
        self.settings = {"autonomous": True, "auto_evacuate": True,
                         "ml_enabled": self.model is not None}
        self.clients: set[WebSocket] = set()
        self.lock = asyncio.Lock()
        self.sim: Simulation
        self.reset(opts.scenario, opts.soldiers)

    def reset(self, scenario: str, soldiers: int) -> None:
        self.storage.new_session(scenario)
        self.sim = Simulation(scenario, soldiers, seed=self.opts.seed,
                              model=self.model if self.settings["ml_enabled"] else None,
                              storage=self.storage,
                              autonomous=self.settings["autonomous"],
                              auto_evacuate=self.settings["auto_evacuate"])
        self._frame = 0

    def apply_settings(self) -> None:
        for n in self.sim.nodes:
            n.autonomous = self.settings["autonomous"]
        self.sim.engine.auto_evacuate = self.settings["auto_evacuate"]
        self.sim.engine.model = self.model if self.settings["ml_enabled"] else None

    def snapshot(self, heatmap: bool) -> dict:
        snap = self.sim.snapshot(heatmap=heatmap)
        snap.update({
            "speed": self.speed, "paused": self.paused, "settings": self.settings,
            "model": None if self.model is None else self.model.info,
            "node_alarm_limits": C.NODE_ALARM, "gases": list(GASES),
        })
        return snap

    async def broadcast(self, heatmap: bool) -> None:
        if not self.clients:
            return
        msg = json.dumps(self.snapshot(heatmap))
        dead = []
        for ws in self.clients:
            try:
                await ws.send_text(msg)
            except Exception:
                dead.append(ws)
        for ws in dead:
            self.clients.discard(ws)

    async def run(self) -> None:
        while True:
            steps = max(1, math.ceil(self.speed / MAX_FRAMES_PER_S))
            if not self.paused:
                async with self.lock:
                    for _ in range(steps):
                        self.sim.step()
                    self.storage.flush()
                self._frame += 1
                await self.broadcast(heatmap=self._frame % 2 == 0)
            await asyncio.sleep(steps / self.speed if not self.paused else 0.2)


# ------------------------------------------------------------------ requests
class ScenarioReq(BaseModel):
    name: str = "cave_methane"
    soldiers: int = Field(8, ge=1, le=70)


class LeakReq(BaseModel):
    gas: str
    x: float = Field(..., ge=0, le=C.AREA_W)
    y: float = Field(..., ge=0, le=C.AREA_H)
    strength: float | None = Field(None, gt=0)


class TargetReq(BaseModel):
    node_id: int | None = None


class SpeedReq(BaseModel):
    speed: float = Field(..., ge=0.5, le=20)


class PauseReq(BaseModel):
    paused: bool


class RadioReq(BaseModel):
    enabled: bool


class SettingsReq(BaseModel):
    autonomous: bool | None = None
    auto_evacuate: bool | None = None
    ml_enabled: bool | None = None


def create_app(opts: Options | None = None) -> FastAPI:
    opts = opts or Options()
    hub_box: dict[str, Hub] = {}

    @contextlib.asynccontextmanager
    async def lifespan(app: FastAPI):
        hub = Hub(opts)
        hub_box["hub"] = hub
        app.state.hub = hub
        task = asyncio.create_task(hub.run())
        try:
            yield
        finally:
            task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await task
            hub.storage.close()

    app = FastAPI(title="ToxiGuard Command Post", lifespan=lifespan)

    def hub() -> Hub:
        return hub_box["hub"]

    @app.get("/", include_in_schema=False)
    async def index():
        return FileResponse(DASHBOARD / "index.html")

    app.mount("/static", StaticFiles(directory=DASHBOARD), name="static")

    @app.get("/api/state")
    async def state():
        return hub().snapshot(heatmap=True)

    @app.get("/api/soldiers/{node_id}/history")
    async def history(node_id: int):
        tr = hub().sim.engine.tracks.get(node_id)
        if tr is None:
            raise HTTPException(404, "unknown soldier")
        return {"node_id": node_id, "callsign": tr.callsign, "history": list(tr.history)}

    @app.post("/api/scenario")
    async def scenario(req: ScenarioReq):
        if req.name not in SCENARIOS:
            raise HTTPException(400, f"unknown scenario; choose from {list(SCENARIOS)}")
        h = hub()
        async with h.lock:
            h.reset(req.name, req.soldiers)
        await h.broadcast(heatmap=True)
        return {"ok": True}

    @app.post("/api/leak")
    async def leak(req: LeakReq):
        if req.gas not in GASES:
            raise HTTPException(400, f"gas must be one of {list(GASES)}")
        h = hub()
        async with h.lock:
            lk = h.sim.world.add_leak(req.gas, req.x, req.y, h.sim.t, req.strength,
                                      ramp_s=90, spread=0.12, max_sigma=28)
        return lk.to_dict(h.sim.t)

    @app.post("/api/leak/{leak_id}/stop")
    async def stop_leak(leak_id: int):
        h = hub()
        async with h.lock:
            if not h.sim.world.stop_leak(leak_id, h.sim.t):
                raise HTTPException(404, "no such active leak")
        return {"ok": True}

    @app.post("/api/evacuate")
    async def evacuate(req: TargetReq):
        h = hub()
        async with h.lock:
            n = h.sim.engine.order_evacuation(req.node_id, h.sim.t)
        return {"ordered": n}

    @app.post("/api/all_clear")
    async def all_clear(req: TargetReq):
        h = hub()
        async with h.lock:
            n = h.sim.engine.all_clear(req.node_id, h.sim.t)
        return {"sent": n}

    @app.post("/api/alerts/{alert_id}/ack")
    async def ack(alert_id: int):
        if not hub().sim.engine.ack(alert_id):
            raise HTTPException(404, "no such alert")
        return {"ok": True}

    @app.post("/api/alerts/ack_all")
    async def ack_all():
        for a in hub().sim.engine.alerts:
            a.acked = True
        return {"ok": True}

    @app.post("/api/soldiers/{node_id}/radio")
    async def radio(node_id: int, req: RadioReq):
        node = hub().sim.node(node_id)
        if node is None:
            raise HTTPException(404, "unknown soldier")
        node.radio_enabled = req.enabled
        return {"ok": True}

    @app.post("/api/spoof")
    async def spoof():
        h = hub()
        async with h.lock:
            h.sim.inject_spoofed_packet()
        return {"ok": True, "gateway": h.sim.engine.stats}

    @app.post("/api/speed")
    async def speed(req: SpeedReq):
        hub().speed = req.speed
        return {"ok": True}

    @app.post("/api/pause")
    async def pause(req: PauseReq):
        hub().paused = req.paused
        await hub().broadcast(heatmap=True)
        return {"ok": True}

    @app.post("/api/settings")
    async def settings(req: SettingsReq):
        h = hub()
        for k, v in req.model_dump(exclude_none=True).items():
            if k == "ml_enabled" and v and h.model is None:
                raise HTTPException(400, "no trained model; run `python -m toxiguard.model`")
            h.settings[k] = v
        async with h.lock:
            h.apply_settings()
        return h.settings

    @app.websocket("/ws")
    async def ws(websocket: WebSocket):
        await websocket.accept()
        h = hub()
        h.clients.add(websocket)
        try:
            await websocket.send_text(json.dumps(h.snapshot(heatmap=True)))
            while True:
                await websocket.receive_text()   # keep-alive; commands use REST
        except WebSocketDisconnect:
            pass
        finally:
            h.clients.discard(websocket)

    return app
