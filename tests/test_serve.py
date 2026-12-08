import json
import threading
import urllib.error
import urllib.request

import numpy as np
import pytest

from swatad.alarms import _stage_max, k_of_n, stage_alarms
from swatad.models.base import seed_everything
from swatad.models.gdn import _GDN, GDNDetector
from swatad.serve import LiveScorer, LiveStream, Step, make_handler

COLS = ["LIT101", "P101", "AIT201", "P201", "LIT301", "MV301", "FIT601", "P601"]


def random_gdn(norm_window: int, gate: bool = True) -> tuple[GDNDetector, np.ndarray]:
    seed_everything(0)
    det = GDNDetector(window=5, embed_dim=8, topk=3, norm_stats="rolling", norm_window=norm_window, norm_gate=gate)
    det.model = _GDN(len(COLS), 5, 8, 3)
    rng = np.random.default_rng(0)
    val = rng.random((60, len(COLS))).astype(np.float32)
    det.calibrate(val)
    test = np.cumsum(rng.normal(0, 0.05, (220, len(COLS))), axis=0).astype(np.float32) + 0.5
    test[120:140, 2] += 2.0
    return det, test


@pytest.mark.parametrize("gate", [True, False])
def test_live_scoring_matches_batch(gate):
    det, test = random_gdn(norm_window=40, gate=gate)
    batch = det.sensor_scores(test)
    per, stages = _stage_max(batch, COLS)
    th = {s: float(np.quantile(per[:, j], 0.8)) for j, s in enumerate(stages)}
    raw, stages = stage_alarms(batch, COLS, th)
    persisted = np.stack([k_of_n(a, 3, 5) for a in raw.T], axis=1).astype(bool)
    assert 0 < persisted.sum() < persisted.size

    live = LiveScorer(det, COLS, th, test)
    for t in range(5, len(test)):
        s = live.step(test[t])
        assert s.t == t
        np.testing.assert_allclose(s.norm, batch[t], rtol=1e-4, atol=1e-4)
        assert (s.alarms == persisted[t]).all(), t

    live.reset(150)
    for t in range(150, len(test)):
        s = live.step(test[t])
        np.testing.assert_allclose(s.norm, batch[t], rtol=1e-4, atol=1e-4)
        assert (s.alarms == persisted[t]).all(), t


class FakeScorer:
    def __init__(self, alarms: np.ndarray, stages: list[int], n_cols: int):
        self.alarms, self.stages, self.w, self.n = alarms, stages, 5, 5
        self.clean = np.full((len(alarms), n_cols), 0.2, dtype=np.float32)
        self.fed: dict[int, np.ndarray] = {}
        self.t = self.w

    def reset(self, t: int) -> None:
        self.t = int(np.clip(t, self.w, len(self.clean) - 1))

    def step(self, x: np.ndarray) -> Step:
        self.fed[self.t] = x.copy()
        out = Step(self.t, x, self.alarms[self.t])
        self.t += 1
        return out


def make_stream(alarms_at: dict[int, list[int]], length: int = 200, settle: int = 10):
    stages = [1, 2, 3, 6]
    alarms = np.zeros((length, 4), dtype=bool)
    for t, sts in alarms_at.items():
        for s in sts:
            alarms[t, stages.index(s)] = True
    labels = np.zeros(length, dtype=np.int8)
    labels[20:30] = labels[80:90] = labels[120:130] = 1
    scorer = FakeScorer(alarms, stages, len(COLS))
    lo, hi = np.zeros(len(COLS)), np.ones(len(COLS))
    return LiveStream(scorer, labels, [["P101"], [], ["LIT301"]], COLS, lo, hi, settle=settle)


def run_to(stream: LiveStream, t: int) -> dict:
    tick = None
    while stream.scorer.t <= t:
        tick = stream.step()
    return tick


def test_recorded_attack_is_detected_live_and_then_settles():
    stream = make_stream({26: [1], 31: [1, 3], 50: [3]})
    tick = run_to(stream, 20)
    assert [(a["componentId"], a["source"], a["detected"]) for a in tick["attacks"]] == [("P101", "recorded", False)]
    assert tick["recorded"] == {"event": 0, "rootCauses": ["P101"], "components": ["P101"]}
    tick = run_to(stream, 26)
    assert tick["attacks"][0]["detectedAt"] == 26 and tick["falseAlarms"] == []
    tick = run_to(stream, 31)
    assert tick["attacks"] and tick["falseAlarms"] == [3]
    tick = run_to(stream, 35)
    assert tick["attacks"] == []
    assert run_to(stream, 50)["falseAlarms"] == [3]


