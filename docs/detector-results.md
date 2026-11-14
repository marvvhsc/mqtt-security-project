# Detector results

These results use the saved dataset from commit `3a11c58`.
These are development results. A final independent test requires fresh recordings.

## What was tested?

There are 55 five-second flood windows and 55 forbidden-topic windows.
All attacks target the temperature sensor.

False-alarm checks use 8,636 normal device rows across four devices,
and 2,159 normal broker rows. Counts below refer to five-second windows,
not separate attack attempts or alarm incidents.

## Results with the default inputs and cutoff

"Caught" means an alert during an attack. A false alarm means an alert during
normal traffic. Each attack column is out of 55.

| Scope | Detector | Flood caught | Forbidden topic caught | Normal-test false alarms |
|---|---|---:|---:|---:|
| Devices | Rules | 55 | 55 | 0 / 8,636 |
| Devices | Isolation Forest | 0 | 0 | 2 / 8,636 |
| Devices | LOF | 37 | 0 | 0 / 8,636 |
| Devices | One-Class SVM | 55 | 47 | 4 / 8,636 |
| Broker | Rules | 44 | 55 | 0 / 2,159 |
| Broker | Isolation Forest | 0 | 0 | 0 / 2,159 |
| Broker | LOF | 40 | 55 | 0 / 2,159 |
| Broker | One-Class SVM | 39 | 37 | 0 / 2,159 |

## Did simpler inputs help?

Yes, in this experiment:

- Device LOF and SVM using only traffic measurements caught all 55 flood windows
  with no normal-test false alarms. Separate security rules caught the 55
  forbidden-topic windows. Combined, they matched the device rule baseline.
- Broker SVM using traffic measurements plus the security rules caught 99 of 110
  attack windows with no normal-test false alarms.
- Allowing a few validation false alarms improved that broker result to 102 of
  110, but caused two normal-test false alarms.

These results do not establish performance on other attack types.

## Why did the temperature forest miss the attacks?

For temperature, the forest gives normal high-rate traffic and flood traffic
the same score. It also gives normal quiet traffic and forbidden-topic traffic
the same score. All 100 trees give each attack the same path as a normal input.

The denied-publish and unexpected-topic columns are always zero during normal
training, so the forest never learns to split on them.

A normal disconnect scores higher than the attacks and sets the default alert
cutoff. Both attacks fall below it. Using sklearn's default cutoff catches all
110 temperature attack windows, but wrongly flags 267 of 2,159 normal temperature
windows, about 12.4%.

Independent fits reproduced the saved forest scores exactly. Checks found no
scoring or counting bug. Changing the cutoff cannot separate identical scores.

## Reproduce the comparison

Activate the [project environment](../environment.yml), then run from the repository root:

```powershell
python broker/scripts/compare_feature_sets.py --dataset broker/data/splits --output .local/results/feature-cutoff-comparison
```

Use a new output folder. It contains models, settings, predictions and
`comparison.json`. All models and cutoffs are saved before attack and normal-test
data are scored.

<details>
<summary>All input and cutoff combinations</summary>

Full inputs are listed in the [training guide](detector-prototype.md).
Traffic inputs keep only rate for temperature/humidity, rate plus mean message
size for motion/plug, and rate plus busiest-second count for the broker.

The 0% setting accepts all normal validation rows.
The 0.1% setting allows at most two alerts among 2,147 validation rows per model.
Equal scores stay together, so there can be fewer alerts.

"Model + policy" means an alert from the model OR a positive security counter.
Those counters are denied publishes/unexpected topics for devices, and denied
publishes/rejected connections for the broker. The full-input rule baseline stays
unchanged across all comparisons.

| Scope | Inputs | Validation allowance | Model | Flood detected | Forbidden detected by model | Model + policy, all attacks | Normal-test false flags | Validation false flags |
|---|---|---|---|---:|---:|---:|---:|---:|
| device | full | 0% | Isolation Forest | 0/55 | 0/55 | 55/110 | 2 | 0 |
| device | full | 0% | LOF | 37/55 | 0/55 | 92/110 | 0 | 0 |
| device | full | 0% | One-Class SVM | 55/55 | 47/55 | 110/110 | 4 | 0 |
| device | full | 0.1% | Isolation Forest | 0/55 | 0/55 | 55/110 | 2 | 1 |
| device | full | 0.1% | LOF | 55/55 | 55/55 | 110/110 | 5 | 6 |
| device | full | 0.1% | One-Class SVM | 55/55 | 55/55 | 110/110 | 6 | 5 |
| device | traffic | 0% | Isolation Forest | 0/55 | 0/55 | 55/110 | 0 | 0 |
| device | traffic | 0% | LOF | 55/55 | 0/55 | 110/110 | 0 | 0 |
| device | traffic | 0% | One-Class SVM | 55/55 | 0/55 | 110/110 | 0 | 0 |
| device | traffic | 0.1% | Isolation Forest | 0/55 | 0/55 | 55/110 | 0 | 0 |
| device | traffic | 0.1% | LOF | 55/55 | 0/55 | 110/110 | 0 | 2 |
| device | traffic | 0.1% | One-Class SVM | 55/55 | 0/55 | 110/110 | 0 | 1 |
| broker | full | 0% | Isolation Forest | 0/55 | 0/55 | 55/110 | 0 | 0 |
| broker | full | 0% | LOF | 40/55 | 55/55 | 95/110 | 0 | 0 |
| broker | full | 0% | One-Class SVM | 39/55 | 37/55 | 94/110 | 0 | 0 |
| broker | full | 0.1% | Isolation Forest | 0/55 | 0/55 | 55/110 | 2 | 2 |
| broker | full | 0.1% | LOF | 47/55 | 55/55 | 102/110 | 2 | 2 |
| broker | full | 0.1% | One-Class SVM | 40/55 | 55/55 | 95/110 | 4 | 2 |
| broker | traffic | 0% | Isolation Forest | 0/55 | 0/55 | 55/110 | 0 | 0 |
| broker | traffic | 0% | LOF | 40/55 | 0/55 | 95/110 | 0 | 0 |
| broker | traffic | 0% | One-Class SVM | 44/55 | 0/55 | 99/110 | 0 | 0 |
| broker | traffic | 0.1% | Isolation Forest | 36/55 | 0/55 | 91/110 | 0 | 2 |
| broker | traffic | 0.1% | LOF | 47/55 | 0/55 | 102/110 | 2 | 2 |
| broker | traffic | 0.1% | One-Class SVM | 47/55 | 0/55 | 102/110 | 2 | 2 |

Normal-test false alarms are the same with and without these security checks,
because all security counters in the normal test are zero.

</details>

## What is still untested?

The original normal recordings are missing, so the CSVs cannot be rebuilt from
this checkout. Evaluation still needs fresh data, attacks on other devices,
cause explanations, live blocking/recovery tests and performance measurements.

The 72 code tests passed when these results were documented. Passing code tests
does not prove that a detector provides reliable security.
