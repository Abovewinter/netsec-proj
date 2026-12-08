"""Run one (dataset, model, seed) experiment and write results/<name>.json + scores.

Example: python -m swatad.run --dataset swat --model gdn --seed 0
"""
import argparse
import json
import pickle
import time
from pathlib import Path

import numpy as np

from .alarms import (envelope_alarms, envelope_stage_alarms, envelope_tolerance, k_of_n, physical_mask,
                     stage_alarms, stage_ratio, stage_thresholds, stage_thresholds_fw)
from .data import load_split
from .localise import event_true_stages, load_raw_test_labels, localise_events
from .metrics import evaluate, threshold_best_f1, threshold_val_max, threshold_val_quantile
from .models.baselines import IForestDetector, PCADetector
from .models.gdn import GDNDetector
from .models.usad import USADDetector

RESULTS = Path("results")
MODELS_DIR = Path("models")

MODELS = {"pca": PCADetector, "iforest": IForestDetector, "usad": USADDetector, "gdn": GDNDetector}

# Paper hyperparameters per dataset (see IMPLEMENTATION_PLAN.md, Design / Models).
MODEL_DEFAULTS: dict[tuple[str, str], dict] = {
    ("swat", "pca"): {}, ("wadi", "pca"): {},
    ("swat", "iforest"): {}, ("wadi", "iforest"): {},
    ("swat", "usad"): {"window": 12}, ("wadi", "usad"): {"window": 10},
    ("swat", "gdn"): {"embed_dim": 64, "topk": 15}, ("wadi", "gdn"): {"embed_dim": 128, "topk": 30},
}
SEEDED = {"iforest", "usad", "gdn"}
PERSIST_K, PERSIST_N = 3, 5  # alarm if >= 3 of the last 5 steps (50 s) exceed the threshold


def build(dataset: str, model: str, seed: int, epochs: int | None, extra: dict) -> object:
    kw = dict(MODEL_DEFAULTS[(dataset, model)], **extra)
    if model in SEEDED:
        kw["seed"] = seed
    if epochs is not None and model in {"usad", "gdn"}:
        kw["epochs"] = epochs
    return MODELS[model](**kw)


def stage_localisation(dataset: str, labels: np.ndarray, stages: list[int],
                       stage_sets: dict[str, tuple[np.ndarray, np.ndarray]]) -> dict | None:
    """Score which stage each alarm names against the SWaT root-cause labels."""
    if dataset != "swat":
        return None          # no machine-readable root-cause list for WADI
    try:
        raw = load_raw_test_labels(dataset)
    except (FileNotFoundError, OSError) as exc:
        print(f"stage localisation skipped: {exc}")
        return None
    truth = event_true_stages(labels, raw)
    if truth is None:
        print("stage localisation skipped: raw attack segments do not match the root-cause list")
        return None
    return {blk: localise_events(ratio, alarms, stages, labels, truth)
            for blk, (ratio, alarms) in stage_sets.items()}


