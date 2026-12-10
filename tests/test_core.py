"""Core behaviour: exposure model, packets, radio, gateway safety rules, routing."""

import math

import pytest

from toxiguard import config as C
from toxiguard import packet as P
from toxiguard.engine import CommandEngine, fmt_mmss
from toxiguard.exposure import INF, Exposure, hypoxia_minutes, rule_threat
from toxiguard.radio import UPLINK_AIRTIME, min_cycle_for, time_on_air, tdma_capacity
from toxiguard.sim import Simulation

CLEAN = {"co": 1, "lel": 0, "nh3": 0, "o2": 20.9, "hr": 80, "spo2": 98}


def uplink(node_id=1, seq=1, flags=0, key=C.NETWORK_KEY, x=50, y=50, **gas):
    r = {**CLEAN, **gas}
    return P.Uplink(node_id, seq, flags, r["co"], r["lel"], r["nh3"], r["o2"], r["hr"],
                    r["spo2"], x, y, 90).encode(key)


# ------------------------------------------------------------------ exposure
def test_clean_air_has_no_time_limit():
    m, why = Exposure().minutes_remaining(1, 20.9, 0, True)
    assert m == INF and why is None


def test_co_timer_shrinks_as_concentration_rises():
    times = [Exposure().minutes_remaining(c, 20.9, 0, True)[0] for c in (400, 800, 1600, 3200)]
    assert all(a > b for a, b in zip(times, times[1:]))
    assert 5 < times[2] < 30          # 1600 ppm: minutes, not seconds or hours


def test_co_dose_accumulates_and_timer_counts_down():
    e = Exposure()
    first, _ = e.minutes_remaining(1000, 20.9, 0, True)
    for _ in range(60):
        e.update(5, 1000, 20.9, 0, True)      # 5 minutes at 1000 ppm
    later, why = e.minutes_remaining(1000, 20.9, 0, True)
    assert why == "co"
    assert later == pytest.approx(first - 5, abs=0.2)


def test_hypoxia_table_is_monotonic():
    xs = [5, 7, 9, 11, 13, 15]
    ts = [hypoxia_minutes(x) for x in xs]
    assert all(a < b for a, b in zip(ts, ts[1:]))
    assert hypoxia_minutes(19.0) == INF


def test_rules_are_ordered_and_methane_lel_triggers():
    e = Exposure()
    assert rule_threat(CLEAN, e, INF) == C.SAFE
    assert rule_threat({**CLEAN, "lel": 12}, e, INF) == C.MODERATE
    assert rule_threat({**CLEAN, "lel": 22}, e, INF) == C.HIGH
    assert rule_threat({**CLEAN, "lel": 60}, e, INF) == C.EXTREME
    assert rule_threat({**CLEAN, "o2": 15}, e, INF) == C.HIGH
    assert rule_threat(CLEAN, e, INF, man_down=True) == C.EXTREME


# ------------------------------------------------------------------ packets
def test_uplink_roundtrip():
    raw = uplink(co=123, lel=12.3, nh3=45.6, o2=19.87, x=101.2, y=33.3)
    assert len(raw) == P.UPLINK_LEN == 26
    up = P.Uplink.decode(raw, C.NETWORK_KEY)
    assert (up.co, up.lel, up.nh3, up.o2, up.x, up.y) == (123, 12.3, 45.6, 19.87, 101.2, 33.3)


def test_corrupted_packet_fails_crc():
    raw = bytearray(uplink())
    raw[5] ^= 0x10
    with pytest.raises(P.CRCError):
        P.Uplink.decode(bytes(raw), C.NETWORK_KEY)


def test_wrong_key_fails_auth():
    with pytest.raises(P.AuthError):
        P.Uplink.decode(uplink(key=b"attacker"), C.NETWORK_KEY)


def test_downlink_roundtrip():
    raw = P.Downlink(3, 7, P.CMD_EVACUATE, C.HIGH, 754, 2).encode(C.NETWORK_KEY)
    d = P.Downlink.decode(raw, C.NETWORK_KEY)
    assert (d.node_id, d.cmd, d.threat, d.seconds_left, d.exit_id) == (3, P.CMD_EVACUATE, C.HIGH, 754, 2)


