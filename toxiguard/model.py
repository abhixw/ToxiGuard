"""ML early-warning model.

Question the model answers: "given what this soldier's wearable reports now
(levels, trends, accumulated dose), what is the WORST threat level the safety
rules will show in the next ML_HORIZON_S seconds?"

The rules describe the present; the model looks ahead, so evacuation can start
before a reading crosses a limit. Training data comes from running the
simulator over randomised leak scenarios. Replace it with logged real-sensor
data when available: the features and labels stay the same.

Usage:  python -m toxiguard.model --runs 200
"""

from __future__ import annotations

import argparse
import time
from datetime import datetime, timezone
from pathlib import Path

import joblib
import numpy as np
import sklearn
from sklearn.ensemble import RandomForestClassifier
from sklearn.metrics import classification_report, f1_score
from sklearn.model_selection import GroupShuffleSplit

from . import config as C
from .engine import FEATURES

MODEL_PATH = Path(__file__).resolve().parent.parent / "models" / "threat_model.joblib"


# ------------------------------------------------------------------ data
def generate_dataset(n_runs: int = 200, duration_s: int = 900, soldiers: int = 6,
                     seed: int = 7, verbose: bool = True):
    from .sim import Simulation

    X, y, groups, meta = [], [], [], []
    t0 = time.time()
    for run in range(n_runs):
        rs = np.random.default_rng(seed + run)
        sim = Simulation("random", soldiers, seed=seed * 1000 + run, record=True,
                         perfect_radio=True,
                         autonomous=bool(rs.random() < 0.5),
                         auto_evacuate=bool(rs.random() < 0.5))
        for _ in range(duration_s):
            sim.step()
        by_node: dict[int, list] = {}
        for nid, t, feats, rule in sim.engine.rows:
            by_node.setdefault(nid, []).append((t, feats, rule))
        for nid, rows in by_node.items():
            ts = np.array([r[0] for r in rows])
            rules = np.array([r[2] for r in rows])
            for i, (t, feats, _) in enumerate(rows):
                if t + C.ML_HORIZON_S > ts[-1]:
                    break
                j = np.searchsorted(ts, t + C.ML_HORIZON_S, side="right")
                X.append(feats)
                y.append(int(rules[i:j].max()))
                groups.append(run)
                meta.append((run, nid, t))
        if verbose and (run + 1) % 25 == 0:
            print(f"  simulated {run + 1}/{n_runs} runs ({time.time() - t0:.0f}s)")
    return np.array(X, dtype=float), np.array(y), np.array(groups), np.array(meta)


# ------------------------------------------------------------------ model
def levels_from_proba(proba: np.ndarray, classes) -> tuple[np.ndarray, np.ndarray]:
    """Highest level L with P(threat >= L) >= ML_ESCALATE_PROB, for each row."""
    probs = np.zeros((proba.shape[0], len(C.THREAT_LEVELS)))
    probs[:, np.asarray(classes, dtype=int)] = proba
    tails = np.cumsum(probs[:, ::-1], axis=1)[:, ::-1]      # tails[:, L] = P(>= L)
    ok = tails >= C.ML_ESCALATE_PROB - 1e-9
    levels = np.where(ok, np.arange(probs.shape[1]), 0).max(axis=1)
    return levels, probs


class ThreatModel:
    def __init__(self, clf, info: dict):
        self.clf = clf
        self.info = info
        self.classes = list(clf.classes_)

    def predict_level(self, feats: list[float]) -> tuple[int, list[float]]:
        proba = self.clf.predict_proba(np.asarray([feats], dtype=float))
        levels, probs = levels_from_proba(proba, self.classes)
        return int(levels[0]), [round(float(p), 3) for p in probs[0]]

    @classmethod
    def load(cls, path: Path = MODEL_PATH) -> "ThreatModel | None":
        if not Path(path).exists():
            return None
        try:
            blob = joblib.load(path)
        except Exception as e:  # e.g. saved by an incompatible scikit-learn version
            print(f"Could not load {path} ({e}); retrain with `python -m toxiguard.model`.")
            return None
        if blob.get("features") != FEATURES:
            print("Model features do not match this code version; retrain with "
                  "`python -m toxiguard.model`.")
            return None
        clf = blob["model"]
        clf.n_jobs = 1          # single-sample inference: threads only add overhead
        return cls(clf, blob["info"])


def _lead_times(meta, rule_now, final, threshold=C.HIGH):
    """Seconds by which the ML-assisted level reaches `threshold` before rules do."""
    leads, false_early, reached = [], 0, 0
    keys = {(int(r), int(n)) for r, n, _ in meta}
    for run, nid in keys:
        m = (meta[:, 0] == run) & (meta[:, 1] == nid)
        ts, rn, fn = meta[m, 2], rule_now[m], final[m]
        order = np.argsort(ts)
        ts, rn, fn = ts[order], rn[order], fn[order]
        hit_rule = np.flatnonzero(rn >= threshold)
        hit_final = np.flatnonzero(fn >= threshold)
        if len(hit_rule):
            reached += 1
            leads.append(ts[hit_rule[0]] - ts[hit_final[0]])
        elif len(hit_final):
            false_early += 1
    return leads, false_early, reached, len(keys)


