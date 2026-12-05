"""Serve the trained GDN to the 3D demo in simulation/.

The demo has no live plant, so this replays recorded data. Each attack started
in the demo is matched to a real attack from the SWaT test set on the same
equipment (root causes from localise.py). Every check scores the next
`chunk` steps of that attack with the trained model and reports whether the
component's stage alarmed. Whole-plant checks step through the normal parts
of the test set, so false alarms come from the model too.

Alarms use the deployable setting: family-wise stage thresholds from
validation data and 3-of-5 persistence.

    python -m swatad.serve                      # models/swat_gdn_s0.pkl, port 8000
    cd simulation && DETECTOR_URL=http://127.0.0.1:8000 npm start
"""
import argparse
import json
import pickle
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

import numpy as np

from .alarms import k_of_n, stage_alarms, stage_of, stage_thresholds_fw
from .data import load_split
from .localise import event_root_causes, load_raw_test_labels
from .metrics import segments
from .run import PERSIST_K, PERSIST_N

# Demo component -> SWaT tags it owns. Components with no attack in the test
# set on these tags fall back to any attack on the same stage.
COMPONENT_TAGS: dict[str, list[str]] = {
    "T101": ["LIT101", "MV101"], "P101": ["P101", "P102"],
    "dosing-0": ["P201", "P202", "AIT201"], "dosing-1": ["P203", "P204", "AIT202"],
    "dosing-2": ["P205", "P206", "AIT203"], "mixer": ["MV201", "FIT201"],
    "T301": ["LIT301", "MV301"], "P301": ["P301", "P302"],
    "UF": ["DPIT301", "FIT301", "MV302", "MV303", "MV304"],
    "T401": ["LIT401"], "P401": ["P401", "P402", "FIT401"], "UV": ["UV401"],
    "NaHSO3": ["P403", "P404", "AIT402"], "cartridge": ["AIT501", "AIT502", "FIT501"],
    "P501": ["P501", "P502", "FIT502"], "RO": ["AIT503", "AIT504", "PIT501", "PIT502", "PIT503"],
    "P601": ["P601", "FIT601"], "P602": ["P602"], "P603": ["P603"],
}


class Replay:
    """Per-attack replay state over precomputed (T, S) stage alarms."""

    def __init__(self, alarms: np.ndarray, stages: list[int], labels: np.ndarray,
                 event_tags: list[list[str]], chunk: int = 18, settle: int = 60, seed: int = 0):
        self.alarms, self.stages, self.chunk = np.asarray(alarms, dtype=bool), list(stages), chunk
        self.events = segments(labels)
        assert len(self.events) == len(event_tags)
        self.event_tags = event_tags
        # Normal chunks skip `settle` steps after each attack, while the plant recovers.
        busy = np.asarray(labels, dtype=bool).copy()
        for _, e in self.events:
            busy[e:e + settle] = True
        self.normal = [s for s in range(0, len(labels) - chunk, chunk) if not busy[s:s + chunk].any()]
        self.normal_pos = 0
        self.rng = np.random.default_rng(seed)
        self.attacks: dict[str, dict] = {}

    def _pick_event(self, component: str, stage: int) -> int:
        tags = set(COMPONENT_TAGS.get(component, []))
        cands = [i for i, ts in enumerate(self.event_tags) if tags & set(ts)]
        if not cands:
            cands = [i for i, ts in enumerate(self.event_tags) if stage in {stage_of(t) for t in ts}]
        if not cands:
            raise ValueError(f"no recorded attack for {component}")
        return int(self.rng.choice(cands))

    def _alarmed(self, lo: int, hi: int) -> list[int]:
        return [self.stages[j] for j in np.flatnonzero(self.alarms[lo:hi].any(axis=0))]

    def _advance(self, a: dict) -> None:
        start, end = self.events[a["event"]]
        a["cursor"] = min(a["cursor"] + self.chunk, end + PERSIST_N)   # grace for persistence lag
        a["detected"] = a["stage"] in self._alarmed(start, a["cursor"])

    def check(self, targets: list[dict], plant_targets: list[dict], recheck: bool = False) -> dict:
        results = []
        for t in targets:
            a = self.attacks.get(t["attackId"])
            if a is None:
                ev = self._pick_event(t["componentId"], t["stage"])
                a = {"component": t["componentId"], "stage": t["stage"], "event": ev,
                     "cursor": self.events[ev][0], "detected": False}
                self.attacks[t["attackId"]] = a
                self._advance(a)
            elif recheck and not a["detected"]:
                self._advance(a)
            start, end = self.events[a["event"]]
            results.append({"attackId": t["attackId"], "detected": a["detected"], "event": a["event"],
                            "rootCauses": self.event_tags[a["event"]],
                            "replayed": [start, a["cursor"]], "eventSteps": end - start})
        # Plant view: the next normal chunk plus the latest chunk of each active attack.
        predicted = set()
        if self.normal:
            s = self.normal[self.normal_pos % len(self.normal)]
            self.normal_pos += 1
            predicted.update(self._alarmed(s, s + self.chunk))
        for t in plant_targets:
            a = self.attacks.get(t["attackId"])
            if a:
                predicted.update(self._alarmed(max(self.events[a["event"]][0], a["cursor"] - self.chunk), a["cursor"]))
        return {"detector": "gdn", "targetResults": results, "predictedStages": sorted(predicted)}


