"""Boiling-frog experiment: can a slow ramp sneak past each alarm?

A tank-level reading (LIT101 / LIT301 / LIT401) is ramped from its current value
to 25% beyond its training range over D minutes, then held for 30 minutes. Ramps
are inserted only into attack-free stretches of the real SWaT test set, at most
one per 30 h so they do not share a 24 h rolling window. Each saved GDN model is
re-scored through its own production code path (sensor_scores / score) with
three alarms:

  fixed       GDN, fixed validation statistics            (original)
  rolling     GDN, rolling 24 h statistics                (our fast channel)
  two-scale   rolling OR operating envelope               (our two-timescale alarm)

Detected = a NEW alarm starts (0 -> 1) between ramp start and the end of the hold,
using the same 99.9% validation thresholds and 3-of-5 persistence as run.py.
An alarm that was already on (stuck) shows the operator nothing new: a miss.

Usage (repo root, after run.py has saved models/swat_gdn_s{0,1,2}.pkl and the
_rolling results): python scripts/boiling_frog.py
"""
import json
import pickle
from pathlib import Path

import numpy as np

from swatad.alarms import envelope_alarms, envelope_tolerance, k_of_n
from swatad.data import load_split

RESULTS, MODELS = Path("results"), Path("models")
SENSORS = ["LIT101", "LIT301", "LIT401"]
DURATIONS_MIN = [10, 60, 180, 360, 720]
HOLD, PRE, GAP = 180, 60, 30 * 360            # steps of 10 s: 30 min hold, 10 min quiet before, 30 h apart
TARGET_BEYOND = 0.25                          # ramp ends 25% of the range beyond [0, 1]


def ramp_starts(labels: np.ndarray, dur: int, first: int = 2160) -> list[int]:
    """Attack-free windows [s - PRE, s + dur + HOLD), greedily, at least GAP apart."""
    starts, s = [], first
    while s + dur + HOLD < len(labels):
        if not labels[s - PRE:s + dur + HOLD].any():
            starts.append(s)
            s += GAP
        else:
            s += 60
    return starts


def inject(x: np.ndarray, j: int, s: int, dur: int) -> np.ndarray:
    x = x.copy()
    v0 = float(x[s, j])
    target = 1 + TARGET_BEYOND if v0 < 0.5 else -TARGET_BEYOND   # towards the far edge
    x[s:s + dur, j] = np.linspace(v0, target, dur)
    x[s + dur:s + dur + HOLD, j] = target
    return x


def onset_in(alarm: np.ndarray, s: int, e: int) -> int | None:
    """First 0 -> 1 step inside [s, e), as steps after s; None if no new alarm."""
    a = alarm.astype(int)
    rises = np.flatnonzero((a[s:e] == 1) & (a[s - 1:e - 1] == 0))
    return int(rises[0]) if rises.size else None


def scores_for(det, x: np.ndarray, err: np.ndarray, norm: str) -> np.ndarray:
    """Production score path with precomputed errors (avoids re-predicting all T steps)."""
    det.norm_stats = norm
    det._abs_err = lambda _x: err                 # instance override: same normalise/max/smooth code
    try:
        return det.score(x)
    finally:
        del det._abs_err


