"""Aggregate results/*.json into results/summary.md (mean ± std over seeds)."""
import json
import re
from collections import defaultdict
from pathlib import Path

import numpy as np

RESULTS = Path("results")
BLOCKS = ["best_f1", "val_max", "val_q999", "val_q999_persist", "stage_q999", "stage_q999_persist",
          "stage_fw", "stage_fw_persist", "envelope_persist", "two_scale", "two_scale_persist",
          "stage_fw_two_scale", "stage_fw_two_scale_persist"]
LOC_BLOCKS = ["stage_q999", "stage_q999_persist", "stage_fw", "stage_fw_persist",
              "stage_fw_two_scale", "stage_fw_two_scale_persist"]
LOC_COLS = ["onset_acc", "peak_acc", "upstream_acc", "any_hit", "stage_precision", "mean_alarmed_stages", "onset_acc_all"]
COLS = ["precision", "recall", "f1", "pa_f1", "event_recall", "event_precision", "composite_f1",
        "ttd_median_s", "n_alarm_segments"]
NAME = re.compile(r"(?P<ds>swat|wadi)_(?P<run>.+)_s(?P<seed>\d+)$")


def fmt(vals: list[float]) -> str:
    v = np.array(vals, dtype=float)
    if np.isnan(v).all():
        return "–"
    m = np.nanmean(v)
    return f"{m:.3f}" if len(v) == 1 else f"{m:.3f} ± {np.nanstd(v):.3f}"


def main() -> None:
    runs: dict[tuple[str, str], list[dict]] = defaultdict(list)
    for f in sorted(RESULTS.glob("*.json")):
        m = NAME.match(f.stem)
        if m:
            runs[(m["ds"], m["run"])].append(json.loads(f.read_text()))
    published = json.loads((RESULTS / "published.json").read_text())

    lines = ["# Results summary", "", "Mean ± std over seeds. TTD in seconds. "
             "`best_f1` uses labels to pick the threshold (oracle, paper protocol); "
             "all other rows are deployable (threshold from validation data only).", ""]
    for ds in ["swat", "wadi"]:
        keys = sorted(k for k in runs if k[0] == ds)
        if not keys:
            continue
        lines += [f"## {ds.upper()}", "", "| model | threshold | seeds | " + " | ".join(COLS) + " | ROC-AUC |",
                  "|" + "---|" * (len(COLS) + 4)]
        for key in keys:
            rs = runs[key]
            auc = fmt([r["metrics"]["best_f1"]["roc_auc"] for r in rs])
            for b in BLOCKS:
                if b not in rs[0]["metrics"]:
                    continue
                cells = [fmt([r["metrics"][b][c] for r in rs]) for c in COLS]
                lines.append(f"| {key[1]} | {b} | {len(rs)} | " + " | ".join(cells) + f" | {auc} |")
        loc_keys = [k for k in keys if runs[k][0].get("stage_localisation")]
        if loc_keys:
            lines += ["", f"### {ds.upper()}: which stage does the alarm name? (vs. root-cause labels)", "",
                      "Detected events with a known attacked stage only, except `onset_acc_all`, where a "
                      "missed event counts as wrong. `onset`: first stage whose alarm starts during the "
                      "attack; `peak`: loudest alarmed stage; `upstream`: most upstream stage among those starting within 30 s of the first; `any_hit`: a true stage is among those alarmed.", "",
                      "| model | stage rule | seeds | detected/known | " + " | ".join(LOC_COLS) + " |",
                      "|" + "---|" * (len(LOC_COLS) + 4)]
            for key in loc_keys:
                rs = [r for r in runs[key] if r.get("stage_localisation")]
                for b in LOC_BLOCKS:
                    locs = [r["stage_localisation"][b] for r in rs if b in r["stage_localisation"]]
                    if not locs:
                        continue
                    det = f"{np.mean([l['n_detected_known'] for l in locs]):.1f} / {locs[0]['n_known']}"
                    cells = [fmt([l[c] for l in locs]) for c in LOC_COLS]
                    lines.append(f"| {key[1]} | {b} | {len(locs)} | {det} | " + " | ".join(cells) + " |")
        pub = [(mdl, p[ds]) for mdl, p in published.items() if p.get(ds, {}).get("f1") is not None]
        if pub:
            lines += ["", "Published: " + "; ".join(f"{m} F1={p['f1']} ({p['protocol']})" for m, p in pub)]
        lines.append("")
    frog = RESULTS / "boiling_frog.json"
    if frog.exists():
        sm = json.loads(frog.read_text())["summary"]
        durs = sorted({int(k.split("|")[-1]) for k in sm if not k.startswith("control")})
        lines += ["## Boiling-frog experiment (SWaT, synthetic slow ramps)", "",
                  "A tank-level reading (LIT101/301/401) ramps to 25% beyond its training range over the given "
                  "time, then holds 30 min; ramps are inserted into attack-free test stretches. Detected = a new "
                  "alarm starts during the ramp. In brackets: new alarms in the same windows with no ramp "
                  "(chance). 3 seeds.", "",
                  "| ramp | " + " | ".join(["fixed", "rolling", "two-scale"]) + " | two-scale median TTD (min) |",
                  "|---|---|---|---|---|"]
        for d in durs:
            cells = [f"{sm[f'{m}|{d}']['detected']}/{sm[f'{m}|{d}']['n']} "
                     f"({sm[f'control|{m}|{d}']['detected']}/{sm[f'control|{m}|{d}']['n']})"
                     for m in ("fixed", "rolling", "two-scale")]
            ttd = sm[f"two-scale|{d}"]["ttd_median_min"]
            lines.append(f"| {d} min | " + " | ".join(cells) + f" | {ttd:.0f} |" if ttd is not None else " | – |")
        lines.append("")
    (RESULTS / "summary.md").write_text("\n".join(lines))
    print("\n".join(lines))


if __name__ == "__main__":
    main()
