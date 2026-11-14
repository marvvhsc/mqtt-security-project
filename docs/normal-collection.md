# Collect normal traffic

Use this to record ordinary behavior from the temperature, humidity, motion
and smart-plug simulators. The script starts its own local broker with temporary
accounts. It leaves your usual broker and accounts alone.

## Run

Install Mosquitto and use the [project environment](../environment.yml).
From the repository root:

```powershell
conda activate mqtt-security-project
python broker/scripts/collect_normal.py --sessions 4 --seed 7 --dry-run
python broker/scripts/collect_normal.py --sessions 4 --seed 7 --output .local/runs/normal-collection
```

The first command previews the schedule. The second collects the traffic.
Keep the computer awake and choose a new output folder for another collection.

Mosquitto is expected at `C:/Program Files/mosquitto`. If yours is elsewhere,
add `--mosquitto-dir` followed by its folder path.

## What does it record?

Sessions alternate between:

- Steady behavior: about 10 minutes with no sensor restarts.
- Changing behavior: about 3 to 4 minutes with different reporting speeds,
  quiet periods, device restarts and plug commands.

The seed repeats the schedule. Actual readings and timing can still differ.

The script checks that devices keep reporting as planned. For a plug command,
it checks both that the broker accepted it and that the plug reported the
requested ON/OFF state. Planned offline periods are allowed.

Successful sessions save logs, events, metadata and five-second feature CSVs.
Failed sessions keep their available evidence, but must not be used as completed
normal recordings.

## Prepare training data

Collect at least three successful sessions. This command keeps whole recordings
together and assigns them in time order to training, validation and normal test.
It aims for 70%, 15% and 15% of recordings, with at least one in each set.

```powershell
$normal = @(Get-ChildItem .local/runs/normal-collection -Directory |
    Where-Object { Test-Path (Join-Path $_.FullName 'metadata.json') } |
    ForEach-Object { $_.FullName })
$evaluation = @(Get-ChildItem broker/data/attack -Directory |
    Where-Object { Test-Path (Join-Path $_.FullName 'ground-truth.jsonl') } |
    ForEach-Object { $_.FullName })
python broker/scripts/prepare_training_split.py --normal $normal --evaluation $evaluation --output .local/datasets/normal-collection
```

Each normal folder needs its saved `window-features/` CSVs. Attack folders also
need `ground-truth.jsonl`, which records what happened during the trial.
Attack recordings stay separate from normal training and validation.

To train on this new collection, use the [training commands](detector-prototype.md)
with `--dataset .local/datasets/normal-collection` and new output folders.

This creates a new dataset. It does not recreate the current 38-recording export,
whose original normal recordings are missing.

## Check the collector code

```powershell
python -m unittest discover -s broker/scripts -p test_collect_normal.py -v
```

These tests check reporting gaps, command responses and shutdowns.
A successful collection means the recording passed the collector's checks. It does not
prove that a model trained on it will detect attacks well.