def main() -> None:
    split = load_split("swat")
    test, labels, cols = split.test, split.test_labels, split.columns
    tol = envelope_tolerance(split.val, cols)
    rows = []
    for seed in range(3):
        with (MODELS / f"swat_gdn_s{seed}.pkl").open("rb") as f:
            det, _ = pickle.load(f)
        det.norm_window, det.norm_gate = 8640, True
        det.calibrate(split.val)
        thr = {
            "fixed": json.loads((RESULTS / f"swat_gdn_s{seed}.json").read_text())["metrics"]["val_q999"]["threshold"],
            "rolling": json.loads((RESULTS / f"swat_gdn_rolling_s{seed}.json").read_text())["metrics"]["val_q999"]["threshold"],
        }
        clean_err = det._abs_err(test)
        w = det.window
        # control: the same windows with NO ramp, to count onsets that happen by chance
        c_fixed = scores_for(det, test, clean_err, "val") >= thr["fixed"]
        c_roll = scores_for(det, test, clean_err, "rolling") >= thr["rolling"]
        c_slow = envelope_alarms(test, tol).any(axis=1)
        control = {"fixed": k_of_n(c_fixed, 3, 5), "rolling": k_of_n(c_roll, 3, 5),
                   "two-scale": k_of_n(c_roll | c_slow, 3, 5)}
        for dmin in DURATIONS_MIN:
            for s in ramp_starts(labels, dmin * 6):
                for m, al in control.items():
                    t = onset_in(al, s, s + dmin * 6 + HOLD)
                    rows.append({"seed": seed, "sensor": "none (control)", "ramp_min": dmin, "start": s,
                                 "method": m, "detected": t is not None, "ttd_min": None if t is None else t / 6})
        for sensor in SENSORS:
            j = cols.index(sensor)
            for dmin in DURATIONS_MIN:
                dur = dmin * 6
                starts = ramp_starts(labels, dur)
                x = test
                for s in starts:
                    x = inject(x, j, s, dur)
                err = clean_err.copy()
                for s in starts:                   # re-predict only around each ramp
                    # error index k belongs to time k + w; times [s, tend) feel the ramp
                    tend = min(s + dur + HOLD + w, len(x))
                    err[s - w:tend - w] = det._abs_err(x[s - w:tend])
                fixed_raw = scores_for(det, x, err, "val") >= thr["fixed"]
                rolling_raw = scores_for(det, x, err, "rolling") >= thr["rolling"]
                slow = envelope_alarms(x, tol).any(axis=1)
                alarms = {"fixed": k_of_n(fixed_raw, 3, 5), "rolling": k_of_n(rolling_raw, 3, 5),
                          "two-scale": k_of_n(rolling_raw | slow, 3, 5)}
                for s in starts:
                    e = s + dur + HOLD
                    for m, al in alarms.items():
                        t = onset_in(al, s, e)
                        rows.append({"seed": seed, "sensor": sensor, "ramp_min": dmin, "start": s, "method": m,
                                     "detected": t is not None, "ttd_min": None if t is None else t / 6})
                print(f"seed {seed} {sensor} {dmin:>4} min: {len(starts)} ramps | " + " ".join(
                    f"{m} {sum(r['detected'] for r in rows[-3 * len(starts):] if r['method'] == m)}/{len(starts)}"
                    for m in alarms))
    summary = {}
    for m in ("fixed", "rolling", "two-scale"):
        for dmin in DURATIONS_MIN:
            ctl = [r for r in rows if r["method"] == m and r["ramp_min"] == dmin and r["sensor"].startswith("none")]
            summary[f"control|{m}|{dmin}"] = {"n": len(ctl), "detected": sum(r["detected"] for r in ctl)}
            sel = [r for r in rows if r["method"] == m and r["ramp_min"] == dmin and not r["sensor"].startswith("none")]
            ttd = [r["ttd_min"] for r in sel if r["detected"]]
            summary[f"{m}|{dmin}"] = {"n": len(sel), "detected": sum(r["detected"] for r in sel),
                                      "rate": float(np.mean([r["detected"] for r in sel])) if sel else float("nan"),
                                      "ttd_median_min": float(np.median(ttd)) if ttd else None}
    (RESULTS / "boiling_frog.json").write_text(json.dumps({"rows": rows, "summary": summary}, indent=1))
    print("\nramp duration | detected with ramp (chance onsets in the same windows without a ramp)")
    for dmin in DURATIONS_MIN:
        print(f"{dmin:>6} min    | " + " | ".join(
            f"{m} {summary[f'{m}|{dmin}']['detected']}/{summary[f'{m}|{dmin}']['n']}"
            f" (chance {summary[f'control|{m}|{dmin}']['detected']}/{summary[f'control|{m}|{dmin}']['n']})"
            for m in ("fixed", "rolling", "two-scale")))


if __name__ == "__main__":
    main()
