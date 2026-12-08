import numpy as np

from swatad.alarms import k_of_n, stage_alarms, stage_of, stage_thresholds

COLS = ["FIT101", "LIT101", "AIT301", "P602"]


def test_stage_of():
    assert stage_of("FIT101") == 1
    assert stage_of("P602") == 6
    assert stage_of("2B_AIT_001_PV") == 2
    assert stage_of("1_P_001_STATUS") == 1
    assert stage_of("LEAK_DIFF_PRESSURE") == 0   # plant-wide WADI tag


def test_k_of_n():
    np.testing.assert_array_equal(k_of_n(np.array([1, 0, 1, 1, 0, 0]), k=2, n=3), [0, 0, 1, 1, 1, 0])


def test_stage_alarms_localise():
    rng = np.random.default_rng(0)
    val = rng.random((1000, 4))
    test = rng.random((50, 4))
    test[20, 2] = 10.0                     # AIT301 -> stage 3
    th = stage_thresholds(val, COLS, q=0.999)
    assert sorted(th) == [1, 3, 6]
    alarms, stages = stage_alarms(test, COLS, th)
    assert stages == [1, 3, 6]
    assert alarms.shape == (50, 3)
    assert alarms[20].tolist() == [False, True, False]
    assert alarms[:, 1].sum() == 1


def test_stage_thresholds_fw_keeps_global_alarm_budget():
    from swatad.alarms import stage_thresholds_fw
    rng = np.random.default_rng(1)
    val = rng.standard_normal((20000, 4))
    cols = ["FIT101", "LIT201", "AIT301", "P602"]          # 4 stages
    per = stage_thresholds(val, cols, q=0.99)
    fw = stage_thresholds_fw(val, cols, q=0.99)
    union = lambda th: (val >= np.array([th[s] for s in sorted(th)])).any(axis=1).mean()
    assert union(per) > 0.03                    # independent stages: ~4 x 1%
    assert abs(union(fw) - 0.01) < 0.002        # family-wise: the 1% budget
    assert all(fw[s] > per[s] for s in per)     # stricter per stage


def test_stage_ratio():
    from swatad.alarms import stage_ratio
    scores = np.array([[1.0, 4.0, 2.0, 0.5]])
    ratio, stages = stage_ratio(scores, COLS, {1: 2.0, 3: 2.0, 6: 1.0})
    assert stages == [1, 3, 6]
    np.testing.assert_allclose(ratio[0], [2.0, 1.0, 0.5])   # stage 1 = max(FIT101, LIT101) = 4


def test_envelope_only_physical_sensors_and_val_calibrated():
    from swatad.alarms import envelope_alarms, envelope_tolerance, physical_mask
    cols = ["LIT101", "AIT201", "P101", "PIT502"]
    assert physical_mask(cols).tolist() == [True, False, False, True]
    val = np.full((100, 4), 0.5)
    val[10, 3] = 1.09                        # PIT502 already strays 9% on normal data
    tol = envelope_tolerance(val, cols)
    assert tol[0] == 0.05 and np.isinf(tol[1]) and np.isinf(tol[2])
    assert abs(tol[3] - 0.11) < 1e-9         # its excursion + 2% margin
    assert not envelope_alarms(val, tol).any()   # quiet on validation by construction
    x = np.array([[0.5, 9.0, 9.0, 0.5],      # analyser and pump far out: ignored
                  [1.06, 0.5, 0.5, 1.10],    # level out (> 1.05); PIT502 inside its 1.11
                  [-0.2, 0.5, 0.5, 0.5]])
    np.testing.assert_array_equal(envelope_alarms(x, tol).any(axis=1), [False, True, True])


def test_slow_ramp_beats_rolling_baseline_but_not_envelope():
    """The boiling frog in miniature: a ramp slow enough to be absorbed by a moving
    median is still caught once it leaves the fixed envelope."""
    from swatad.alarms import envelope_alarms, envelope_tolerance
    T = 2000
    x = np.full(T, 0.5) + 0.01 * np.sin(np.arange(T))
    x[500:] += np.linspace(0, 1.0, T - 500)          # slow ramp from 0.5 to 1.5
    win = 300
    med = np.array([np.median(x[max(0, t - win):t]) if t else x[0] for t in range(T)])
    fast = np.abs(x - med) > 0.5                       # moving baseline never sees a big jump
    tol = envelope_tolerance(np.full((50, 1), 0.5), ["LIT101"])
    slow = envelope_alarms(x[:, None], tol)[:, 0]
    assert not fast.any()
    assert slow.any() and np.argmax(slow) > 500