# ------------------------------------------------------------------ radio
def test_lora_airtime_matches_semtech_formula():
    # SF7 / 125 kHz / CR 4/5 / 8-symbol preamble / 26-byte payload = 48 payload symbols
    assert UPLINK_AIRTIME == pytest.approx((8 + 4.25 + 48) * 1.024e-3, rel=1e-6)
    assert time_on_air(26, sf=12) > 20 * UPLINK_AIRTIME


def test_tdma_capacity_explains_70_node_limit():
    assert 20 < tdma_capacity(5.0) < 70        # 70 soldiers do not fit a 5 s cycle
    assert 10 < min_cycle_for(70) < 11         # ...they need a ~10.4 s cycle
    assert tdma_capacity(min_cycle_for(70) + 1e-9) >= 70


# ------------------------------------------------------------------ gateway
def test_gateway_rejects_spoofed_and_replayed_packets():
    eng = CommandEngine()
    assert eng.on_uplink(uplink(seq=10), -80, 1.0) is not None
    assert eng.on_uplink(uplink(seq=10), -80, 2.0) is None          # replay
    assert eng.on_uplink(uplink(seq=11, key=b"x"), -80, 3.0) is None  # bad signature
    assert eng.stats["replays"] == 1 and eng.stats["auth_failures"] == 1


def test_silent_node_is_never_shown_safe():
    eng = CommandEngine()
    eng.register(1, "ALPHA-1")
    eng.on_uplink(uplink(seq=1), -80, 1.0)
    assert eng.tracks[1].threat == C.SAFE
    eng.tick(1.0 + C.STALE_AFTER)
    assert eng.tracks[1].link == "STALE"
    eng.tick(1.0 + C.OFFLINE_AFTER)
    tr = eng.tracks[1]
    assert tr.link == "OFFLINE" and tr.threat >= C.MODERATE
    assert any(a.kind == "link" and a.severity == "critical" for a in eng.alerts)


def test_exposure_keeps_accumulating_while_silent():
    eng = CommandEngine()
    eng.on_uplink(uplink(seq=1, co=800), -80, 0.0)
    before = eng.tracks[1].exposure.cohb
    eng.tick(120.0)                 # two minutes without packets
    assert eng.tracks[1].exposure.cohb > before + 1


def test_high_threat_orders_evacuation_in_downlink():
    eng = CommandEngine()
    raw = eng.on_uplink(uplink(seq=1, lel=30), -80, 0.0)
    d = P.Downlink.decode(raw, C.NETWORK_KEY)
    assert d.cmd == P.CMD_EVACUATE and d.threat >= C.HIGH


def test_routing_avoids_exit_behind_the_plume():
    eng = CommandEngine()
    # soldier 1 sits between exit 1 (left) and a methane cloud reported by soldier 2
    eng.on_uplink(uplink(1, 1, x=30, y=60), -80, 0.0)
    eng.on_uplink(uplink(2, 1, x=15, y=60, lel=80), -80, 0.0)
    assert eng.safest_exit(eng.tracks[1]) != 0


def test_fmt_mmss():
    assert fmt_mmss(1.5) == "01:30" and fmt_mmss(INF) == "--:--"


# ------------------------------------------------------------------ whole system
@pytest.mark.parametrize("scenario", ["cave_methane", "bunker_co", "chemical_release"])
def test_full_system_extracts_everyone(scenario):
    sim = Simulation(scenario, 8, seed=3)
    for _ in range(900):
        sim.step()
    assert all(n.mode != "down" for n in sim.nodes)
    assert all(not math.isnan(n.x) for n in sim.nodes)


def test_without_protection_soldiers_go_down():
    down = 0
    for seed in range(6):
        sim = Simulation("bunker_co", 8, seed=seed, autonomous=False, auto_evacuate=False)
        for _ in range(900):
            sim.step()
        down += sum(n.mode == "down" for n in sim.nodes)
    assert down > 0
