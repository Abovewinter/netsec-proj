"""Side-by-side comparison of the runs in results/ (SWaT): does a setting catch more
attacks, raise accuracy, or point to the right stage more often?

Usage (repo root):
    python scripts/compare.py                         # every SWaT GDN run found
    python scripts/compare.py gdn gdn_rolling          # only these runs (name without swat_ / _s<seed>)

Each row is a run x alarm, averaged over the seeds found (n). Columns:
    attacks   attacks with at least one alarm, out of 35 (event recall)
    precision share of alarm time that is a real attack
    F1        point-wise F1 (precision and recall per 10 s step)
    compF1    composite F1: point-wise precision with attack-level recall
    alarms    number of separate alarm episodes an operator would see
    stage     right stage named first, among detected attacks with known stage
"""
import json
import re
import sys
from collections import defaultdict
from pathlib import Path

import numpy as np

RESULTS = Path("results")
NAME = re.compile(r"swat_(?P<run>.+)_s(?P<seed>\d+)$")
ALARMS = [  # (label, metrics block, stage-localisation block)
    ("one threshold", "val_q999_persist", "stage_fw_persist"),
    ("two-timescale", "two_scale_persist", "stage_fw_two_scale_persist"),
]


def main(only: list[str]) -> None:
    runs = defaultdict(list)
    for f in sorted(RESULTS.glob("swat_*_s*.json")):
        m = NAME.match(f.stem)
        if m and (not only or m["run"] in only):
            runs[m["run"]].append(json.loads(f.read_text()))
    if not runs:
        sys.exit("no matching results/swat_*_s<seed>.json; run python -m swatad.run first")
    head = f"{'run':<22}{'alarm':<15}{'n':>2} {'attacks':>8} {'precision':>10} {'F1':>6} {'compF1':>7} {'alarms':>7} {'stage':>6}"
    print(head + "\n" + "-" * len(head))
    for run, rs in runs.items():
        for label, blk, loc in ALARMS:
            ok = [r for r in rs if blk in r["metrics"]]
            if not ok:
                continue
            mean = lambda k: float(np.nanmean([r["metrics"][blk][k] for r in ok]))
            locs = [r["stage_localisation"][loc]["onset_acc"] for r in ok
                    if r.get("stage_localisation") and loc in r["stage_localisation"]]
            stage = f"{np.nanmean(locs):.0%}" if locs else "-"
            print(f"{run:<22}{label:<15}{len(ok):>2} {mean('n_detected'):>5.1f}/35 {mean('precision'):>10.2f}"
                  f" {mean('f1'):>6.2f} {mean('composite_f1'):>7.2f} {mean('n_alarm_segments'):>7.0f} {stage:>6}")


if __name__ == "__main__":
    main(sys.argv[1:])
