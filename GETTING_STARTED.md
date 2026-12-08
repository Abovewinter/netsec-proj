# Getting started: run the project from scratch

This guide takes you from an empty laptop to trained models, results tables, figures and the 3D demo. It is written for **Windows** (PowerShell). macOS/Linux commands are given where they differ.

Times below were measured on a 2-core machine. A normal laptop is usually similar or faster.

**The project has two parts:**

| Part | Folder | What it is | Needs |
|---|---|---|---|
| Detector | `src/swatad/` | Python package: trains the ML models (PCA, Isolation Forest, USAD, GDN) on SWaT/WADI and evaluates them | Python + the iTrust data |
| Demo | `simulation/` | 3D web page of the SWaT plant where you click equipment to "attack" it. It currently uses a **simulated** detector, not the trained model | Node.js |

---

## 1. Install the tools (once)

1. **Python 3.10 or 3.11** (3.12 also works) from [python.org](https://www.python.org/downloads/). During install, tick **"Add python.exe to PATH"**.
   - **Do not use Python 3.13.** The project pins PyTorch 2.3.1, which has no 3.13 build.
   - Check with `py -0`. It lists the installed versions.
2. **Git for Windows** from [git-scm.com](https://git-scm.com/download/win). You need it for **Git Bash**, which runs the `.sh` scripts.
3. **Node.js 20.10 or newer**, only for the demo, from [nodejs.org](https://nodejs.org/) (LTS). Check with `node --version`.
4. Optional: **VS Code** to browse the code and open terminals.

## 2. Open the project

The project root is the folder that contains `pyproject.toml`:

```
C:\Users\dclwh\OneDrive\Desktop\network_sec\netsec-proj-main\netsec-proj-main
```

Open a PowerShell terminal **in that folder**. Either:
- in VS Code: *File → Open Folder…*, then *Terminal → New Terminal*, or
- in Explorer: open the folder, type `powershell` in the address bar and press Enter.

**Run every Python command from this folder.** The code finds `data/`, `models/` and `results/` relative to it.

> OneDrive tip: the next step creates a `.venv` folder with thousands of files, which OneDrive will try to sync. Pausing OneDrive sync while you work, or keeping a copy of the project outside OneDrive, avoids slowdowns.

## 3. Create the Python environment (once)

```powershell
py -3.10 -m venv .venv            # or: py -3.11 -m venv .venv
.venv\Scripts\Activate.ps1        # the prompt now starts with (.venv)
python -m pip install --upgrade pip
pip install -e ".[dev]"           # installs PyTorch (CPU), pandas, scikit-learn, pytest; ~5 min
```

- If PowerShell says *"running scripts is disabled"*, run `Set-ExecutionPolicy -Scope CurrentUser RemoteSigned` once, then activate again.
- macOS/Linux: `python3.10 -m venv .venv && source .venv/bin/activate`.
- **Every time you open a new terminal**, activate the environment again with `.venv\Scripts\Activate.ps1`.

## 4. Check the install: run the tests

```powershell
python -m pytest -q
```

Before the data is converted, expect `35 passed, 2 skipped`; after step 6, `36 passed, 1 skipped`. The tests use small synthetic data, so they need no dataset and take under a minute.

## 5. Put the data in place

The raw iTrust files are not part of the code. For SWaT, copy the two files below into `data\raw\swat\`:

```powershell
mkdir data\raw\swat -Force
copy ..\netsec_data\swat\SWaT_Dataset_Normal_v1.xlsx data\raw\swat\
copy ..\netsec_data\swat\SWaT_Dataset_Attack_v0.xlsx data\raw\swat\
```

- Use **Normal_v1**, not v0: v0 includes 30 minutes of tank draining.
- WADI is optional. If you have it, put its two CSVs in `data\raw\wadi\WADI.A2_19 Nov 2019\` (see `README.md`). Without it, every WADI step is skipped automatically.

## 6. Convert the data (once, ~3 min)

```powershell
python -m swatad.convert
```

Expected output:

```
converting SWaT (reading xlsx takes a few minutes)...
WADI raw files not found in data\raw\wadi\WADI.A2_19 Nov 2019, skipping
swat_test.parquet: rows=449919 signals=51 attack_frac=0.1214
swat_train.parquet: rows=495000 signals=51 attack_frac=0.0000
```

This writes fast Parquet copies to `data\processed\`. Every later step reads those. An `openpyxl ... Unknown extension` warning is harmless.

## 7. Run the detectors

### 7a. Smoke test (seconds)

```powershell
python -m swatad.run --dataset swat --model pca --seed 0
```

The command prints one line with results for each threshold rule. If you see that line, the full pipeline works: load → train → score → evaluate → save.

### 7b. The main model: GDN (~2 min)

```powershell
python -m swatad.run --dataset swat --model gdn --seed 0
```

It trains the Graph Deviation Network and saves it to `models\swat_gdn_s0.pkl`. It writes `results\swat_gdn_s0.json` (all metrics) and `results\swat_gdn_s0_scores.npz` (raw scores). The output has two lines:

- **`stage localisation ...`**: on detected attacks, how often the alarm named the truly attacked plant stage, under three rules (`onset`, `peak`, `upstream`).
- **`swat_gdn_s0: ...`**: F1, point-adjusted F1, composite F1 and attacks detected (`events=26/35`) for each threshold rule:
  - `best_f1` is the paper protocol and peeks at the labels.
  - All the other rules (`val_*`, `stage_*`) only use normal data, so they are what a real deployment would get.

### 7c. Our improvement: rolling normalisation (re-uses the trained model, ~30 s)

```powershell
python -m swatad.run --dataset swat --model gdn --seed 0 --reuse --reuse-tag= --tag _rolling --norm-stats rolling
```

This loads `swat_gdn_s0.pkl` without retraining, re-scores it with the drift-adaptive normaliser, and saves results under the name `swat_gdn_rolling_s0`. Write `--reuse-tag=` exactly as shown: an empty `""` argument gets lost in Windows PowerShell.

For comparison, the official GDN normalisation, which is not deployable because it uses statistics from the whole test set:

```powershell
python -m swatad.run --dataset swat --model gdn --seed 0 --reuse --reuse-tag= --tag _teststats --norm-stats test
```

### 7d. Everything at once (Git Bash)

The scripts are bash scripts. Open **Git Bash** in the project folder (right-click the folder → *Open Git Bash here*) and run:

```bash
bash scripts/run_improvements.sh   # GDN x 3 seeds x 3 normalisations, then tables + figures; ~7-10 min
bash scripts/run_all.sh            # the original full grid: all 4 models x 3 seeds (+ WADI if present); can take an hour or more
```

- Both scripts find the virtual environment on their own and skip runs that already have results.
- `run_all.sh` does not rebuild tables or figures. Run step 8 afterwards.

## 8. See the results

```powershell
python scripts\report.py     # results\*.json  -> results\summary.md (mean ± std over seeds)
python scripts\figures.py    # results\*.npz   -> results\fig_*.png
```

| File | What it shows |
|---|---|
| `results\summary.md` | Every model × threshold rule, plus the table "which stage does the alarm name?" |
| `results\fig_stages_swat_gdn_s0.png` vs `..._gdn_rolling_s0.png` | Stage alarms over the 5-day test. Orange boxes mark the truly attacked stage. Good before/after slide |
| `results\fig_trace_*.png` | Anomaly score over time, with attacks shaded |
| `results\fig_protocols_swat.png` | How much point-adjust inflates F1 |
| `results\stage_improvements\` | Our finished 3-seed SWaT results (tables, figures, JSON), already computed |

> ⚠️ `report.py` and `figures.py` rebuild `summary.md` and the figures from the runs **on your machine**. If you have only run GDN, the table will only contain GDN. The team's original full table and figures are backed up in `results\original_team\`.

## 9. Run the demo (3D plant simulation)

```powershell
cd simulation
npm ci          # once: installs three.js
npm run build   # once: copies three.js into public/ and writes index.html
npm start       # prints: SWaT simulation: http://localhost:3000
```

Open **http://localhost:3000** in a browser.
- Drag to rotate, scroll to zoom.
- **Click a pump, tank or valve to attack it**, and click again to stop.
- The log at the bottom shows detections and repairs. **Auto** starts random attacks.
- Stop the server with `Ctrl+C`.
- `npm test` runs the demo's 33 tests.

> By default the demo's detector is a **dummy**: it "detects" each attack with probability 0.8. To use the trained GDN instead, see 9b.

### 9b. Run the demo with the trained model

Needs `data\processed\` (step 6) and `models\swat_gdn_s0.pkl` (step 7b). In one terminal, from the project root:

```powershell
python -m swatad.serve           # ~10 s to start, then: GDN live detector: http://127.0.0.1:8000
```

In a second terminal:

```powershell
cd simulation
$env:DETECTOR_URL="http://127.0.0.1:8000"; npm start     # macOS/Linux: DETECTOR_URL=http://127.0.0.1:8000 npm start
```

The first log row now reads *GDN detector · live SWaT feed*. The SWaT test recording plays at 20× real time, and the model scores each 10-second step as it arrives. The tanks and pumps follow the recorded sensor values.

- **Recorded attacks** show up on their equipment when the recording reaches them, the first about 1.5 minutes in and then every few minutes. The log says whether the model caught them.
- **Clicking equipment** injects an attack that fakes one of its signals: a step change, a frozen value or an oscillation. The model really scores it. Expect misses on tank levels and frozen values: the model only notices values that look impossible, not ones that look plausible.

Details are in `simulation/README.md` under "Trained model".

## 10. Troubleshooting

| Problem | Fix |
|---|---|
| `No matching distribution found for torch==2.3.1` | Your Python is 3.13 (or 32-bit). Install 64-bit Python 3.10/3.11 and recreate `.venv` |
| `ModuleNotFoundError: swatad` | The environment is not active (`.venv\Scripts\Activate.ps1`), or `pip install -e ".[dev]"` was not run |
| `FileNotFoundError: data/processed/...parquet` | You are not in the project root, or step 6 has not been run |
| `FileNotFoundError: models/...pkl` with `--reuse` | Train that model first (step 7b, same `--seed`) |
| `stage localisation skipped` | Normal for WADI (no root-cause labels). For SWaT it means `data/processed/swat_test.parquet` is missing or is not the Attack_v0 file |
| `bash: .venv/bin/python: No such file` | Update `scripts/*.sh` (the current versions detect the Windows layout), or run the commands from step 7 directly |
| Demo page says `Run npm run build first` | Run `npm run build` inside `simulation\` |
| `Activate.ps1 cannot be loaded` | `Set-ExecutionPolicy -Scope CurrentUser RemoteSigned` |

## Command reference

```
python -m swatad.run --dataset {swat,wadi} --model {pca,iforest,usad,gdn} --seed N
    [--tag _name]               suffix for result/model file names
    [--epochs N]                override USAD/GDN epochs
    [--quick]                   5% of train, 2 epochs: smoke test only, nothing saved
    [--reuse] [--reuse-tag=T]   load models/<dataset>_<model><T>_s<seed>.pkl instead of training
    [--norm-stats val|test|rolling] [--norm-window 8640]    GDN error normalisation
    [--drift-tol 1.5]           drop sensors that drift out of range on validation data
    [--config-from swat|wadi]   use the other dataset's hyperparameters
```

`README.md` has the design rationale, architecture and full results. It also explains the improvements, under "Stage detection and model improvements".
