# Local traffic and ground-truth handoff

Status: proposed interface for Members 3 and 4 to review. This documents the current implementation; it is not a claim of team agreement or completed AI integration.

## Setup and identities

Run PowerShell commands from the repository root. Use the local Dynamic Security broker at `127.0.0.1:1885`; see `intial_team_plan.md` for initialization. Adjust the absolute paths in `broker/config/mosquitto-dynsec.conf` for each machine. Devices require Paho MQTT; the scenario runner requires `paho-mqtt` 2.x. Credentials are local and must not be included in shared artifacts.

| Program | Account | Client ID | Topic | Default interval |
|---|---|---|---|---|
| `devices/temp_sensor.py` | `test_sensor` | `temp_sensor_01` | `home/livingroom/temp` | 5 seconds |
| `devices/humidity_sensor.py` | `humidity_sensor` | `humidity_sensor_01` | `home/livingroom/humidity` | 7 seconds |
| `devices/traffic_scenario.py` | `test_sensor` | `temp_sensor_01` | `home/livingroom/temp` | Phase dependent |

Accounts and topic permissions must already exist on this broker. Run the temperature simulator OR the scenario runner, never both with their default client ID: duplicate client IDs displace existing connections. Both use plain decimal payloads, MQTT v5, QoS 1 and non-retained publishes.

## Collect normal sessions

Use the [normal-session collection guide](normal-collection.md) for the four-device
collector, activity verification, plug-state confirmation and whole-recording
splits. It starts isolated loopback brokers and preserves the persistent broker.
Generated recordings and results can be kept under the ignored `.local/` folder.
The collector does not change existing dataset splits.

## Reproduce the bounded scenario

1. Start the broker and leave it running:

   ```powershell
   & "C:\Program Files\mosquitto\mosquitto.exe" -c ".\broker\config\mosquitto-dynsec.conf" -v
   ```

2. In a separate terminal, start humidity as independent normal traffic. Replace the placeholder privately:

   ```powershell
   py .\devices\humidity_sensor.py --password 'YOUR_HUMIDITY_PASSWORD'
   ```

3. Stop any temperature simulator. Preview the scenario, then run it; the real run prompts privately for the `test_sensor` password:

   ```powershell
   py .\devices\traffic_scenario.py --dry-run
   py .\devices\traffic_scenario.py
   ```

| Phase | Duration | Intended rate | Expected count under normal conditions | Intended label |
|---|---:|---:|---:|---|
| `normal_before` | 20 seconds | 0.2/s | 4 | normal |
| `elevated` | 10 seconds | 2/s | 20 | abnormal |
| `normal_after` | 20 seconds | 0.2/s | 4 | normal |

The first run is a modest rate increase for integration, not a demonstrated denial of service. Rate, durations, message cap and seed are configurable; use `--help`. The host is fixed to loopback. Limits are 20 messages/s, 600 total planned seconds and a configurable message cap (default 500, allowed range 1–10000). Plans exceeding the cap are rejected. One publish waits for acknowledgement before the next; slow acknowledgements reduce actual rate rather than causing catch-up traffic. A disconnect, rejected publish, acknowledgement timeout or message-cap exhaustion aborts the run. Ctrl+C records interruption. Non-completed runs exit unsuccessfully and must not be silently treated as complete experiments.

4. After completion, stop humidity. Export broker events to a NEW filename:

   ```powershell
   py .\broker\scripts\collect_events.py --input .\broker\logs\dynsec.log --output .\broker\data\scenario-check.csv
   ```

The collector overwrites its output and reads all historical input, not only this run. Preserve each experiment's raw log, CSV, ground truth and any enforcement audit together before reusing output filenames. The runner creates unique JSONL files under `broker/data/scenarios/`; `--output` permits an explicit filename but refuses to overwrite it.

## Proposed JSONL contract

Each line is one JSON object with `run_id`, UTC ISO 8601 `timestamp_utc`, and `event`. The filename run ID is allocated before password entry, so use recorded event timestamps, not the filename, as phase boundaries.

| Event | Additional fields and meaning |
|---|---|
| `run_start` | `host`, `port`, `username`, `client_id`, `topic`, `qos`, `seed`, `phases`, `max_messages`; phases are ordered `[name, duration_seconds, rate_per_second]` arrays |
| `connect` / `disconnect` | `reason`; describes MQTT connection outcome |
| `phase_start` | `phase`, `intended_label`, `duration_seconds`, `rate_per_second` |
| `publish_attempt` | `phase`, `mid`, `payload`, `result_code`; local publish submission, not proof of delivery |
| `puback` | `mid`, `outcome` (`accepted` or `rejected`), `reason`; broker acknowledgement |
| `phase_end` | `phase`; actual end of this phase |
| `error` | `message`; failure explanation |
| `run_end` | `status` (`completed`, `aborted`, `interrupted`), `attempted`, `queued`, `accepted`, `rejected` |

`queued` counts successful local submissions; `accepted` counts successful broker acknowledgements. Neither proves subscriber receipt. “No matching subscribers” is a successful acceptance. Match attempt/acknowledgement records by `(run_id, mid)`; callbacks can record an acknowledgement before its attempt record appears, so do not assume adjacent lines or fixed ordering. Abrupt process termination may leave no `run_end`; treat such artifacts as incomplete. Seed fixes generated readings, not operating-system scheduling or network timing.

## Joining labels with broker observations

