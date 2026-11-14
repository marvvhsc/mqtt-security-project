# Train the detectors

This script trains models to spot unusual MQTT traffic. It also runs simple
rules for comparison. There is one model for each device
and another for the broker as a whole.

It reads saved data. It does not run live or block devices.

## Run

From the repository root, create the environment once:

```powershell
conda env create -f environment.yml
```

Activate it, then train the device models and the broker model:

```powershell
conda activate mqtt-security-project
python broker/scripts/train_prototype.py --dataset broker/data/splits --scope device --output .local/results/prepared-device
python broker/scripts/train_prototype.py --dataset broker/data/splits --scope broker --output .local/results/prepared-broker
```

Choose a new output folder each time. The script will not overwrite old results.

## What data goes in?

Each row describes five seconds of traffic. For example, two messages in five
seconds gives a publishing rate of 0.4 messages per second.

The default inputs are:

- Temperature and humidity: publishing rate, connections, disconnections,
  denied publishes and unexpected topics.
- Motion and smart plug: the same inputs, plus average message size in bytes.
- Whole broker: publishing rate, busiest logged second, connections,
  disconnections, denied publishes and rejected connections.

Device names choose which model to use. Timestamps, labels and attack names
are not model inputs. Quiet windows stay in the data. Missing measurements
are rejected rather than silently changed to zero.

## What happens during training?

Normal recordings stay in time order. A recording belongs to only one set.

| Set | Recordings | Rows per device or broker | Purpose |
|---|---:|---:|---|
| Training | First 26 | 9,332 | Learn normal behavior |
| Validation | Next 6 | 2,147 | Choose the alert cutoff |
| Normal test | Last 6 | 2,159 | Check false alarms after settings are fixed |

An alert cutoff is the score above which the model raises an alert.
The default cutoff accepts every normal validation row. A higher score
raises an alert. The score is not a probability.

Isolation Forest, LOF and One-Class SVM learn from normal training rows only.
The rules use the largest normal training/validation value for each input.
A rule alerts when any input exceeds its limit.

After saving the models and cutoffs, the script checks the existing attack data.
It does **not** read the normal test set. The separate
[comparison script](detector-results.md) checks normal-test false alarms.

## Where are the results?

Inside your chosen output folder:

- `metrics.json`: detection counts and false alarms.
- `settings.json`: inputs, model settings and cutoffs.
- `models.pkl`: trained models. Only load model files you trust.
- Prediction CSVs: each row's score and alert decision.

If the folder contains `INCOMPLETE.txt`, the run failed. Do not use its results.

## Current limits

Attacks cover temperature flooding and forbidden-topic attempts only.
Rows that cross an attack boundary or have no confirmed label are left out
of accuracy counts. These recordings have already been used for experiments,
so a final independent test requires fresh data.

The original logs for the 38 normal recordings are missing from the repository.
Training can use the CSVs, but checking how they were produced requires the logs.

Run the code checks with:

```powershell
python -m unittest discover -s broker/scripts -p 'test_*.py' -v
python -m unittest discover -s tests -p test_enforce_validation.py -v
```