def load_replay(model_path: Path, norm_stats: str | None, chunk: int, seed: int) -> Replay:
    split = load_split("swat")
    with model_path.open("rb") as f:
        det, _ = pickle.load(f)
    if norm_stats and norm_stats != getattr(det, "norm_stats", None):
        det.norm_stats = norm_stats
        det.calibrate(split.val)
    print(f"scoring SWaT test set with {model_path} (norm_stats={det.norm_stats})...")
    sensor, val_sensor = det.sensor_scores(split.test), det.sensor_scores(split.val)
    th = stage_thresholds_fw(val_sensor, split.columns, 0.999)
    raw, stages = stage_alarms(sensor, split.columns, th)
    persisted = np.stack([k_of_n(a, PERSIST_K, PERSIST_N) for a in raw.T], axis=1)
    tags = event_root_causes(split.test_labels, load_raw_test_labels("swat"))
    if tags is None:
        raise SystemExit("raw attack segments do not match the root-cause list (need SWaT Attack_v0)")
    return Replay(persisted, stages, split.test_labels, tags, chunk=chunk, seed=seed)


def make_handler(replay: Replay) -> type[BaseHTTPRequestHandler]:
    class Handler(BaseHTTPRequestHandler):
        def _reply(self, status: int, body: dict) -> None:
            data = json.dumps(body).encode()
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def do_GET(self) -> None:
            if self.path == "/health":
                self._reply(200, {"detector": "gdn", "events": len(replay.events)})
            else:
                self._reply(404, {"error": "Not found"})

        def do_POST(self) -> None:
            if self.path != "/detect":
                self._reply(404, {"error": "Not found"})
                return
            try:
                body = json.loads(self.rfile.read(int(self.headers.get("Content-Length", 0))))
                self._reply(200, replay.check(body["targets"], body.get("plantTargets", body["targets"]),
                                              bool(body.get("recheck"))))
            except (ValueError, KeyError, TypeError) as exc:
                self._reply(400, {"error": str(exc)})

        def log_message(self, *_):   # quiet: the demo polls every few seconds
            pass

    return Handler


def main(argv: list[str] | None = None) -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--model", type=Path, default=Path("models/swat_gdn_s0.pkl"))
    ap.add_argument("--norm-stats", choices=["val", "rolling"], default="rolling")
    ap.add_argument("--chunk", type=int, default=18, help="steps replayed per check (18 = 3 min)")
    ap.add_argument("--seed", type=int, default=0)
    ap.add_argument("--port", type=int, default=8000)
    args = ap.parse_args(argv)
    replay = load_replay(args.model, args.norm_stats, args.chunk, args.seed)
    server = HTTPServer(("127.0.0.1", args.port), make_handler(replay))
    print(f"GDN detector: http://127.0.0.1:{args.port} ({len(replay.events)} recorded attacks)")
    server.serve_forever()


if __name__ == "__main__":
    main()
