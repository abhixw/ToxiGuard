"""Central configuration: area, timing, radio, gas limits and threat levels.

All exposure thresholds here are illustrative values drawn from common
industrial-hygiene practice (NIOSH IDLH, typical detector alarm set-points).
They are good enough for a simulation and a demo, NOT validated for real
life-safety use.
"""

# ---------------------------------------------------------------- area / time
AREA_W = 200.0          # metres
AREA_H = 120.0
GATEWAY_POS = (12.0, 60.0)                      # command post / LoRa gateway
EXITS = [(0.0, 60.0), (100.0, 120.0), (200.0, 15.0)]
# assembly points outside the area, one per exit (soldiers walk on to these)
RALLY_POINTS = [(-35.0, 60.0), (100.0, 155.0), (235.0, 15.0)]

SIM_DT = 1.0            # seconds of simulated time per tick
REPORT_INTERVAL = 5.0   # each node reports once per TDMA cycle (seconds)
STALE_AFTER = 15.0      # no packet for this long -> STALE
OFFLINE_AFTER = 30.0    # no packet for this long -> OFFLINE (critical alert)
SENSOR_WARMUP_S = 30.0  # readings flagged as warming up after power-on

WALK_SPEED = 1.2        # m/s patrol
EVAC_SPEED = 2.2        # m/s evacuation

# --------------------------------------------------------------------- radio
LORA_FREQ_MHZ = 433.0
LORA_SF = 7
LORA_BW_HZ = 125_000
LORA_CR = 1             # coding rate 4/5
LORA_PREAMBLE = 8
LORA_TX_DBM = 14.0
LORA_SENSITIVITY_DBM = -123.0   # SX127x, SF7 / 125 kHz
PATH_LOSS_EXPONENT = 4.6        # tunnels / rock: much worse than free space
SHADOWING_SIGMA_DB = 4.0
BASE_LOSS_PROB = 0.01           # interference etc.
CORRUPTION_PROB = 0.003         # bit errors that slip past the radio
TDMA_GUARD_S = 0.020

# Shared key for packet authentication (demo only: provision per device in real use)
NETWORK_KEY = b"toxiguard-demo-network-key"

# -------------------------------------------------------------- gas / physio
O2_NORMAL = 20.9
CH4_LEL_VOL = 5.0       # methane lower explosive limit, % by volume

# On-node hard alarm limits (autonomous protection, works without the gateway)
NODE_ALARM = {
    "co": 200.0,        # ppm
    "lel": 20.0,        # % LEL
    "nh3": 50.0,        # ppm
    "o2_low": 19.5,     # % vol
}

# CO -> carboxyhaemoglobin, simplified first-order (CFK-style) uptake model
COHB_BASELINE = 0.5         # %
COHB_PER_PPM = 0.16         # % COHb at equilibrium per ppm CO
COHB_TAU_ACTIVE_MIN = 90.0  # uptake time constant while moving
COHB_TAU_REST_MIN = 150.0
COHB_INCAPACITATION = 30.0  # % - cannot reliably self-evacuate beyond this

# Low oxygen: minutes to incapacitation at a given O2 % (illustrative table)
HYPOXIA_TABLE = [  # (o2 %, minutes)
    (4.0, 0.4), (6.0, 0.7), (8.0, 1.5), (10.0, 4.0),
    (12.0, 10.0), (14.0, 30.0), (16.0, 60.0),
]
HYPOXIA_RECOVERY_MIN = 10.0

# Ammonia: Haber's-rule dose budget = IDLH (300 ppm) x 30 min
NH3_NO_EFFECT_PPM = 25.0
NH3_BUDGET_PPM_MIN = 300.0 * 30.0
NH3_RECOVERY_MIN = 30.0

# ------------------------------------------------------------- threat levels
THREAT_LEVELS = ["SAFE", "LOW", "MODERATE", "HIGH", "CRITICAL", "EXTREME"]
SAFE, LOW, MODERATE, HIGH, CRITICAL, EXTREME = range(6)

THREAT_ACTIONS = {
    SAFE: "Continue operations",
    LOW: "Stay alert, monitor readings",
    MODERATE: "Limit exposure, prepare to withdraw",
    HIGH: "Evacuate now",
    CRITICAL: "EVACUATE IMMEDIATELY",
    EXTREME: "Life-threatening: rescue required",
}

AUTO_EVACUATE_AT = HIGH         # gateway orders evacuation at or above this level
ML_ESCALATE_PROB = 0.5          # P(threat >= L) needed for ML to raise the level
ML_HORIZON_S = 60.0             # ML predicts the threat level this far ahead
