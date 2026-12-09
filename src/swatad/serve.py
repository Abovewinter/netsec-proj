import argparse
import json
import pickle
import re
import threading
import time
import warnings
from collections import deque
from dataclasses import dataclass
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import numpy as np
import torch

from .alarms import stage_of, stage_thresholds_fw
from .data import load_split
from .localise import event_root_causes, load_raw_test_labels
from .metrics import segments
from .run import PERSIST_K, PERSIST_N

STEP_SECONDS = 10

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
TAG_OWNER = {t: c for c, ts in COMPONENT_TAGS.items() for t in ts}
INJECT_TAGS: dict[str, list[str]] = {
    **{c: ts[:1] for c, ts in COMPONENT_TAGS.items()},
    "PLC1": ["MV101", "P101"], "PLC2": ["MV201", "P203"], "PLC3": ["MV301", "P301"],
    "PLC4": ["P401", "UV401"], "PLC5": ["P501"], "PLC6": ["P601", "P602"],
    "T601": ["FIT601"], "T602": ["P602"], "T603": ["P603"],
}
LEVELS = {"T101": "LIT101", "T301": "LIT301", "T401": "LIT401"}
PUMPS = {"P101": ["P101", "P102"], "P301": ["P301", "P302"], "P401": ["P401", "P402"],
         "P501": ["P501", "P502"], "P601": ["P601"], "P602": ["P602"], "P603": ["P603"]}


def component_stage(component: str) -> int:
    if component in COMPONENT_TAGS:
        return stage_of(COMPONENT_TAGS[component][0])
    if component in INJECT_TAGS:
        return int(re.search(r"\d", component).group())
    raise ValueError(f"unknown component {component!r}")


