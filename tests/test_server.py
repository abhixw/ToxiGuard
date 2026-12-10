"""API smoke tests against the real app (simulation loop running)."""

import time

from fastapi.testclient import TestClient

from toxiguard.server import Options, create_app


def make_client(tmp_path):
    return TestClient(create_app(Options(speed=20, use_model=False, db_path=tmp_path / "t.db", seed=1)))


def test_state_and_commands(tmp_path):
    with make_client(tmp_path) as c:
        time.sleep(1.0)
        s = c.get("/api/state").json()
        assert s["scenario"] == "cave_methane" and len(s["soldiers"]) == 8
        assert len(s["heatmap"]) == 30 and len(s["heatmap"][0]) == 50
        assert s["t"] > 0

        assert c.post("/api/leak", json={"gas": "co", "x": 50, "y": 50}).status_code == 200
        assert c.post("/api/leak", json={"gas": "xx", "x": 50, "y": 50}).status_code == 400
        assert c.post("/api/leak", json={"gas": "co", "x": 500, "y": 50}).status_code == 422
        assert c.post("/api/evacuate", json={"node_id": None}).json()["ordered"] >= 0
        assert c.post("/api/spoof").json()["gateway"]["auth_failures"] == 1
        assert c.post("/api/soldiers/1/radio", json={"enabled": False}).status_code == 200
        assert c.get("/api/soldiers/1/history").status_code == 200
        assert c.get("/api/soldiers/99/history").status_code == 404

        assert c.post("/api/scenario", json={"name": "bunker_co", "soldiers": 4}).status_code == 200
        s = c.get("/api/state").json()
        assert s["scenario"] == "bunker_co" and len(s["soldiers"]) == 4
        assert c.post("/api/scenario", json={"name": "nope"}).status_code == 400

        r = c.post("/api/settings", json={"ml_enabled": True})
        assert r.status_code == 400          # no model loaded in this test


def test_websocket_streams_snapshots(tmp_path):
    with make_client(tmp_path) as c:
        with c.websocket_connect("/ws") as ws:
            first = ws.receive_json()
            second = ws.receive_json()
            assert "soldiers" in first and second["t"] >= first["t"]


def test_dashboard_served(tmp_path):
    with make_client(tmp_path) as c:
        assert "ToxiGuard" in c.get("/").text
        assert c.get("/static/app.js").status_code == 200
