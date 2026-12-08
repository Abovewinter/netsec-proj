#!/usr/bin/env bash
set -uo pipefail
PY=.venv/bin/python
[[ -x $PY ]] || PY=.venv/Scripts/python.exe

run() {
  local ds=$1 m=$2 seed=$3 tag=${4:-}
  if [[ ! -f data/processed/${ds}_test.parquet ]]; then
    return
  fi
  shift 4 2>/dev/null || shift $#
  if [[ -f results/${ds}_${m}${tag}_s${seed}.json ]]; then
    echo "skip ${ds}_${m}${tag}_s${seed}"
    return
  fi
  $PY -m swatad.run --dataset "$ds" --model "$m" --seed "$seed" ${tag:+--tag "$tag"} "$@" \
    || echo "FAILED ${ds}_${m}${tag}_s${seed}"
}

for seed in 0 1 2; do
  for m in pca iforest usad gdn; do
    run swat $m $seed
    run wadi $m $seed
    run wadi $m $seed _drift --drift-tol 1.5
  done
  run swat gdn $seed _teststats --norm-stats test
  run wadi gdn $seed _teststats --norm-stats test
  for m in usad gdn; do
    run wadi $m $seed _transfer --config-from swat
  done
done
echo ALL_DONE
