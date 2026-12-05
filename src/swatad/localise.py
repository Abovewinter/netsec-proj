"""Ground-truth evaluation of *which stage* an alarm points to (original modification).

`alarms.py` turns per-sensor scores into per-stage alarms. The metrics in
`metrics.py` only check whether *some* stage alarmed during an attack. This
module checks whether the stage(s) the detector names are the stage(s) that
were actually attacked.

Ground truth: the attacked sensors/actuators ("root causes") of the 35 SWaT
attack segments, in time order, as published by Garg et al., "An Evaluation of
Anomaly Detection and Diagnosis in Multivariate Time Series", IEEE TNNLS 2021
(github.com/astha-chem/mvts-ano-eval, src/datasets/swat.py, MIT licence).
Two segments have no usable root cause (the authors found discrepancies with
the iTrust attack sheet); they are reported as "unknown" and skipped when
scoring localisation.

The list is indexed by the attack segments of the *raw* (1 s) labels of
SWaT_Dataset_Attack_v0, the same file `convert.py` reads. Downsampled events
are mapped back to raw segments by overlap, so a downsampled event that merges
two raw attacks gets the union of their stages.
"""
from pathlib import Path

import numpy as np

from .alarms import stage_of
from .metrics import segments

SWAT_ROOT_CAUSES: list[list[str]] = [
    ["MV101"], ["P102"], ["LIT101"], [], ["AIT202"], ["LIT301"], ["DPIT301"],
    ["FIT401"], [], ["MV304"], ["MV303"], ["LIT301"], ["MV303"], ["AIT504"],
    ["AIT504"], ["MV101", "LIT101"], ["UV401", "AIT502", "P501"], ["P602", "DPIT301", "MV302"],
    ["P203", "P205"], ["LIT401", "P401"], ["P101", "LIT301"], ["P302", "LIT401"],
    ["P201", "P203", "P205"], ["LIT101", "P101", "MV201"], ["LIT401"], ["LIT301"],
    ["LIT101"], ["P101"], ["P101", "P102"], ["LIT101"], ["P501", "FIT502"],
    ["AIT402", "AIT502"], ["FIT401", "AIT502"], ["FIT401"], ["LIT301"],
]

# Steps before an event used to decide whether a stage was *already* alarming
# (6 downsampled steps = 1 minute).
PRE_STEPS = 6
# Stages whose alarm starts within this many steps of the first new alarm count
# as "starting together" for the upstream rule (3 steps = 30 s).
ONSET_WINDOW = 3


def load_raw_test_labels(dataset: str, processed: Path = Path("data/processed")) -> np.ndarray:
    """1 s attack labels straight from the converted Parquet (cheap: one column)."""
    import pandas as pd
    return pd.read_parquet(processed / f"{dataset}_test.parquet", columns=["label"])["label"].to_numpy()


def event_root_causes(ds_labels: np.ndarray, raw_labels: np.ndarray, factor: int = 10,
                      causes: list[list[str]] = SWAT_ROOT_CAUSES) -> list[list[str]] | None:
    """Attacked tags for each downsampled attack event ([] = unknown).

    Returns None when the raw labels do not have one segment per root-cause
    entry, i.e. the mapping cannot be trusted (wrong file or dataset).
    """
    raw_events = segments(raw_labels)
    if len(raw_events) != len(causes):
        return None
    out = []
    for s, e in segments(ds_labels):
        lo, hi = s * factor, e * factor
        out.append(sorted({c for (rs, re_), cs in zip(raw_events, causes) if rs < hi and re_ > lo for c in cs}))
    return out


def event_true_stages(ds_labels: np.ndarray, raw_labels: np.ndarray, factor: int = 10,
                      causes: list[list[str]] = SWAT_ROOT_CAUSES) -> list[list[int]] | None:
    """True attacked stages for each downsampled attack event ([] = unknown)."""
    tags = event_root_causes(ds_labels, raw_labels, factor, causes)
    return None if tags is None else [sorted({stage_of(c) for c in ts}) for ts in tags]


def localise_events(ratio: np.ndarray, alarms: np.ndarray, stages: list[int], labels: np.ndarray,
                    true_stages: list[list[int]], pre_steps: int = PRE_STEPS,
                    onset_window: int = ONSET_WINDOW) -> dict:
    """Score stage localisation per attack event.

    ratio:  (T, S) stage score / stage threshold (>= 1 means alarm before persistence)
    alarms: (T, S) boolean stage alarms actually raised (after any persistence rule)

    For each event the detector's answer is one stage, picked by two rules:
      * onset: the first stage whose alarm *starts* inside the event (it was
        not alarming in the `pre_steps` before the event). Stages that were
        already alarming, e.g. because of sensor drift, are ignored, which is
        what an operator would do. Falls back to `peak` if no alarm starts.
      * peak: the alarmed stage with the largest ratio during the event.
      * upstream: physics prior. Water flows P1 -> P6, so an upset spreads
        downstream within seconds. Among the stages whose alarm starts within
        `onset_window` steps of the first new alarm, pick the most upstream
        (lowest stage number). Falls back to `peak` if no alarm starts.
    Also reported: whether any alarmed stage is a true stage, and stage
    precision (share of alarmed stages that are true).
    """
    alarms = np.asarray(alarms, dtype=bool)
    per_event = []
    for (s, e), truth in zip(segments(labels), true_stages):
        ev = alarms[s:e]
        alarmed = [stages[j] for j in np.flatnonzero(ev.any(axis=0))]
        rec = {"start": int(s), "end": int(e), "true": list(truth), "alarmed": alarmed,
               "detected": bool(alarmed), "onset": None, "peak": None, "upstream": None}
        if alarmed:
            peak_j = int(np.argmax(np.where(ev.any(axis=0), ratio[s:e].max(axis=0), -np.inf)))
            rec["peak"] = stages[peak_j]
            before = alarms[max(s - pre_steps, 0):s].any(axis=0) if s > 0 else np.zeros(len(stages), bool)
            new = ev & ~before
            if new.any():
                first_t = np.where(new.any(axis=0), np.argmax(new, axis=0), np.iinfo(int).max)
                cand = np.flatnonzero(first_t == first_t.min())
                # ties: same step -> larger ratio at that step wins
                j = int(cand[np.argmax(ratio[s + first_t.min(), cand])])
                rec["onset"] = stages[j]
                early = np.flatnonzero(first_t <= first_t.min() + onset_window)
                rec["upstream"] = min(stages[k] for k in early)
            else:
                rec["onset"] = rec["upstream"] = rec["peak"]
        per_event.append(rec)

    known = [r for r in per_event if r["true"]]
    det = [r for r in known if r["detected"]]
    mean = lambda xs: float(np.mean(xs)) if xs else float("nan")
    return {
        "n_events": len(per_event),
        "n_known": len(known),
        "n_detected_known": len(det),
        # among detected events with known truth
        "onset_acc": mean([r["onset"] in r["true"] for r in det]),
        "peak_acc": mean([r["peak"] in r["true"] for r in det]),
        "upstream_acc": mean([r["upstream"] in r["true"] for r in det]),
        "any_hit": mean([bool(set(r["alarmed"]) & set(r["true"])) for r in det]),
        "stage_precision": mean([len(set(r["alarmed"]) & set(r["true"])) / len(r["alarmed"]) for r in det]),
        "mean_alarmed_stages": mean([len(r["alarmed"]) for r in det]),
        # over all events with known truth (a miss counts as wrong): end-to-end
        "onset_acc_all": mean([r["onset"] in r["true"] for r in known]),
        "events": per_event,
    }