def test_an_alarm_already_on_when_an_attack_starts_earns_no_credit():
    stream = make_stream({t: [1] for t in [*range(17, 24), 27]})
    assert run_to(stream, 23)["attacks"][0]["detected"] is False
    tick = run_to(stream, 27)
    assert tick["attacks"][0]["detected"] is True and tick["attacks"][0]["detectedAt"] == 27


def test_unknown_target_attack_reports_no_false_alarms():
    stream = make_stream({85: [2]})
    tick = run_to(stream, 85)
    assert tick["recorded"]["components"] == [] and tick["attacks"] == []
    assert tick["alarms"] == [2] and tick["falseAlarms"] == []


def test_injected_attack_tampers_with_its_signal_and_is_detected():
    stream = make_stream({60: [1], 61: [1], 62: [6]})
    run_to(stream, 49)
    a = stream.inject("x", "P101", variant=0)
    assert (a["stage"], a["tags"], a["start"]) == (1, ["P101"], 50)
    tick = run_to(stream, 55)
    assert stream.scorer.fed[55][COLS.index("P101")] == 1.0
    assert stream.scorer.fed[55][COLS.index("LIT101")] == pytest.approx(0.2)
    assert tick["attacks"][0]["detected"] is False
    tick = run_to(stream, 62)
    assert tick["attacks"][0]["detected"] is True and tick["falseAlarms"] == [6]
    assert stream.stop("x") and not stream.stop("x")
    assert run_to(stream, 64)["attacks"] == []


def test_injected_variants_on_an_analog_signal():
    stream = make_stream({})
    run_to(stream, 39)
    stream.inject("step", "T101", 0)
    stream.inject("osc", "dosing-0", 2)
    run_to(stream, 45)
    lit, p201 = COLS.index("LIT101"), COLS.index("P201")
    assert [round(float(stream.scorer.fed[t][lit]), 3) for t in (40, 45)] == [1.0, 1.0]
    assert [round(float(stream.scorer.fed[t][p201]), 3) for t in range(40, 46)] == [1, 0.2, 1, 0.2, 1, 0.2]
    lit301 = COLS.index("LIT301")
    stream.scorer.clean[:, lit301] = np.linspace(0, 1, len(stream.scorer.clean))
    stream.inject("freeze", "T301", 1)
    run_to(stream, 50)
    assert stream.scorer.fed[50][lit301] == pytest.approx(stream.scorer.clean[46, lit301])
    with pytest.raises(ValueError):
        stream.inject("cmd", "PLC3", 0)


def test_recorded_attacks_show_on_their_equipment_and_the_recording_loops():
    stream = make_stream({})
    assert run_to(stream, 120)["attacks"][0]["componentId"] == "T301"
    first = stream.tick["attacks"][0]["id"]
    tick = run_to(stream, 199)
    assert tick["t"] == 199 and tick["attacks"] == []
    tick = stream.step()
    assert tick["t"] == 5
    assert run_to(stream, 120)["attacks"][0]["id"] != first


def test_http_endpoints():
    stream = make_stream({})
    from http.server import ThreadingHTTPServer
    server = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(stream))
    server.daemon_threads = True
    threading.Thread(target=server.serve_forever, daemon=True).start()
    url = f"http://127.0.0.1:{server.server_address[1]}"

    def post(path, body):
        req = urllib.request.Request(url + path, json.dumps(body).encode(), {"Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(req) as r:
                return r.status, json.loads(r.read())
        except urllib.error.HTTPError as e:
            return e.code, json.loads(e.read())

    try:
        assert post("/inject", {"attackId": "a", "componentId": "T101"})[1]["stage"] == 1
        assert post("/inject", {"attackId": "b", "componentId": "nope"})[0] == 400
        assert post("/inject", {"componentId": "UV"})[0] == 400
        assert post("/nope", {})[0] == 404
        assert post("/stop", {"attackId": "a"}) == (200, {"stopped": True})
        stream.step()
        with urllib.request.urlopen(url + "/stream", timeout=5) as r:
            assert r.headers["Content-Type"] == "text/event-stream"
            line = r.readline().decode()
        assert line.startswith("data: ") and json.loads(line[6:])["t"] == 5
    finally:
        server.shutdown()
