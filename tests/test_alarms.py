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
