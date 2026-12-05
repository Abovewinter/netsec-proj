"""End to end on synthetic SWaT-shaped data: train with run.main, load with serve, query over HTTP."""
import json
import threading
import urllib.request
from http.server import HTTPServer
from pathlib import Path

import numpy as np
import pandas as pd

from swatad import run, serve
from swatad.alarms import stage_of
from swatad.localise import SWAT_ROOT_CAUSES

SWAT_COLUMNS = (
    "FIT101 LIT101 MV101 P101 P102 AIT201 AIT202 AIT203 FIT201 MV201 P201 P202 P203 P204 P205 P206 "
    "DPIT301 FIT301 LIT301 MV301 MV302 MV303 MV304 P301 P302 AIT401 AIT402 FIT401 LIT401 P401 P402 "
    "P403 P404 UV401 AIT501 AIT502 AIT503 AIT504 FIT501 FIT502 FIT503 FIT504 P501 P502 PIT501 PIT502 "
    "PIT503 FIT601 P601 P602 P603").split()


def test_component_tags_are_swat_signals():
    assert len(SWAT_COLUMNS) == 51
    assert {t for ts in serve.COMPONENT_TAGS.values() for t in ts} <= set(SWAT_COLUMNS)
    assert {t for ts in SWAT_ROOT_CAUSES for t in ts} <= set(SWAT_COLUMNS)


def write_fake_swat(root: Path) -> None:
    rng = np.random.default_rng(0)
    phase = rng.uniform(0, 6, len(SWAT_COLUMNS))

    def signals(n, t0):
        t = np.arange(t0, t0 + n)[:, None] / 300.0
        return np.sin(t + phase) + 0.05 * rng.standard_normal((n, len(SWAT_COLUMNS)))

    train = pd.DataFrame(signals(26000, 0), columns=SWAT_COLUMNS).assign(label=0)
    x, labels = signals(35 * 400 + 400, 26000), np.zeros(35 * 400 + 400, np.int8)
    for i, causes in enumerate(SWAT_ROOT_CAUSES):
        s = 400 + i * 400
        labels[s:s + 120] = 1
        for c in causes:
            x[s:s + 120, SWAT_COLUMNS.index(c)] += 4.0
    test = pd.DataFrame(x, columns=SWAT_COLUMNS).assign(label=labels)
    (root / "data/processed").mkdir(parents=True)
    train.to_parquet(root / "data/processed/swat_train.parquet")
    test.to_parquet(root / "data/processed/swat_test.parquet")


def test_train_then_serve(tmp_path, monkeypatch):
    write_fake_swat(tmp_path)
    monkeypatch.chdir(tmp_path)
    run.main(["--dataset", "swat", "--model", "gdn", "--seed", "0", "--epochs", "2"])
    replay = serve.load_replay(Path("models/swat_gdn_s0.pkl"), "rolling", chunk=18, seed=0)
    assert len(replay.events) == 35 and replay.normal

    server = HTTPServer(("127.0.0.1", 0), serve.make_handler(replay))
    threading.Thread(target=server.serve_forever, daemon=True).start()
    url = f"http://127.0.0.1:{server.server_address[1]}"

    def post(body):
        req = urllib.request.Request(url + "/detect", json.dumps(body).encode(), {"Content-Type": "application/json"})
        return json.loads(urllib.request.urlopen(req).read())

    try:
        assert json.loads(urllib.request.urlopen(url + "/health").read())["events"] == 35
        for i, comp in enumerate(["P101", "UF", "RO", "PLC4"]):
            stage = {"P101": 1, "UF": 3, "RO": 5, "PLC4": 4}[comp]
            t = {"attackId": f"a{i}", "componentId": comp, "stage": stage}
            res = post({"targets": [t], "plantTargets": [t]})
            assert set(res["predictedStages"]) <= {1, 2, 3, 4, 5, 6}
            for _ in range(5):   # rechecks walk to the end of the recorded attack
                r = post({"targets": [t], "plantTargets": [t], "recheck": True})["targetResults"][0]
            start, end = replay.events[r["event"]]
            assert r["replayed"] == [start, end + run.PERSIST_N]
            tags = set(serve.COMPONENT_TAGS.get(comp, []))
            assert tags & set(r["rootCauses"]) or stage in {stage_of(c) for c in r["rootCauses"]}
            # The answer is exactly the trained model's persisted stage alarm over the replay.
            j = replay.stages.index(stage)
            assert r["detected"] == bool(replay.alarms[start:end + run.PERSIST_N, j].any())
    finally:
        server.shutdown()
