import numpy as np

from swatad.data import downsample_median
from swatad.localise import SWAT_ROOT_CAUSES, event_true_stages, localise_events


def raw_with_events(starts_lens, T):
    lab = np.zeros(T, dtype=np.int8)
    for s, n in starts_lens:
        lab[s:s + n] = 1
    return lab


def test_root_cause_list_shape():
    assert len(SWAT_ROOT_CAUSES) == 35
    assert sum(not c for c in SWAT_ROOT_CAUSES) == 2


def test_event_true_stages_maps_by_overlap():
    causes = [["LIT101"], ["AIT202", "P302"], [], ["FIT401"]]
    # events 3 and 4 are 5 raw steps apart: they merge after 10x downsampling
    raw = raw_with_events([(100, 50), (300, 80), (600, 40), (645, 40)], 1000)
    _, ds = downsample_median(np.zeros((1000, 1)), raw, 10)
    truth = event_true_stages(ds, raw, 10, causes)
    assert truth == [[1], [2, 3], [4]]          # merged event: unknown + stage 4


def test_event_true_stages_rejects_mismatch():
    raw = raw_with_events([(100, 50)], 1000)
    _, ds = downsample_median(np.zeros((1000, 1)), raw, 10)
    assert event_true_stages(ds, raw, 10, [["LIT101"], ["P302"]]) is None


def test_localise_onset_ignores_stage_already_alarming():
    stages = [1, 3, 4]
    T = 60
    labels = np.zeros(T, dtype=np.int8)
    labels[20:30] = 1
    alarms = np.zeros((T, 3), dtype=bool)
    ratio = np.zeros((T, 3))
    alarms[:, 2] = True                         # stage 4 drifts: alarms all the time
    ratio[:, 2] = 5.0                           # ...and loudly
    alarms[23:30, 1] = True                     # stage 3 starts alarming during the attack
    ratio[23:30, 1] = 2.0
    out = localise_events(ratio, alarms, stages, labels, [[3]])
    ev = out["events"][0]
    assert ev["alarmed"] == [3, 4]
    assert ev["onset"] == 3                     # new alarm wins
    assert ev["peak"] == 4                      # the loudest is the drifting stage
    assert out["onset_acc"] == 1.0 and out["peak_acc"] == 0.0
    assert out["any_hit"] == 1.0 and out["stage_precision"] == 0.5


def test_localise_missed_and_unknown_events():
    stages = [1, 2]
    labels = np.zeros(50, dtype=np.int8)
    labels[5:10] = 1
    labels[20:25] = 1
    labels[40:45] = 1
    alarms = np.zeros((50, 2), dtype=bool)
    alarms[6, 0] = True                         # event 1 detected at stage 1
    out = localise_events(alarms.astype(float) * 2, alarms, stages, labels, [[1], [2], []])
    assert out["n_known"] == 2 and out["n_detected_known"] == 1
    assert out["onset_acc"] == 1.0
    assert out["onset_acc_all"] == 0.5          # the missed event counts as wrong
    assert out["events"][1]["onset"] is None


def test_localise_upstream_prefers_earliest_upstream_stage():
    stages = [1, 2, 5]
    T = 40
    labels = np.zeros(T, dtype=np.int8)
    labels[10:20] = 1
    alarms = np.zeros((T, 3), dtype=bool)
    ratio = np.zeros((T, 3))
    alarms[11:20, 2] = True; ratio[11:20, 2] = 4.0      # downstream stage 5 first and loudest
    alarms[13:20, 0] = True; ratio[13:20, 0] = 1.5      # stage 1 two steps later
    alarms[18:20, 1] = True; ratio[18:20, 1] = 1.2      # stage 2 too late to count
    out = localise_events(ratio, alarms, stages, labels, [[1]], onset_window=3)
    ev = out["events"][0]
    assert (ev["onset"], ev["peak"], ev["upstream"]) == (5, 5, 1)
    assert out["upstream_acc"] == 1.0