def train(n_runs: int = 200, seed: int = 7, path: Path = MODEL_PATH) -> dict:
    print(f"Generating training data from {n_runs} simulated runs...")
    X, y, groups, meta = generate_dataset(n_runs, seed=seed)
    print(f"Dataset: {len(y)} samples, class counts "
          f"{dict(zip(*np.unique(y, return_counts=True)))}")

    split = GroupShuffleSplit(n_splits=1, test_size=0.25, random_state=seed)
    tr_idx, te_idx = next(split.split(X, y, groups))
    clf = RandomForestClassifier(n_estimators=120, max_depth=16, min_samples_leaf=3,
                                 n_jobs=-1, random_state=seed)
    clf.fit(X[tr_idx], y[tr_idx])

    Xte, yte = X[te_idx], y[te_idx]
    pred = clf.predict(Xte)
    ml_levels, _ = levels_from_proba(clf.predict_proba(Xte), clf.classes_)
    rule_now = Xte[:, FEATURES.index("rule")].astype(int)
    final = np.maximum(rule_now, ml_levels)
    # The question that matters: danger that is coming but not yet in the readings
    upcoming = (yte >= C.HIGH) & (rule_now < C.HIGH)
    calm = yte < C.HIGH
    early_catch = float((final[upcoming] >= C.HIGH).mean()) if upcoming.any() else 0.0
    false_alarm = float((final[calm] >= C.HIGH).mean()) if calm.any() else 0.0
    rules_false_alarm = float((rule_now[calm] >= C.HIGH).mean()) if calm.any() else 0.0
    leads, false_early, reached, n_tracks = _lead_times(meta[te_idx], rule_now, final)

    names = [C.THREAT_LEVELS[int(c)] for c in clf.classes_]
    print("\nHeld-out runs (never seen in training):")
    print(classification_report(yte, pred, target_names=names, digits=3, zero_division=0))
    metrics = {
        "samples": int(len(y)), "test_samples": int(len(yte)),
        "macro_f1": round(float(f1_score(yte, pred, average="macro")), 3),
        "accuracy": round(float((pred == yte).mean()), 3),
        "rules_only_accuracy": round(float((rule_now == yte).mean()), 3),
        "combined_accuracy": round(float((final == yte).mean()), 3),
        "upcoming_high_samples": int(upcoming.sum()),
        "early_catch_rate": round(early_catch, 3),
        "false_alarm_rate": round(false_alarm, 3),
        "rules_false_alarm_rate": round(rules_false_alarm, 3),
        "tracks_reaching_high": reached, "tracks": n_tracks,
        "median_lead_s": round(float(np.median(leads)), 1) if leads else 0.0,
        "mean_lead_s": round(float(np.mean(leads)), 1) if leads else 0.0,
        "early_warning_share": round(float(np.mean(np.array(leads) > 0)), 3) if leads else 0.0,
        "false_early_tracks": false_early,
    }
    print(f"Predicting the worst threat in the next {int(C.ML_HORIZON_S)} s:")
    print(f"  accuracy: model {metrics['accuracy']:.3f}, rules+model {metrics['combined_accuracy']:.3f}, "
          f"'assume it stays the same' {metrics['rules_only_accuracy']:.3f}")
    print(f"  danger coming but not yet in the readings ({int(upcoming.sum())} samples): "
          f"model flags {early_catch * 100:.1f}% early (rules alone: 0%)")
    print(f"  false alarms (>=HIGH when it stays below HIGH): {false_alarm * 100:.1f}% "
          f"(rules alone: {rules_false_alarm * 100:.1f}%)")
    print(f"  of {reached} soldier tracks that reached HIGH, the model warned earlier in "
          f"{metrics['early_warning_share'] * 100:.0f}% (median lead {metrics['median_lead_s']} s)")
    print(f"  tracks flagged HIGH by the model that never reached HIGH: {false_early} of "
          f"{n_tracks - reached}")

    info = {"trained_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            "sklearn_version": sklearn.__version__, "horizon_s": C.ML_HORIZON_S,
            "type": "RandomForestClassifier", "trees": clf.n_estimators,
            "training_data": f"{n_runs} simulated runs", "metrics": metrics}
    path.parent.mkdir(parents=True, exist_ok=True)
    joblib.dump({"model": clf, "features": FEATURES, "info": info}, path, compress=3)
    print(f"\nSaved model to {path}")
    return info


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description="Train the ToxiGuard early-warning model")
    ap.add_argument("--runs", type=int, default=200)
    ap.add_argument("--seed", type=int, default=7)
    a = ap.parse_args()
    train(a.runs, a.seed)