class _Window:
    def __init__(self, rows: np.ndarray, size: int):
        rows = np.asarray(rows, dtype=np.float64)[-size:]
        self.buf = np.full((size, rows.shape[1]), np.nan)
        self.buf[:len(rows)] = rows
        self.n, self.pos = len(rows), len(rows) % size

    def push(self, row: np.ndarray) -> None:
        self.buf[self.pos] = row
        self.pos = (self.pos + 1) % len(self.buf)
        self.n = min(self.n + 1, len(self.buf))

    def stats(self, fallback_med: np.ndarray, fallback_iqr: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
        with warnings.catch_warnings():
            warnings.simplefilter("ignore", RuntimeWarning)
            q25, med, q75 = np.nanpercentile(self.buf[:self.n], [25, 50, 75], axis=0)
        iqr = q75 - q25
        return np.where(np.isnan(med), fallback_med, med), np.where(np.isnan(iqr), fallback_iqr, iqr)


@dataclass
class Step:
    t: int
    norm: np.ndarray
    alarms: np.ndarray


class LiveScorer:
    def __init__(self, det, columns: list[str], thresholds: dict[int, float], clean: np.ndarray,
                 k: int = PERSIST_K, n: int = PERSIST_N):
        if det.norm_stats != "rolling":
            raise ValueError("live scoring needs norm_stats='rolling'")
        self.det, self.w, self.k, self.n = det, det.window, k, n
        self.clean = np.asarray(clean, dtype=np.float32)
        stage_ids = np.array([stage_of(c) for c in columns])
        self.stages = sorted(set(stage_ids.tolist()))
        self.groups = [np.flatnonzero(stage_ids == s) for s in self.stages]
        self.th = np.array([thresholds[s] for s in self.stages])
        self.gate = getattr(det, "norm_gate", True)
        self.hist = det._hist.astype(np.float64)
        self.err = det._abs_err(self.clean)
        med, iqr, self.kept = det._rolling_stats(self.err, return_kept=True)
        norm = (self.err - med) / (np.abs(iqr) + 1e-2)
        raw = self._raw_alarms(norm)
        self.raw_by_t = np.concatenate([np.repeat(raw[:1], self.w, axis=0), raw])
        self.reset(self.w)

    def _raw_alarms(self, norm: np.ndarray) -> np.ndarray:
        return np.stack([norm[..., g].max(axis=-1) for g in self.groups], axis=-1) >= self.th

    def reset(self, t: int) -> None:
        t = int(np.clip(t, self.w, len(self.clean) - 1))
        e = t - self.w
        self.t = t
        self.inputs = self.clean[t - self.w:t].copy()
        size = self.det.norm_window
        self.all = _Window(np.concatenate([self.hist, self.err[:e]]), size)
        self.kept_win = _Window(np.concatenate([self.hist, self.kept[:e]]), size) if self.gate else None
        self.recent = deque(self.raw_by_t[max(0, t - self.n + 1):t], maxlen=self.n)

    @torch.no_grad()
    def step(self, x: np.ndarray) -> Step:
        x = np.asarray(x, dtype=np.float32)
        xs = torch.from_numpy(np.ascontiguousarray(self.inputs.T[None]))
        err = (self.det._predict(xs) - torch.from_numpy(x[None])).abs().numpy()[0]
        med, iqr = self.all.stats(self.det._med, self.det._iqr)
        kept = err
        if self.gate:
            z = (err - med) / (np.abs(iqr) + 1e-2)
            kept = np.where(z > self.det._gate, np.nan, err)
            med, iqr = self.kept_win.stats(self.det._med, self.det._iqr)
            self.kept_win.push(kept)
        self.all.push(err)
        norm = (err - med) / (np.abs(iqr) + 1e-2)
        self.recent.append(self._raw_alarms(norm))
        out = Step(self.t, norm, np.sum(self.recent, axis=0) >= self.k)
        self.inputs = np.vstack([self.inputs[1:], x])
        self.t += 1
        return out


class LiveStream:
    def __init__(self, scorer, labels: np.ndarray, event_tags: list[list[str]], columns: list[str],
                 lo: np.ndarray, hi: np.ndarray, speed: float = 2.0, settle: int = 60):
        self.scorer, self.columns, self.speed = scorer, list(columns), speed
        self.settle = settle
        self.col = {c: i for i, c in enumerate(self.columns)}
        self.pumps = {c: [self.col[t] for t in tags if t in self.col] for c, tags in PUMPS.items()}
        self.span = np.where(hi > lo, hi - lo, 1).astype(np.float64)
        self.lo = np.asarray(lo, dtype=np.float64)
        self.events = segments(labels)
        assert len(self.events) == len(event_tags)
        self.event_tags = event_tags
        self.event_at = np.full(len(labels), -1)
        for i, (s, e) in enumerate(self.events):
            self.event_at[s:e] = i
        self.cond = threading.Condition()
        self.tick: dict | None = None
        self.seq = 0
        self.epoch = 0
        self._clear()

    def _clear(self) -> None:
        self.injected: dict[str, dict] = {}
        self.recorded: dict[str, dict] = {}
        self.tracked: dict[int, list[str]] = {}
        self.quiet: dict[int, int] = {}
        self.quiet_all = 0
        self.alarmed: set[int] = set()
        self.epoch += 1

    def inject(self, attack_id: str, component: str, variant: int = 0) -> dict:
        if not isinstance(attack_id, str) or not attack_id or len(attack_id) > 100:
            raise ValueError("attackId must be a non-empty string")
        stage = component_stage(component)
        tags = INJECT_TAGS[component]
        missing = [t for t in tags if t not in self.col]
        if missing:
            raise ValueError(f"signals not in the model: {missing}")
        with self.cond:
            a = self.injected.get(attack_id)
            if a is None:
                t = self.scorer.t
                idx = [self.col[tag] for tag in tags]
                a = self._arm({"id": attack_id, "componentId": component, "stage": stage, "source": "injected",
                               "tags": tags, "idx": idx, "variant": int(variant) % 3, "start": t,
                               "x0": self.scorer.clean[t, idx].copy()})
                self.injected[attack_id] = a
            return self._public(a)

    def stop(self, attack_id: str) -> bool:
        with self.cond:
            a = self.injected.pop(attack_id, None)
            if a:
                self.quiet[a["stage"]] = self.scorer.t + self.settle
            return a is not None

    def _tampered(self, t: int) -> np.ndarray:
        x = self.scorer.clean[t].copy()
        for a in self.injected.values():
            k = t - a["start"]
            for j, i in enumerate(a["idx"]):
                false = 0.0 if a["x0"][j] >= 0.5 else 1.0
                if a["variant"] == 0:
                    x[i] = false
                elif a["variant"] == 1:
                    x[i] = a["x0"][j]
                elif k % 2 == 0:
                    x[i] = false
        return x

    def _track_recorded(self, t: int) -> None:
        ev = int(self.event_at[t])
        if ev >= 0 and ev not in self.tracked:
            comps = sorted({TAG_OWNER[tag] for tag in self.event_tags[ev] if tag in TAG_OWNER})
            ids = []
            for c in comps:
                aid = f"rec-{self.epoch}-{ev}-{c}"
                self.recorded[aid] = self._arm({"id": aid, "componentId": c, "stage": component_stage(c),
                                                "source": "recorded", "event": ev,
                                                "rootCauses": self.event_tags[ev], "start": t})
                ids.append(aid)
            self.tracked[ev] = ids
        for e, ids in list(self.tracked.items()):
            if ids is not None and t >= self.events[e][1] + self.scorer.n:
                for aid in ids:
                    self.recorded.pop(aid, None)
                self.tracked[e] = None
                self.quiet_all = t + self.settle

    def step(self) -> dict:
        with self.cond:
            if self.scorer.t >= len(self.scorer.clean):
                self._clear()
                self.scorer.reset(self.scorer.w)
            t = self.scorer.t
            self._track_recorded(t)
            x = self._tampered(t)
            s = self.scorer.step(x)
            alarmed = {st for st, on in zip(self.scorer.stages, s.alarms) if on}
            attacks = [*self.injected.values(), *self.recorded.values()]
            for a in attacks:
                on = a["stage"] in alarmed
                if on and a["armed"] and a["detectedAt"] is None:
                    a["detectedAt"], a["detectedAfter"] = t, (t - a["start"]) * STEP_SECONDS
                a["armed"] = a["armed"] or not on
                a["detected"] = a["detectedAt"] is not None
            self.alarmed = alarmed
            ev = int(self.event_at[t])
            unknown_target = ev >= 0 and not self.tracked.get(ev)
            if t < self.quiet_all or unknown_target:
                false_alarms = []
            else:
                busy = {a["stage"] for a in attacks} | {st for st, until in self.quiet.items() if t < until}
                false_alarms = sorted(alarmed - busy)
            raw = x.astype(np.float64) * self.span + self.lo
            self.tick = {
                "seq": self.seq + 1, "t": t, "alarms": sorted(alarmed), "falseAlarms": false_alarms,
                "attacks": [self._public(a) for a in attacks],
                "recorded": None if ev < 0 else {"event": ev, "rootCauses": self.event_tags[ev],
                                                 "components": [self.recorded[i]["componentId"]
                                                                for i in self.tracked.get(ev) or []]},
                "levels": {c: round(float(np.clip(x[self.col[tag]], 0, 1)), 3)
                           for c, tag in LEVELS.items() if tag in self.col},
                "pumps": [c for c, idx in self.pumps.items() if idx],
                "running": [c for c, idx in self.pumps.items() if any(raw[i] >= 1.5 for i in idx)],
            }
            self.seq += 1
            self.cond.notify_all()
            return self.tick

    def _arm(self, a: dict) -> dict:
        return {**a, "armed": a["stage"] not in self.alarmed, "detectedAt": None, "detected": False}

    @staticmethod
    def _public(a: dict) -> dict:
        keys = ("id", "componentId", "stage", "source", "start", "detected", "detectedAt", "detectedAfter", "variant", "tags",
                "event", "rootCauses")
        return {k: a[k] for k in keys if k in a}

    def run(self, stop: threading.Event) -> None:
        period, due = 1.0 / self.speed, time.monotonic()
        while not stop.is_set():
            self.step()
            due = max(due + period, time.monotonic() - period)
            stop.wait(max(0.0, due - time.monotonic()))


def load_stream(model_path: Path, speed: float = 2.0, start: int | None = None) -> LiveStream:
    split = load_split("swat")
    with model_path.open("rb") as f:
        det, _ = pickle.load(f)
    if getattr(det, "norm_stats", None) != "rolling":
        det.norm_stats = "rolling"
        det.calibrate(split.val)
    print(f"preparing live scoring with {model_path} (norm_stats=rolling)...")
    th = stage_thresholds_fw(det.sensor_scores(split.val), split.columns, 0.999)
    scorer = LiveScorer(det, split.columns, th, split.test)
    tags = event_root_causes(split.test_labels, load_raw_test_labels("swat"))
    if tags is None:
        raise SystemExit("raw attack segments do not match the root-cause list (need SWaT Attack_v0)")
    if start is not None:
        scorer.reset(start)
    return LiveStream(scorer, split.test_labels, tags, split.columns, split.lo, split.hi, speed=speed)


def make_handler(stream: LiveStream) -> type[BaseHTTPRequestHandler]:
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
                self._reply(200, {"detector": "gdn-live", "t": stream.scorer.t, "events": len(stream.events)})
            elif self.path == "/stream":
                self._stream()
            else:
                self._reply(404, {"error": "Not found"})

        def _stream(self) -> None:
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            seen = -1
            try:
                while True:
                    with stream.cond:
                        stream.cond.wait_for(lambda: stream.seq != seen, timeout=15)
                        tick, seen = stream.tick, stream.seq
                    self.wfile.write(b": ping\n\n" if tick is None else f"data: {json.dumps(tick)}\n\n".encode())
                    self.wfile.flush()
            except (BrokenPipeError, ConnectionResetError):
                return

        def do_POST(self) -> None:
            try:
                body = json.loads(self.rfile.read(min(int(self.headers.get("Content-Length", 0)), 65536)) or b"{}")
                if self.path == "/inject":
                    self._reply(200, stream.inject(body["attackId"], body["componentId"], int(body.get("variant", 0))))
                elif self.path == "/stop":
                    self._reply(200, {"stopped": stream.stop(body["attackId"])})
                else:
                    self._reply(404, {"error": "Not found"})
            except KeyError as exc:
                self._reply(400, {"error": f"missing field {exc}"})
            except (ValueError, TypeError) as exc:
                self._reply(400, {"error": str(exc)})

        def log_message(self, *_):
            pass

    return Handler


def main(argv: list[str] | None = None) -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--model", type=Path, default=Path("models/swat_gdn_s0.pkl"))
    ap.add_argument("--speed", type=float, default=2.0, help="steps per second (1 step = 10 s of plant time)")
    ap.add_argument("--start", type=int, help="first test-set step to play (default: the beginning)")
    ap.add_argument("--port", type=int, default=8000)
    args = ap.parse_args(argv)
    stream = load_stream(args.model, args.speed, args.start)
    server = ThreadingHTTPServer(("127.0.0.1", args.port), make_handler(stream))
    server.daemon_threads = True
    stop = threading.Event()
    threading.Thread(target=stream.run, args=(stop,), daemon=True).start()
    print(f"GDN live detector: http://127.0.0.1:{args.port} ({args.speed:g} steps/s = "
          f"{args.speed * STEP_SECONDS:g}x real time, {len(stream.events)} recorded attacks)")
    try:
        server.serve_forever()
    finally:
        stop.set()


if __name__ == "__main__":
    main()
