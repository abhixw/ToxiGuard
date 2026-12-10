"""Start the ToxiGuard command post.

    python run.py                       # cave scenario, 8 soldiers, http://127.0.0.1:8000
    python run.py --scenario bunker_co --soldiers 12 --speed 2
    python run.py --host 0.0.0.0        # let other devices on your network open it
"""

import argparse

import sklearn
import uvicorn

from toxiguard.model import MODEL_PATH, ThreatModel, train
from toxiguard.server import Options, create_app
from toxiguard.world import SCENARIOS


def main() -> None:
    ap = argparse.ArgumentParser(description="ToxiGuard command post (simulated sensor network)")
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--port", type=int, default=8000)
    ap.add_argument("--scenario", default="cave_methane", choices=list(SCENARIOS))
    ap.add_argument("--soldiers", type=int, default=8)
    ap.add_argument("--speed", type=float, default=1.0, help="simulation speed multiplier")
    ap.add_argument("--seed", type=int, default=None)
    ap.add_argument("--no-model", action="store_true", help="rules only, skip the ML model")
    a = ap.parse_args()

    if not a.no_model:
        model = ThreatModel.load() if MODEL_PATH.exists() else None
        if model is None or model.info.get("sklearn_version") != sklearn.__version__:
            print("No up-to-date trained model found; training one now (about 20 seconds)...")
            train(n_runs=200)

    app = create_app(Options(scenario=a.scenario, soldiers=a.soldiers, speed=a.speed,
                             use_model=not a.no_model, seed=a.seed))
    print(f"\n  ToxiGuard command post: http://{'127.0.0.1' if a.host == '0.0.0.0' else a.host}:{a.port}\n")
    uvicorn.run(app, host=a.host, port=a.port, log_level="warning")


if __name__ == "__main__":
    main()
