"""SQLite log of every accepted reading and every alert (after-action review)."""

from __future__ import annotations

import sqlite3
from pathlib import Path

from .exposure import INF

SCHEMA = """
CREATE TABLE IF NOT EXISTS sessions (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    started_at TEXT DEFAULT CURRENT_TIMESTAMP,
    scenario TEXT
);
CREATE TABLE IF NOT EXISTS readings (
    session_id INTEGER, sim_t REAL, node_id INTEGER,
    co REAL, lel REAL, nh3 REAL, o2 REAL, hr REAL, spo2 REAL,
    x REAL, y REAL, cohb REAL, minutes_remaining REAL,
    threat INTEGER, threat_rule INTEGER, threat_ml INTEGER, rssi REAL, flags INTEGER
);
CREATE TABLE IF NOT EXISTS alerts (
    session_id INTEGER, alert_id INTEGER, sim_t REAL, node_id INTEGER,
    severity TEXT, kind TEXT, message TEXT
);
CREATE INDEX IF NOT EXISTS idx_readings ON readings(session_id, node_id, sim_t);
"""


class Storage:
    def __init__(self, path: str | Path):
        Path(path).parent.mkdir(parents=True, exist_ok=True)
        self.db = sqlite3.connect(str(path), check_same_thread=False)
        self.db.executescript(SCHEMA)
        self.session_id: int | None = None
        self._pending = 0

    def new_session(self, scenario: str) -> int:
        cur = self.db.execute("INSERT INTO sessions (scenario) VALUES (?)", (scenario,))
        self.db.commit()
        self.session_id = cur.lastrowid
        return self.session_id

    def log_reading(self, t: float, tr) -> None:
        r = tr.readings
        self.db.execute(
            "INSERT INTO readings VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (self.session_id, t, tr.node_id, r["co"], r["lel"], r["nh3"], r["o2"],
             r["hr"], r["spo2"], tr.x, tr.y, tr.exposure.cohb,
             None if tr.minutes == INF else tr.minutes,
             tr.threat, tr.rule, tr.ml, tr.rssi, tr.flags))
        self._pending += 1

    def log_alert(self, a) -> None:
        self.db.execute("INSERT INTO alerts VALUES (?,?,?,?,?,?,?)",
                        (self.session_id, a.id, a.t, a.node_id, a.severity, a.kind, a.message))
        self._pending += 1

    def flush(self) -> None:
        if self._pending:
            self.db.commit()
            self._pending = 0

    def close(self) -> None:
        self.flush()
        self.db.close()
