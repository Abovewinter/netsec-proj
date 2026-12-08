"""Static figures for the report/slides from results/*.json and *_scores.npz.

Colours: the dataviz reference palette (categorical slots 1-3 validated
all-pairs; sequential blue ramp). Light theme, for slides and print.
"""
import json
import sys
from pathlib import Path

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt
import numpy as np

sys.path.insert(0, str(Path(__file__).parent))
from report import NAME, RESULTS  # noqa: E402

SERIES = ["#2a78d6", "#eb6834", "#1baf7a"]
INK, INK_2, GRID, SURFACE, BAND = "#0b0b0b", "#52514e", "#e4e3df", "#fcfcfb", "#d9d8d4"
SEQ = ["#cde2fb", "#9ec5f4", "#6da7ec", "#3987e5", "#256abf", "#184f95", "#0d366b"]

plt.rcParams.update({
    "figure.facecolor": SURFACE, "axes.facecolor": SURFACE, "axes.edgecolor": GRID,
    "axes.labelcolor": INK_2, "xtick.color": INK_2, "ytick.color": INK_2, "text.color": INK,
    "axes.grid": True, "grid.color": GRID, "grid.linewidth": 0.6, "axes.spines.top": False,
    "axes.spines.right": False, "font.size": 10, "legend.frameon": False,
})


def _shade_attacks(ax, labels: np.ndarray, x: np.ndarray) -> None:
    from swatad.metrics import segments
    for i, (s, e) in enumerate(segments(labels)):
        ax.axvspan(x[s], x[e - 1], color=BAND, lw=0, label="attack window" if i == 0 else None)


def score_trace(run: str) -> Path:
    d = np.load(RESULTS / f"{run}_scores.npz")
    meta = json.loads((RESULTS / f"{run}.json").read_text())
    hours = np.arange(len(d["scores"])) * 10 / 3600
    fig, ax = plt.subplots(figsize=(11, 3.2))
    _shade_attacks(ax, d["labels"], hours)
    ax.plot(hours, d["scores"], color=SERIES[0], lw=0.8, label="anomaly score")
    t = meta["metrics"]["val_q999"]["threshold"]
    ax.axhline(t, color=INK_2, lw=1, ls="--", label="threshold (val 99.9%)")
    ax.set_yscale("symlog")
    ax.set_ylim(bottom=max(float(d["scores"].min()), -1.0))  # GDN scores dip just below 0, never far
    ax.set_xlabel("hours into attack set")
    ax.set_title(f"{run}: anomaly score over the test period", loc="left", fontsize=11)
    ax.legend(loc="upper right", ncol=3)
    out = RESULTS / f"fig_trace_{run}.png"
    fig.tight_layout()
    fig.savefig(out, dpi=150)
    plt.close(fig)
    return out


def protocol_bars(dataset: str) -> Path | None:
    by_run: dict[str, list[dict]] = {}
    for f in sorted(RESULTS.glob(f"{dataset}_*.json")):
        if (mt := NAME.match(f.stem)):
            by_run.setdefault(mt["run"], []).append(json.loads(f.read_text())["metrics"])
    if not by_run:
        return None
    names = sorted(by_run)
    specs = [("point-adjusted F1 (oracle thr.)", "best_f1", "pa_f1"),
             ("point-wise F1 (oracle thr.)", "best_f1", "f1"),
             ("composite F1 (val thr., deployable)", "val_q999", "composite_f1")]
    bars = [(lab, [np.mean([m[blk][k] for m in by_run[n]]) for n in names],
             [np.std([m[blk][k] for m in by_run[n]]) for n in names]) for lab, blk, k in specs]
    x = np.arange(len(names))
    w = 0.26
    fig, ax = plt.subplots(figsize=(max(8, 1.3 * len(names)), 3.6))
    for i, (lab, vals, err) in enumerate(bars):
        b = ax.bar(x + (i - 1) * (w + 0.01), vals, w, color=SERIES[i], label=lab,
                   yerr=err, error_kw={"ecolor": INK_2, "lw": 0.8})
        ax.bar_label(b, fmt="%.2f", fontsize=8, color=INK_2, padding=2)
    ax.set_xticks(x, names)
    ax.set_ylim(0, 1.08)
    ax.set_ylabel("F1")
    ax.grid(axis="x", visible=False)
    ax.set_title(f"{dataset.upper()}: the same detectors under three scoring protocols (mean ± std, 3 seeds)", loc="left", fontsize=11)
    ax.legend(loc="upper center", bbox_to_anchor=(0.5, -0.12), ncol=3, fontsize=8)
    out = RESULTS / f"fig_protocols_{dataset}.png"
    fig.tight_layout()
    fig.savefig(out, dpi=150)
    plt.close(fig)
    return out


