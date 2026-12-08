import json

import numpy as np

from swatad import run
from swatad.data import Split


def fake_split(dataset, **_):
    rng = np.random.default_rng(0)
    test_labels = np.zeros(300, dtype=np.int8)
    test_labels[200:220] = 1
    test = rng.random((300, 3)).astype(np.float32)
    test[200:220] += 3
    return Split(train=rng.random((400, 3)).astype(np.float32), val=rng.random((100, 3)).astype(np.float32),
                 test=test, test_labels=test_labels, columns=["FIT101", "LIT301", "P602"])


def wide_split(dataset, **_):
    """18 sensors over 6 stages (GDN's default top-k is 15); attack on stage 3."""
    rng = np.random.default_rng(0)
    cols = [f"FIT{s}0{i}" for s in range(1, 7) for i in range(1, 4)]
    t = np.arange(900)[:, None]
    base = (0.5 + 0.4 * np.sin(2 * np.pi * t / 40 + rng.uniform(0, 6, len(cols)))).astype(np.float32)
    test = base[600:].copy() + 0.01 * rng.standard_normal((300, len(cols))).astype(np.float32)
    labels = np.zeros(300, dtype=np.int8)
    labels[200:220] = 1
    test[200:220, 6:9] += 2
    return Split(train=base[:500], val=base[500:600], test=test, test_labels=labels, columns=cols)


def test_run_quick(tmp_path, monkeypatch):
    monkeypatch.setattr(run, "load_split", fake_split)
    monkeypatch.setattr(run, "RESULTS", tmp_path)
    run.main(["--dataset", "swat", "--model", "pca", "--seed", "0", "--quick"])
    out = json.loads((tmp_path / "swat_pca_s0.json").read_text())
    assert {"best_f1", "val_max", "val_q999", "val_q999_persist"} <= set(out["metrics"])
    assert out["metrics"]["best_f1"]["f1"] > 0.5
    assert (tmp_path / "swat_pca_s0_scores.npz").exists()


def test_run_gdn_stage_localisation_and_rescore(tmp_path, monkeypatch):
    monkeypatch.setattr(run, "load_split", wide_split)
    monkeypatch.setattr(run, "RESULTS", tmp_path)
    monkeypatch.setattr(run, "MODELS_DIR", tmp_path / "models")
    monkeypatch.setattr(run, "load_raw_test_labels", lambda ds: np.zeros(3000, np.int8))
    monkeypatch.setattr(run, "event_true_stages", lambda labels, raw: [[3]])
    run.main(["--dataset", "swat", "--model", "gdn", "--seed", "0", "--epochs", "1"])
    out = json.loads((tmp_path / "swat_gdn_s0.json").read_text())
    assert {"stage_q999", "stage_fw", "stage_fw_persist"} <= set(out["metrics"])
    assert len(out["stage_alarms"]["thresholds_fw"]) == 6
    loc = out["stage_localisation"]
    assert set(loc) == {"stage_q999", "stage_q999_persist", "stage_fw", "stage_fw_persist",
                        "stage_fw_two_scale", "stage_fw_two_scale_persist"}
    assert {"two_scale", "two_scale_persist", "stage_fw_two_scale_persist"} <= set(out["metrics"])
    ev = loc["stage_fw"]["events"][0]
    assert ev["detected"] and ev["onset"] == 3     # the attacked stage is named first

    # re-score the saved model with rolling normalisation, no retraining
    run.main(["--dataset", "swat", "--model", "gdn", "--seed", "0", "--reuse", "--reuse-tag", "",
              "--tag", "_rolling", "--norm-stats", "rolling", "--norm-window", "50"])
    out2 = json.loads((tmp_path / "swat_gdn_rolling_s0.json").read_text())
    assert out2["config"]["model_kwargs"]["norm_stats"] == "rolling"
    assert out2["config"]["model_kwargs"]["norm_window"] == 50
    assert not (tmp_path / "models" / "swat_gdn_rolling_s0.pkl").exists()


def test_localisation_skipped_for_wadi(tmp_path, monkeypatch):
    monkeypatch.setattr(run, "load_split", wide_split)
    monkeypatch.setattr(run, "RESULTS", tmp_path)
    run.main(["--dataset", "wadi", "--model", "gdn", "--seed", "0", "--quick", "--config-from", "swat"])
    out = json.loads((tmp_path / "wadi_gdn_s0.json").read_text())
    assert out["stage_localisation"] is None and "stage_fw" in out["metrics"]
