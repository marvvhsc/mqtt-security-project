# MQTT Capability-Restriction Experiments (260 Trials)

This directory contains the 260-trial experimental evaluation comparing
command-only capability restriction against whole-account disablement:

- **Experiment 1 — Monitoring Availability (240 trials):** varies reporting
  interval (`0.2s`, `1s`, `5s`, `45s`), reconnection delay (`0s`, `1s`, `5s`),
  and restriction timing (`0%`, `50%`, `94%` of the reporting cycle) across 5
  repetitions.
- **Experiment 2 — Containment Boundaries (20 trials):** tests shared-topic
  command permissions (`ON` vs. `OFF` on `home/livingroom/plug/set`) and
  confidentiality when a second client uses the same compromised credentials.

## Audit the submitted observations

From the repository root, run `check.py` with standard Python 3.12 (without `-O`):

```powershell
python experiments/check.py
```

This audits the sanitized traces and summary CSVs in `experiments/observations/`
(relative timestamps only; broker credentials, machine paths, raw broker logs,
and client identifiers are excluded). Expected totals:

- **260** completed traces (`240` availability + `20` boundary)
- **91 / 180** command-only availability trials with monitoring loss (`50.6%`)
- **562** missed state updates in total

In `observations/`, `availability.csv` and `boundary.csv` link each row to a
trace in `observations/traces/`. Times are in seconds relative to the
restriction request. `by-delay.csv` pools all three phase offsets; `by-phase.csv`
keeps them separate. Standard deviation uses `n - 1`.

## Re-run the local broker experiments

Requires Windows with Python 3.12, `paho-mqtt==2.1.0`, and a complete Mosquitto
2.1.2 installation (including Dynamic Security and CLI tools). From the
repository root in PowerShell:

```powershell
$env:MOSQUITTO_DIR = 'C:/Program Files/mosquitto'
python -B experiments/run_all.py
```

The harness uses the repository's `broker/scripts/` and `devices/smart_plug.py`,
spawns isolated temporary loopback brokers with ephemeral credentials, and
writes all run outputs to `.local/experiments-run/` (gitignored; override with
`EXPERIMENTS_OUT_DIR`).

- `study.py`: runs the boundary (2 workers) and availability (up to 12 workers)
  trials.
- `summary.py`: verifies the first availability batch and boundary trials.
- `verify_repeats.py`: verifies all five availability repetitions against broker
  and plug logs and writes `availability-240.csv`, `by-delay.csv`, and
  `by-phase.csv` into the output directory for comparison with
  `experiments/observations/`.
- `check.py`: always audits the committed `experiments/observations/`.
