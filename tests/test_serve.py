import numpy as np
import pytest

from swatad.serve import Replay


def make_replay(chunk=4, settle=0):
    labels = np.zeros(100, dtype=np.int8)
    labels[20:30] = 1   # event 0: P101 attack, stage 1 alarms from step 26
    labels[60:70] = 1   # event 1: LIT301 attack, never alarms
    alarms = np.zeros((100, 3), dtype=bool)   # stages 1, 3, 6
    alarms[26:32, 0] = True
    alarms[45, 2] = True   # a false alarm on stage 6 in normal data
    return Replay(alarms, [1, 3, 6], labels, [["P101"], ["LIT301"]], chunk=chunk, settle=settle)


def test_detection_advances_through_the_matched_attack():
    r = make_replay()
    t = {"attackId": "a", "componentId": "P101", "stage": 1}
    first = r.check([t], [t])["targetResults"][0]
    assert first["event"] == 0 and first["rootCauses"] == ["P101"] and not first["detected"]
    assert r.check([t], [t])["targetResults"][0]["detected"] is False   # no recheck: cached
    assert r.check([t], [t], recheck=True)["targetResults"][0]["detected"] is True   # 20..28 covers 26


def test_missed_attack_stays_missed_after_the_event():
    r = make_replay()
    t = {"attackId": "b", "componentId": "T301", "stage": 3}
    for _ in range(10):
        res = r.check([t], [t], recheck=True)["targetResults"][0]
    assert res["event"] == 1 and not res["detected"] and res["replayed"][1] == 75   # end + grace


def test_stage_fallback_and_unknown_component():
    r = make_replay()
    assert r.check([{"attackId": "c", "componentId": "PLC3", "stage": 3}], [])["targetResults"][0]["event"] == 1
    with pytest.raises(ValueError):
        r.check([{"attackId": "d", "componentId": "PLC5", "stage": 5}], [])


def test_plant_view_reports_model_false_alarms_from_normal_data():
    r = make_replay(chunk=5, settle=5)   # skips the stage-1 tail at 30..31
    seen = [r.check([], [])["predictedStages"] for _ in range(len(r.normal))]
    assert [6] in seen and seen.count([]) == len(seen) - 1