def main(argv: list[str] | None = None) -> dict:
    ap = argparse.ArgumentParser()
    ap.add_argument("--dataset", choices=["swat", "wadi"], required=True)
    ap.add_argument("--model", choices=list(MODELS), required=True)
    ap.add_argument("--seed", type=int, default=0)
    ap.add_argument("--epochs", type=int)
    ap.add_argument("--quick", action="store_true", help="5%% of train, 2 epochs: smoke test only")
    ap.add_argument("--config-from", choices=["swat", "wadi"],
                    help="use another dataset's hyperparameters (transfer experiment)")
    ap.add_argument("--norm-stats", choices=["val", "test", "rolling"],
                    help="GDN error normalisation: val (fixed), test (official code, not deployable), "
                         "rolling (causal drift-adaptive)")
    ap.add_argument("--norm-window", type=int,
                    help="rolling normalisation window in downsampled steps (default 8640 = 24 h)")
    ap.add_argument("--drift-tol", type=float,
                    help="drop sensors whose validation values exceed the train range by this factor")
    ap.add_argument("--tag", default="", help="suffix for the result file name")
    ap.add_argument("--reuse", action="store_true",
                    help="load the fitted model from models/<name>.pkl and skip training")
    ap.add_argument("--reuse-tag",
                    help="with --reuse: load the model saved under this tag instead of --tag, e.g. "
                         "--tag _rolling --reuse-tag '' re-scores swat_gdn_s0.pkl with new settings")
    args = ap.parse_args(argv)

    split = load_split(args.dataset, drift_tol=args.drift_tol)
    train = split.train[: max(len(split.train) // 20, 200)] if args.quick else split.train
    epochs = 2 if args.quick else args.epochs
    extra = {k: v for k, v in {"norm_stats": args.norm_stats, "norm_window": args.norm_window}.items()
             if v is not None}
    cfg_ds = args.config_from or args.dataset
    name = f"{args.dataset}_{args.model}{args.tag}_s{args.seed}"
    model_path = MODELS_DIR / f"{name}.pkl"
    if args.reuse:
        src_tag = args.tag if args.reuse_tag is None else args.reuse_tag
        src_path = MODELS_DIR / f"{args.dataset}_{args.model}{src_tag}_s{args.seed}.pkl"
        with src_path.open("rb") as f:
            det, train_seconds = pickle.load(f)
        print(f"loaded fitted model {src_path}")
        if extra and hasattr(det, "calibrate"):   # new scoring settings: recompute statistics only
            for k, v in extra.items():
                setattr(det, k, v)
            det.calibrate(split.val)
    else:
        det = build(cfg_ds, args.model, args.seed, epochs, extra)
        t0 = time.time()
        det.fit(train, split.val)
        train_seconds = time.time() - t0
        if not args.quick:
            MODELS_DIR.mkdir(exist_ok=True)
            with model_path.open("wb") as f:
                pickle.dump((det, train_seconds), f)
    scores, val_scores = det.score(split.test), det.score(split.val)
    labels = split.test_labels

    thresholds = {
        "best_f1": threshold_best_f1(scores, labels),
        "val_max": threshold_val_max(val_scores),
        "val_q999": threshold_val_quantile(val_scores, 0.999),
    }
    metrics = {k: evaluate(scores, labels, t) for k, t in thresholds.items()}
    # Plant-aware alarms (original modification); k, n fixed a priori, not tuned on labels.
    persisted = k_of_n(scores >= thresholds["val_q999"], PERSIST_K, PERSIST_N)
    metrics["val_q999_persist"] = evaluate(persisted, labels, 0.5)
    # Two-timescale alarm (original modification): fast channel = the score above,
    # slow channel = fixed operating envelope of physically bounded sensors.
    # Tolerances come from validation data only; no labels.
    tol = envelope_tolerance(split.val, split.columns)
    env = envelope_alarms(split.test, tol)
    slow = env.any(axis=1)
    fast = scores >= thresholds["val_q999"]
    metrics["envelope_persist"] = evaluate(k_of_n(slow, PERSIST_K, PERSIST_N), labels, 0.5)
    metrics["two_scale"] = evaluate((fast | slow).astype(np.int8), labels, 0.5)
    metrics["two_scale_persist"] = evaluate(k_of_n(fast | slow, PERSIST_K, PERSIST_N), labels, 0.5)
    envelope_info = {c: float(t) for c, t, m in zip(split.columns, tol, physical_mask(split.columns)) if m}
    stage_info, localisation = None, None
    if hasattr(det, "sensor_scores"):
        sensor, val_sensor = det.sensor_scores(split.test), det.sensor_scores(split.val)
        th = stage_thresholds(val_sensor, split.columns, 0.999)
        th_fw = stage_thresholds_fw(val_sensor, split.columns, 0.999)
        stage_sets = {}
        for blk, t in {"stage_q999": th, "stage_fw": th_fw}.items():
            alarms, stages = stage_alarms(sensor, split.columns, t)
            ratio, _ = stage_ratio(sensor, split.columns, t)
            any_stage = alarms.any(axis=1)
            metrics[blk] = evaluate(any_stage.astype(np.int8), labels, 0.5)
            metrics[f"{blk}_persist"] = evaluate(k_of_n(any_stage, PERSIST_K, PERSIST_N), labels, 0.5)
            persist_cols = np.stack([k_of_n(a, PERSIST_K, PERSIST_N) for a in alarms.T], axis=1).astype(bool)
            stage_sets[blk] = (ratio, alarms)
            stage_sets[f"{blk}_persist"] = (ratio, persist_cols)
        # two-timescale per stage: family-wise fast alarms OR the stage's envelope alarms
        env_stage, _ = envelope_stage_alarms(env, split.columns)
        fw_alarms, _ = stage_alarms(sensor, split.columns, th_fw)
        fw_ratio, _ = stage_ratio(sensor, split.columns, th_fw)
        two = fw_alarms | env_stage
        metrics["stage_fw_two_scale"] = evaluate(two.any(axis=1).astype(np.int8), labels, 0.5)
        metrics["stage_fw_two_scale_persist"] = evaluate(k_of_n(two.any(axis=1), PERSIST_K, PERSIST_N), labels, 0.5)
        stage_sets["stage_fw_two_scale"] = (fw_ratio, two)
        stage_sets["stage_fw_two_scale_persist"] = (
            fw_ratio, np.stack([k_of_n(a, PERSIST_K, PERSIST_N) for a in two.T], axis=1).astype(bool))
        stage_info = {"stages": stages, "thresholds": th, "thresholds_fw": th_fw}
        localisation = stage_localisation(args.dataset, labels, stages, stage_sets)
    out = {
        "config": {**vars(args), "model_kwargs": {k: v for k, v in vars(det).items()
                                                  if isinstance(v, (int, float, str))},
                   "n_train": len(train), "n_test": len(labels), "n_sensors": len(split.columns)},
        "train_seconds": train_seconds,
        "history": getattr(det, "history", None),
        "metrics": metrics,
        "stage_alarms": stage_info,
        "stage_localisation": localisation,
        "envelope_tolerance": envelope_info,
    }
    RESULTS.mkdir(exist_ok=True)
    (RESULTS / f"{name}.json").write_text(json.dumps(out, indent=2, default=float))
    arrays = {"scores": scores, "labels": labels, "val_scores": val_scores}
    if stage_info:
        arrays["sensor_scores"] = sensor.astype(np.float32)
        arrays["val_sensor_scores"] = val_sensor.astype(np.float32)
    np.savez_compressed(RESULTS / f"{name}_scores.npz", columns=np.array(split.columns), **arrays)
    m = out["metrics"]
    if localisation:
        print("stage localisation (detected events with known attacked stage): " + " | ".join(
            f"{k}: onset {v['onset_acc']:.2f} peak {v['peak_acc']:.2f} upstream {v['upstream_acc']:.2f} "
            f"any {v['any_hit']:.2f} "
            f"({v['n_detected_known']}/{v['n_known']})" for k, v in localisation.items()))
    print(f"{name}: train {train_seconds:.0f}s | " + " | ".join(
        f"{k}: F1={v['f1']:.3f} PA-F1={v['pa_f1']:.3f} compF1={v['composite_f1']:.3f} "
        f"events={v['n_detected']}/{v['n_events']}" for k, v in m.items()))
    return out


if __name__ == "__main__":
    main()