def stage_heatmap(run: str) -> Path | None:
    """Stage alarms (family-wise thresholds, 3-of-5 persistence per stage).

    Where root-cause labels exist (SWaT), each attack is outlined in orange on
    the row of the stage that was really attacked, so a correct localisation
    shows as blue inside an orange box.
    """
    d = np.load(RESULTS / f"{run}_scores.npz")
    if "sensor_scores" not in d:
        return None
    from matplotlib.colors import ListedColormap
    from matplotlib.patches import Rectangle
    from swatad.alarms import k_of_n, stage_alarms, stage_thresholds_fw
    meta = json.loads((RESULTS / f"{run}.json").read_text())
    cols = d["columns"].tolist()
    th = stage_thresholds_fw(d["val_sensor_scores"], cols)
    alarms, stages = stage_alarms(d["sensor_scores"], cols, th)
    alarms = np.stack([k_of_n(a, 3, 5) for a in alarms.T], axis=1)
    hours = np.arange(len(alarms)) * 10 / 3600
    fig, (ax0, ax1) = plt.subplots(2, 1, figsize=(11, 3.6), sharex=True, height_ratios=[1, 4])
    ax0.fill_between(hours, d["labels"], step="mid", color=INK_2, lw=0)
    ax0.set_yticks([])
    ax0.set_ylabel("attack", rotation=0, ha="right", va="center")
    ax1.imshow(alarms.T, aspect="auto", interpolation="nearest", cmap=ListedColormap([SURFACE, SEQ[5]]),
               extent=[hours[0], hours[-1], len(stages) - 0.5, -0.5])
    loc = (meta.get("stage_localisation") or {}).get("stage_fw_persist")
    if loc:
        for ev in loc["events"]:
            for st in ev["true"]:
                if st in stages:
                    i = stages.index(st)
                    x0, x1 = hours[ev["start"]], hours[min(ev["end"], len(hours) - 1)]
                    # keep 1-2 minute attacks visible on a 5-day axis
                    ax1.add_patch(Rectangle((x0, i - 0.5), max(x1 - x0, 0.004 * hours[-1]), 1,
                                            fill=False, ec=SERIES[1], lw=1.2))
        ax0.plot([], [], color=SERIES[1], lw=1.2, label="truly attacked stage (box below)")
        ax0.legend(loc="center right", fontsize=8, bbox_to_anchor=(1.0, 0.5))
        title_extra = (f" | right stage named first in {loc['onset_acc']:.0%} of "
                       f"{loc['n_detected_known']} detected attacks")
    else:
        title_extra = ""
    ax1.set_yticks(range(len(stages)), [f"stage {s}" for s in stages])
    ax1.grid(False)
    ax1.set_xlabel("hours into attack set")
    ax0.set_title(f"{run}: which plant stage raised the alarm{title_extra}", loc="left", fontsize=11)
    out = RESULTS / f"fig_stages_{run}.png"
    fig.tight_layout()
    fig.savefig(out, dpi=150)
    plt.close(fig)
    return out


def boiling_frog() -> Path | None:
    """Detection rate of slow tank ramps: GDN rolling alone vs two-timescale, with chance level."""
    f = RESULTS / "boiling_frog.json"
    if not f.exists():
        return None
    sm = json.loads(f.read_text())["summary"]
    durs = sorted({int(k.split("|")[-1]) for k in sm if not k.startswith("control")})
    names = {"rolling": "GDN, rolling baseline only", "two-scale": "two-timescale (rolling + envelope)"}
    x = np.arange(len(durs))
    w = 0.36
    fig, ax = plt.subplots(figsize=(8.5, 3.6))
    for i, m in enumerate(names):
        rate = [100 * sm[f"{m}|{d}"]["detected"] / sm[f"{m}|{d}"]["n"] for d in durs]
        chance = [100 * sm[f"control|{m}|{d}"]["detected"] / sm[f"control|{m}|{d}"]["n"] for d in durs]
        xs = x + (i - 0.5) * (w + 0.02)
        b = ax.bar(xs, rate, w, color=SERIES[i], label=names[m])
        ax.bar_label(b, fmt="%.0f%%", fontsize=8, color=INK_2, padding=2)
        ax.scatter(xs, chance, marker="_", s=260, color=INK, linewidths=2, zorder=3,
                   label="same windows, no ramp (chance)" if i == 1 else None)
    ax.set_xticks(x, [f"{d} min" if d < 60 else f"{d // 60} h" for d in durs])
    ax.set_xlabel("time the attacker takes to ramp the tank level out of range")
    ax.set_ylabel("ramps detected (%)")
    ax.set_ylim(0, 112)
    ax.grid(axis="x", visible=False)
    ax.set_title("GDN alone never beats chance on a slow tank ramp; the envelope catches it",
                 loc="left", fontsize=11)
    ax.legend(loc="upper center", bbox_to_anchor=(0.5, -0.2), ncol=3, fontsize=8)
    out = RESULTS / "fig_boiling_frog.png"
    fig.tight_layout()
    fig.savefig(out, dpi=150)
    plt.close(fig)
    return out


def main() -> None:
    for f in sorted(RESULTS.glob("*_s0_scores.npz")):
        run = f.name.removesuffix("_scores.npz")
        print(score_trace(run), stage_heatmap(run) or "")
    for ds in ["swat", "wadi"]:
        print(protocol_bars(ds) or "")
    print(boiling_frog() or "")


if __name__ == "__main__":
    main()
