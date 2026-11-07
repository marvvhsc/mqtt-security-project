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
- Select incoming publishes for the run's client ID, authenticated username and topic within its actual phase intervals. Restrict to this run; snapshots include older traffic. Admin `$CONTROL/dynamic-security/v1` publishes are management traffic, not device samples.
- Use actual `phase_start` / `phase_end` timestamps as half-open intervals `[start, end)`. Broker timestamps currently have whole-second resolution, whereas runner timestamps have fractions. Events near phase boundaries can be ambiguous; document this and avoid claiming subsecond matching accuracy. Message IDs are scoped to connections and can be reused; retain session/client identity when correlating runner records.
- Labels describe intended phases, not detector predictions. Do not feed labels or scenario markers into model features. Define how feature windows crossing phase boundaries are labeled or excluded with Members 3 and 4.
- Keep run/session boundaries for training, validation and final testing. These short smoke tests are integration evidence, not an adequate training dataset. Disconnected and recovery intervals need explicit treatment: reconnects and pending QoS messages can affect traffic rates.
- Give `build_feature.py` the full collector CSV, not just a run time slice. It uses pre-run connections and `broker_start`/`broker_stop` events to reconstruct session lifetimes. Idle windows continue until disconnect, client replacement, broker lifecycle boundary or run end; phase-crossing windows remain `boundary`. The builder rejects invalid numeric values, unpaired/overlapping phases and outputs that alias either input file.

## Evidence collected locally

On October 23, 2026, manual tests verified both persistent devices, rejection of each sensor's door-command publish (PUBACK 135), and disabling/re-enabling `test_sensor` while humidity continued. After the temperature pause fix, the inspected isolation run had no observed recovery backlog burst.

The completed scenario `20261023T093231Z-19c4f5ba` recorded 28 attempts and 28 accepted acknowledgements. Its broker CSV matched 4 / 20 / 4 publishes across the phases; humidity contributed seven readings spaced seven seconds apart. These are local development observations, not automated regression tests, detection-quality results or a load-capacity benchmark.

## Team decisions still needed

Members 3 and 4 should review event fields, window length, boundary labeling, incomplete-run handling, and the desired normal-run variation and elevated rates. Member 1 should review broker observation completeness and the mapping from authenticated username to enforcement. Member 2 supplies repeatable traffic and ground truth. No detector is currently connected by this runner; it does not automatically disable accounts.
