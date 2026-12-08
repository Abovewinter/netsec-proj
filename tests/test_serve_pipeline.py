import json
import threading
import urllib.request
from http.server import ThreadingHTTPServer
from pathlib import Path

import numpy as np
import pandas as pd

from swatad import run, serve
from swatad.alarms import k_of_n, stage_alarms
from swatad.data import load_split
from swatad.localise import SWAT_ROOT_CAUSES

SWAT_COLUMNS = (
    "FIT101 LIT101 MV101 P101 P102 AIT201 AIT202 AIT203 FIT201 MV201 P201 P202 P203 P204 P205 P206 "
    "DPIT301 FIT301 LIT301 MV301 MV302 MV303 MV304 P301 P302 AIT401 AIT402 FIT401 LIT401 P401 P402 "
    "P403 P404 UV401 AIT501 AIT502 AIT503 AIT504 FIT501 FIT502 FIT503 FIT504 P501 P502 PIT501 PIT502 "
    "PIT503 FIT601 P601 P602 P603").split()


def test_component_tags_are_swat_signals():
    assert len(SWAT_COLUMNS) == 51
    for table in (serve.COMPONENT_TAGS, serve.INJECT_TAGS, serve.PUMPS):
        assert {t for ts in table.values() for t in ts} <= set(SWAT_COLUMNS)
    assert set(serve.LEVELS.values()) <= set(SWAT_COLUMNS)
    root_causes = {t for ts in SWAT_ROOT_CAUSES for t in ts}
    assert root_causes <= set(SWAT_COLUMNS) and root_causes <= set(serve.TAG_OWNER)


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
    stream = serve.load_stream(Path("models/swat_gdn_s0.pkl"))
    assert len(stream.events) == 35
    scorer = stream.scorer

    det, split = scorer.det, load_split("swat")
    th = dict(zip(scorer.stages, scorer.th))
    raw, _ = stage_alarms(det.sensor_scores(split.test), split.columns, th)
    persisted = np.stack([k_of_n(a, run.PERSIST_K, run.PERSIST_N) for a in raw.T], axis=1).astype(bool)
    seen = set()
    for _ in range(1300):
        tick = stream.step()
        assert tick["alarms"] == [s for s, on in zip(scorer.stages, persisted[tick["t"]]) if on]
        seen |= {a["componentId"] for a in tick["attacks"]}
    assert {"T101", "P101"} <= seen

    server = ThreadingHTTPServer(("127.0.0.1", 0), serve.make_handler(stream))
    server.daemon_threads = True
    threading.Thread(target=server.serve_forever, daemon=True).start()
    url = f"http://127.0.0.1:{server.server_address[1]}"

    def post(path, body):
        req = urllib.request.Request(url + path, json.dumps(body).encode(), {"Content-Type": "application/json"})
        return json.loads(urllib.request.urlopen(req).read())

    try:
        assert json.loads(urllib.request.urlopen(url + "/health").read())["events"] == 35
        t = stream.scorer.t
        for comp in ["P101", "UF", "RO", "PLC4", "T601"]:
            assert post("/inject", {"attackId": comp, "componentId": comp})["start"] == t
        tick = stream.step()
        assert {a["componentId"] for a in tick["attacks"] if a["source"] == "injected"} == {
            "P101", "UF", "RO", "PLC4", "T601"}
    finally:
        server.shutdown()
