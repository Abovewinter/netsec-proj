"""Plant-aware alarm logic (original modification).

Instead of one global threshold on the max sensor score, each process stage
(SWaT P1-P6, WADI 1/2/3) gets its own threshold from validation data, so an
alarm also says *which stage* looks attacked. k-of-n persistence suppresses
one-off spikes.

Two ways to set the per-stage thresholds from validation data:
  * stage_thresholds: each stage at the q-quantile of its own score. With S
    stages the plant-wide false-alarm rate is up to S x (1 - q).
  * stage_thresholds_fw (family-wise): one common quantile level for all
    stages, chosen so that the share of validation steps where *any* stage
    alarms equals the target (1 - q). Same alarm budget as one global
    threshold, so stage alarms no longer cost extra false alarms.
"""
import re

import numpy as np

# Two-timescale alarm (original modification). The fast channel is the GDN
# score with its rolling 24 h baseline: good at sudden change, but a slow
# enough manipulation is absorbed into that baseline ("boiling frog"). The slow
# channel is a fixed operating envelope that never adapts: each physically
# bounded sensor (tank level, flow, pressure) must stay inside the range it
# showed in training. Chemical analysers (AIT) are excluded because their
# chemistry drifts naturally; pumps and valves are on/off states.
PHYSICAL_PREFIXES = ("LIT", "FIT", "DPIT", "PIT")


def stage_of(column: str) -> int:
    """Process stage = first digit in the tag name (FIT101 -> 1, 2B_AIT_001_PV -> 2).

    Tags with no digit (WADI's LEAK_DIFF_PRESSURE etc.) are plant-wide: stage 0.
    """
    m = re.search(r"\d", column)
    return int(m.group()) if m else 0


def _stage_max(sensor_scores: np.ndarray, columns: list[str]) -> tuple[np.ndarray, list[int]]:
    stage_ids = np.array([stage_of(c) for c in columns])
    stages = sorted(set(stage_ids.tolist()))
    return np.stack([sensor_scores[:, stage_ids == s].max(axis=1) for s in stages], axis=1), stages


def stage_thresholds(val_sensor_scores: np.ndarray, columns: list[str], q: float = 0.999) -> dict[int, float]:
    per_stage, stages = _stage_max(val_sensor_scores, columns)
    return {s: float(np.quantile(per_stage[:, i], q)) for i, s in enumerate(stages)}


def stage_thresholds_fw(val_sensor_scores: np.ndarray, columns: list[str],
                        q: float = 0.999, iters: int = 50) -> dict[int, float]:
    """Per-stage thresholds whose *union* alarms on (1 - q) of validation steps."""
    per_stage, stages = _stage_max(val_sensor_scores, columns)
    target = 1.0 - q

    def union_rate(level: float) -> tuple[float, np.ndarray]:
        th = np.quantile(per_stage, level, axis=0)
        return float((per_stage >= th).any(axis=1).mean()), th   # >= as in stage_alarms

    lo, hi = q, 1.0                      # level q: rate >= target; level 1 (each stage max): fewest alarms
    for _ in range(iters):               # bisection on the common quantile level
        mid = (lo + hi) / 2
        rate, _ = union_rate(mid)
        lo, hi = (mid, hi) if rate > target else (lo, mid)
    _, th = union_rate(hi)
    return {s: float(t) for s, t in zip(stages, th)}


def stage_ratio(sensor_scores: np.ndarray, columns: list[str],
                thresholds: dict[int, float]) -> tuple[np.ndarray, list[int]]:
    """(T, n_stages) how far each stage is above its threshold; >= 1 means it alarms.

    Equals score / threshold for positive thresholds and stays monotone (and
    comparable across stages) if a threshold is zero or negative.
    """
    per_stage, stages = _stage_max(sensor_scores, columns)
    th = np.array([thresholds[s] for s in stages])
    return 1.0 + (per_stage - th) / np.maximum(np.abs(th), 1e-6), stages


def stage_alarms(sensor_scores: np.ndarray, columns: list[str],
                 thresholds: dict[int, float]) -> tuple[np.ndarray, list[int]]:
    """(T, n_stages) boolean alarms and the stage id of each column."""
    per_stage, stages = _stage_max(sensor_scores, columns)
    return per_stage >= np.array([thresholds[s] for s in stages]), stages


def k_of_n(pred: np.ndarray, k: int, n: int) -> np.ndarray:
    """Alarm at t when at least k of the last n steps (t-n+1..t) alarmed."""
    c = np.concatenate([[0], np.cumsum(np.asarray(pred, dtype=int))])
    t = np.arange(1, len(pred) + 1)
    window_sum = c[t] - c[np.maximum(t - n, 0)]
    return (window_sum >= k).astype(np.int8)


def physical_mask(columns: list[str]) -> np.ndarray:
    """True for physically bounded sensors (levels, flows, pressures)."""
    return np.array([c.startswith(PHYSICAL_PREFIXES) for c in columns])


def envelope_tolerance(val_scaled: np.ndarray, columns: list[str], base: float = 0.05,
                       margin: float = 0.02) -> np.ndarray:
    """Per-sensor tolerance beyond the train range [0, 1], from validation data only.

    tol = max(base, how far validation already strays outside [0, 1] + margin), so the
    slow channel is quiet on normal data. Non-physical sensors get +inf (never alarm).
    """
    excursion = np.maximum(np.maximum(-val_scaled.min(axis=0), val_scaled.max(axis=0) - 1.0), 0.0)
    tol = np.maximum(base, excursion + margin)
    return np.where(physical_mask(columns), tol, np.inf)


def envelope_alarms(x_scaled: np.ndarray, tol: np.ndarray) -> np.ndarray:
    """(T, N) True where a sensor is outside its training range by more than its tolerance."""
    return (x_scaled < -tol) | (x_scaled > 1.0 + tol)


def envelope_stage_alarms(env: np.ndarray, columns: list[str]) -> tuple[np.ndarray, list[int]]:
    """(T, n_stages) slow-channel alarms per stage, same stage order as stage_alarms."""
    stage_ids = np.array([stage_of(c) for c in columns])
    stages = sorted(set(stage_ids.tolist()))
    return np.stack([env[:, stage_ids == s].any(axis=1) for s in stages], axis=1), stages
