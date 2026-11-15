# Detector to enforcement handoff

`broker/scripts/detector_handoff.py` connects frozen **device-level** detector
settings to Member 1's existing `enforce.py`. It does not train models or change
the teammate's training/evaluation code. It processes a saved feature CSV in a
batch; continuous log collection, feature updates and detector invocation remain
to be connected for a live service.

## 1. Export and review alerts

Run from the repository root. Start with the frozen rule baseline, which needs
only standard Python:

```powershell
python .\broker\scripts\detector_handoff.py --features .\broker\data\splits\test-attack\per-device\temp_sensor_01.csv --detector upper_rule --output .local\handoff\rules-check
```

This uses the saved `models/full/device/calibration.json` zero profile. It creates
`predictions.jsonl`, individual `alert-01.json` files and `summary.json`. Output
folders must be new. It never changes broker accounts without `--apply`.

For an ML detector, activate the pinned environment described in
`environment.yml`, then explicitly choose `one_class_svm`, `local_outlier_factor`
or `isolation_forest` instead of `upper_rule`. The saved full-input device models
and their feature order/cutoffs are reused. This is not the traffic-only variant
from the comparison experiment, and no final model choice is assumed. Only load
trusted local model pickle files with the matching package versions.

## 2. Alert interface

An abnormal decision produces an account-level request, for example:

```json
{
  "action": "disable",
  "username": "test_sensor",
  "reason": "Rule limits exceeded: publish_rate"
}
```

The real exported file adds detector/run/window information. The existing
controller accepts these extra fields. It uses the authenticated **username**,
not a client ID. Multiple flagged windows for one account yield one disable alert
per invocation, using the latest abnormal window. Separate invocations can repeat
the request; there is no persistent incident deduplication service yet.

Ground-truth labels and scenario names never determine the prediction. Only
explicitly complete capture rows are accepted. Missing/invalid measurements,
duplicate account windows, unsupported accounts and broker-wide aggregate rows
are rejected. A broker-wide alert does not identify an account and must not be
translated into an arbitrary device restriction.

## 3. Apply only after generating fresh evidence

Once the chosen detector has been reviewed with its owner, a fresh feature batch
can be processed with `--apply --port 1885`. By default the latest flagged window
must have ended within 30 seconds and must not be in the future. Historical
training/test decisions are refused for automatic application. Timestamps and
host clocks must be correct. Do not enlarge the age limit to replay old results
against the live home.

The command prompts for the admin password (or uses `MOSQUITTO_ADMIN_PASSWORD`),
then passes each request through `enforce.py`. Results are stored in the new
folder's `enforcement.jsonl`. Command completion is not a delivery/disconnection
measurement: verify with clients as in the existing permission/isolation tests.
This tool disables accounts; it has no automatic recovery timer. Explicitly
re-enable affected test accounts afterward using `enforce.py --action enable`.

If `INCOMPLETE.txt` remains, processing/application did not finish. Some actions
may already have happened. Inspect the audit and broker state before retrying.

## Verification

```powershell
python -m unittest discover -s tests -p test_detector_handoff.py -v
```

These tests cover score direction/cutoff, account identity, capture validation,
label independence, per-account aggregation, stale-alert protection and actual
`enforce.py --dry-run` compatibility. They do not establish ML detection quality,
live mitigation latency or a completed autonomous detector loop.
