#!/usr/bin/env bash
# Stage-localisation evaluation + drift-adaptive normalisation (final-presentation additions).
# Usage: bash scripts/run_improvements.sh   (from the repo root, after scripts/run_all.sh)
#
# 1. Re-scores the already trained GDN models (models/*.pkl, no retraining) so their
#    results gain the family-wise stage thresholds and the SWaT stage-localisation scores.
# 2. Adds the rolling-normalisation variant (_rolling): same trained model, causal
#    drift-adaptive error statistics. Trains from scratch only if no saved model exists.
# 3. Every run also scores the two-timescale alarm (rolling score OR operating envelope);
#    scripts/boiling_frog.py then tests all three alarms against slow synthetic tank ramps.
set -uo pipefail
# venv python: Linux/macOS layout, else Windows (Git Bash) layout
PY=.venv/bin/python
[[ -x $PY ]] || PY=.venv/Scripts/python.exe

score() {  # score <dataset> <seed> <tag> [extra args...]
  local ds=$1 seed=$2 tag=$3; shift 3
  if [[ -f models/${ds}_gdn_s${seed}.pkl ]]; then
    $PY -m swatad.run --dataset "$ds" --model gdn --seed "$seed" --reuse --reuse-tag "" ${tag:+--tag "$tag"} "$@" \
      || echo "FAILED ${ds}_gdn${tag}_s${seed}"
  else
    $PY -m swatad.run --dataset "$ds" --model gdn --seed "$seed" ${tag:+--tag "$tag"} "$@" \
      || echo "FAILED ${ds}_gdn${tag}_s${seed}"
  fi
}

for seed in 0 1 2; do
  score swat $seed ""                               # baseline GDN, re-scored with the new stage logic
  score swat $seed _teststats --norm-stats test     # official (non-deployable) normalisation
  score swat $seed _rolling --norm-stats rolling    # ours: causal, drift-adaptive
  [[ -f data/processed/wadi_test.parquet ]] && score wadi $seed _rolling --norm-stats rolling
done
$PY scripts/boiling_frog.py || echo "FAILED boiling_frog"   # slow-ramp attack vs fixed / rolling / two-timescale
$PY scripts/report.py > /dev/null && $PY scripts/figures.py
echo ALL_DONE