- Broker CSV schema is `timestamp,timestamp_utc,event_type,client_id,username,topic,qos,retain,payload_size,outcome,reason,source_line,session_id,message_id,dup`. `publish_received` means observed incoming traffic, not authorization or delivery. `publish_denied` records denied attempts; `publish_ack` exposes PUBACK reasons. Payload content is unavailable. Regenerate older CSVs from the raw logs to obtain these fields.
- `tcp_accept` records a network connection accepted before MQTT login. Its client ID, username and session ID are blank. With `--device-registry`, the broker table reports `tcp_accept_count` separately from successful MQTT connections. If the run has no recorded TCP accepts, the count stays blank because coverage for this event is unverified.
- Select incoming publishes for the run's client ID, authenticated username and topic within its actual phase intervals. Restrict to this run; snapshots include older traffic. Admin `$CONTROL/dynamic-security/v1` publishes are management traffic, not device samples.
- Use actual `phase_start` / `phase_end` timestamps as half-open intervals `[start, end)`. Broker timestamps currently have whole-second resolution, whereas runner timestamps have fractions. Events near phase boundaries can be ambiguous; document this and avoid claiming subsecond matching accuracy. Message IDs are scoped to connections and can be reused; retain session/client identity when correlating runner records.
- Labels describe intended phases, not detector predictions. Do not feed labels or scenario markers into model features. Define how feature windows crossing phase boundaries are labeled or excluded with Members 3 and 4.
- Keep run/session boundaries for training, validation and final testing. These short smoke tests are integration evidence, not an adequate training dataset. Disconnected and recovery intervals need explicit treatment: reconnects and pending QoS messages can affect traffic rates.
- Give `build_feature.py` the full collector CSV, not just a run time slice. It uses pre-run connections and `broker_start`/`broker_stop` events to reconstruct session lifetimes. Idle windows continue until disconnect, client replacement, broker lifecycle boundary or run end; phase-crossing windows remain `boundary`. The builder rejects invalid numeric values, unpaired/overlapping phases and outputs that alias either input file.

## Capture coverage for feature exports

For a new recording, save `capture-coverage.json` with the UTC intervals when broker observation was verified. Use capture checks or run notes to identify interruptions and recovery. After an interruption, verify that logging and device session tracking have resumed before opening the next interval. Message inactivity alone does not establish capture coverage.

This example records a ten-second gap between two verified intervals.

```json
{
  "complete_intervals": [
    {"start_utc": "2026-11-10T04:00:00Z", "end_utc": "2026-11-10T04:00:20Z"},
    {"start_utc": "2026-11-10T04:00:30Z", "end_utc": "2026-11-10T04:01:00Z"}
  ]
}
```

From the project root, point `$run` at the folder with the verified recording.

```powershell
python .\broker\scripts\build_feature.py `
  --events "$run\events.csv" `
  --metadata "$run\metadata.json" `
  --device-registry .\broker\config\device-registry.json `
  --capture-coverage "$run\capture-coverage.json" `
  --output "$run\window-features\features.csv"
```

For a scenario, use `--ground-truth "$run\ground-truth.jsonl"` in place of `--metadata`.

Both tables include every full window inside the run. A window entirely covered by verified intervals has `capture_status=complete`. Quiet windows, including windows when a registered device was offline, keep their zero counts. Other windows have `capture_status=missing` and blank traffic measurements, including windows that were only partially captured. Ground-truth labels still describe the experiment phases. Filter to complete rows before selecting model inputs.

The archived normal CSVs used a 30-second inactivity filter. Rebuilding that recording with the current builder can produce different row counts.

## Prepared data and detector handoff

The current prepared dataset is in `broker/data/splits/`. Its 38 normal
recordings are assigned chronologically by whole recording: 26 for training,
6 for validation and 6 for normal testing. The ten separate attack trials target
temperature flooding and forbidden-topic attempts. The trainer treats those
already-inspected attack exports as development data.

Use the [detector guide](detector-prototype.md) to train on these CSVs.
The [comparison results](detector-results.md) record features, cutoff policies,
detection counts, false alarms and the Isolation Forest investigation.
The [feature and cause plan](feature-and-cause-plan.md) describes remaining cause
attribution and response integration.

`prepare_training_split.py` can prepare new splits from at least three normal
recording folders and one or more evaluation folders. Follow the
[collection guide](normal-collection.md#prepare-training-data).
It saves each recording's bounds/counts/hashes and the frozen topic/client
reference learned from normal training only. Device `new_topic_count` counts
observed publish topics outside that learned list. Broker `new_client_count`
counts successfully connecting client IDs outside the training list.

The latest normal raw recording directories and their exact preparation recipe
are absent from the repository, so the current export cannot be rebuilt from
this checkout alone. The old `normal/run-01` and `attack/publish-rate-01` paths
were removed upstream and must not be used as current reproduction instructions.
Use a new output directory when preparing data; never overwrite the shared splits.

## Evidence collected locally

On October 23, 2026, manual tests verified both persistent devices, rejection of each sensor's door-command publish (PUBACK 135), and disabling/re-enabling `test_sensor` while humidity continued. After the temperature pause fix, the inspected isolation run had no observed recovery backlog burst.

The completed scenario `20261023T093231Z-19c4f5ba` recorded 28 attempts and 28 accepted acknowledgements. Its broker CSV matched 4 / 20 / 4 publishes across the phases; humidity contributed seven readings spaced seven seconds apart. These are local development observations, not automated regression tests, detection-quality results or a load-capacity benchmark.

## Team decisions still needed

Members 3 and 4 should review event fields, window length, boundary labeling, incomplete-run handling, and the desired normal-run variation and elevated rates. Member 1 should review broker observation completeness and the mapping from authenticated username to enforcement. Member 2 supplies repeatable traffic and ground truth. No detector is currently connected by this runner; it does not automatically disable accounts.
