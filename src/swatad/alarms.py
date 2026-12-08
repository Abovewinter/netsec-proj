import re

import numpy as np


def stage_of(column: str) -> int:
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
    per_stage, stages = _stage_max(val_sensor_scores, columns)
    target = 1.0 - q

    def union_rate(level: float) -> tuple[float, np.ndarray]:
        th = np.quantile(per_stage, level, axis=0)
        return float((per_stage >= th).any(axis=1).mean()), th

    lo, hi = q, 1.0
    for _ in range(iters):
        mid = (lo + hi) / 2
        rate, _ = union_rate(mid)
        lo, hi = (mid, hi) if rate > target else (lo, mid)
    _, th = union_rate(hi)
    return {s: float(t) for s, t in zip(stages, th)}


def stage_ratio(sensor_scores: np.ndarray, columns: list[str],
                thresholds: dict[int, float]) -> tuple[np.ndarray, list[int]]:
    per_stage, stages = _stage_max(sensor_scores, columns)
    th = np.array([thresholds[s] for s in stages])
    return 1.0 + (per_stage - th) / np.maximum(np.abs(th), 1e-6), stages


def stage_alarms(sensor_scores: np.ndarray, columns: list[str],
                 thresholds: dict[int, float]) -> tuple[np.ndarray, list[int]]:
    per_stage, stages = _stage_max(sensor_scores, columns)
    return per_stage >= np.array([thresholds[s] for s in stages]), stages


def k_of_n(pred: np.ndarray, k: int, n: int) -> np.ndarray:
    c = np.concatenate([[0], np.cumsum(np.asarray(pred, dtype=int))])
    t = np.arange(1, len(pred) + 1)
    window_sum = c[t] - c[np.maximum(t - n, 0)]
    return (window_sum >= k).astype(np.int8)
