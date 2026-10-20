# MQTT security project — getting started together

## Who is doing what right now?

Names: Member 1 — Claine; Member 2 — Marvel; Member 3 & 4 Ko Dhana/Ko Vincent.

| Member | Responsibility in simple terms |
|---|---|
| Member 1 | Runs the message broker, controls access, collects events and later applies restrictions. |
| Member 2 | Builds fake smart-home devices and controlled attack traffic. |
| Member 3 | Suggested split: turns events into features and prepares training data. |
| Member 4 | Suggested split: builds the AI detector and produces alerts. |

Members 3 and 4 jointly own the AI/detection component. Their individual split above is a suggestion to agree together, not a previously confirmed assignment.

The project in one sentence: simulate smart-home messages, detect suspicious behavior, and have the broker restrict the responsible device.

```text
Member 2 sends traffic → Member 1's broker records events
→ Members 3 and 4 detect suspicious behavior
→ Member 1's controller requests a broker restriction (future work)
```

Testing/evaluation responsibilities will be organized later. Small component checks still happen during development so we know the pieces work.

The AI implementation should be agreed together. The original proposal used Isolation Forest or an autoencoder; an LLM is not currently integrated. The interfaces below let the AI component start without assuming a particular model.

## What is already working?

Configured Mosquitto 2.1.2 locally and tested:

- MQTT v5 publishing/subscribing.
- Username/password authentication; anonymous/wrong-credential rejection was reported during setup.
- Allowed temperature publishing and forbidden sensor publishing to a door-command topic.
- Topic read permissions: a sensor's door-topic subscription was accepted, but the test door message was not delivered to it.
- Direct broker logging: ten messages sent, ten received and ten incoming publish records counted.

These original checks used port 1884. The main setup now uses Dynamic Security on 1885, with working Python event collection and account enforcement tested using fabricated alerts. AI detection is not integrated; full performance/security evaluation is pending. See the main-broker instructions below.

## Member 2: “I need somewhere to send my devices’ messages.”

We already tested this with Mosquitto's command-line tools:

```text
mosquitto_pub → Mosquitto broker → mosquitto_sub
```

Member 2 builds the Python equivalent: so that later

```text
Python sensor → Mosquitto broker → Python subscriber/controller
```

### First task

Replace the `mosquitto_pub` command with a Python device that:

1. Connects to `127.0.0.1`, port `1885`, using MQTT v5.
2. Logs in as `test_sensor` using your local Dynamic Security test password.
3. Uses a client ID such as `temp_sensor_01`.
4. Publishes a temperature reading to `home/livingroom/temp` every five seconds.
5. Keeps its connection open between readings.

Use the broker log and live CSV to confirm Python readings arrive. A receiving controller account must still be provisioned on the main broker; the original controller account does not transfer automatically.

Make the broker host, port, username, password, client ID and interval configurable. Agree any payload format changes with Members 3 and 4. A plain temperature value is enough for the first connection test; a device simulator and labeled attacks come afterward.

### Whose computer runs the broker?

The current listener is local only. `127.0.0.1` on Member 2's laptop points to Member 2's laptop, not Member 1's.

For independent development, Member 2 installs Mosquitto and runs a copy of this configuration locally, adjusting file paths and creating local passwords. For integration, we can run Member 2's Python program, the broker and the AI component on one computer. Remote laptop access is not configured yet.

## Members 3 and 4: “We need data to analyze.”

Your starting input is broker log events. The intended flow is:

```text
Member 2's devices → broker → raw log → Member 1's event adapter
                                           ↓
                              your features and AI detector
                                           ↓
                                         alert
                                           ↓
                              Member 1's enforcement controller
```

The event adapter and enforcement controller now exist and have been tested together on port 1885. The raw sample below is historical output from the original broker on 1884; current integration uses dynsec.log and dynsec-live.csv, described below.

### Actual sample logs from our working broker

This excerpt contains a successful sensor connection, one incoming temperature message, delivery to the controller and acknowledgement. It was read from `broker/logs/direct-test.log`; it is real test output, not an invented attack sample.

```text
1792069850: New client connected from 127.0.0.1:58895 as direct_test_01 (p5, c1, k60, u'temp_sensor').
1792069850: No will message specified.
1792069850: Sending CONNACK to direct_test_01 (0, 0)
1792069850: Received PUBLISH from direct_test_01 (d0, q1, r0, m1, 'home/livingroom/temp', ... (8 bytes))
1792069850: Sending PUBLISH to controller_01 (d0, q1, r0, m1, 'home/livingroom/temp', ... (8 bytes))
1792069850: Sending PUBACK to direct_test_01 (m1, rc0)
1792069850: Received PUBACK from controller_01 (Mid: 1, RC:0)
1792069850: Client direct_test_01 [127.0.0.1:58895] disconnected: connection closed by client.
```

| Useful field | Where it comes from |
|---|---|
| Timestamp | `1792069850`, at the beginning of the entry |
| Client ID | `direct_test_01` |
| Username | `temp_sensor` in the connection entry |
| Topic | `home/livingroom/temp` in the incoming publish |
| QoS | `q1` |
| Retain flag | `r0` |
| Payload size | `8 bytes` |
| Incoming publish event | `Received PUBLISH`, distinct from outgoing `Sending PUBLISH` |

Username must be associated with later publish events using the connection record. Payload content is not included here. This short excerpt contains one incoming message, so it cannot train a useful model by itself.

Another actual excerpt shows a rejected connection:

```text
1792069815: New connection from 127.0.0.1:54903 on port 1884.
1792069815: Sending CONNACK to controller_01 (0, 135)
1792069815: Client controller_01 [127.0.0.1:54903] disconnected: not authorised.
```

The rejection is visible, but these lines alone do not establish the precise credential mistake or provide a verified username. Do not label a single rejection as a brute-force attack.

### Your first tasks

1. Review the available fields above and tell Member 1 which additional observations you need.
2. Propose an agreed event format. A starting point is `timestamp, event_type, client_id, username, topic, qos, payload_size, outcome`.
3. Start feature calculations using sample events: for example, incoming publish count per client per five-second window.
4. Inspect MQTTEEB-D and develop the detector using its usable data alongside separately collected local traffic. Synthetic examples are only for initial code checks. The ten-message check is not an adequate training dataset.
5. Agree how real detector alerts identify the account to restrict. The controller already accepts a local JSON test alert; automatic detector-to-controller integration is still pending.

Member 1 owns collection/structured events; Members 3 and 4 own feature aggregation, detection and alerts. Decide how Members 3 and 4 split those tasks together. Missing fields and failed-login identities must be handled explicitly; do not assume every event contains every field.

## Planned real-world dataset: MQTTEEB-D

The team plans to use **MQTTEEB-D** as its real-world dataset, alongside the local Mosquitto testbed. Access, documentation, files, labels and usable features still need to be verified; no dataset experiment has been completed yet.

There are two connected parts of the project:

| Part | Purpose | What it can demonstrate |
|---|---|---|
| MQTTEEB-D analysis | Evaluate detection using an existing dataset intended to provide real-world traffic evidence | Detection performance on the inspected dataset and chosen split |
| Local Mosquitto testbed | Run our own simulated devices and controlled attacks | Live observation, detection, access control and automated restriction |

Using a real-world dataset does not make our local simulated devices real physical devices. Offline predictions on recorded data also do not demonstrate live enforcement. Report these two kinds of evidence separately.

### Dataset tasks and responsibilities

- **Member 3:** obtain and inspect the dataset with Member 4; record its source, permitted use, file types, labels, timestamps and device/session identifiers. Build the documented preprocessing and feature pipeline.
- **Member 4:** agree detection targets and training/validation/test partitions with Member 3; train/tune/evaluate the model and compare it with the rule baseline where compatible features exist.
- **Member 1:** check which dataset features can also be produced from broker observations. Supply the live event format and keep the detector/enforcement interface consistent.
- **Member 2:** produce local traffic and ground truth for complementary live experiments. Do not assume the local scenarios reproduce every dataset attack.

**Week 7 checkpoint:** confirm access and inspect a small sample. Determine whether files are packet captures, tabular features or another format. Do not assume broker logs and dataset records have the same schema or that dataset features are available live.

**Week 8 checkpoint:** produce a reproducible usable subset and feature dictionary, plus an explicit decision on how the dataset and testbed will be evaluated. For Isolation Forest, use verified normal records for training; keep validation and final test records separate. Split by recording/session/device where appropriate to avoid related traffic leaking across partitions.

If enough feature definitions match, cross-environment testing can be added with identical preprocessing. If they do not match, evaluate the dataset and live testbed separately and document the limitation. Do not claim dataset-to-live model transfer without testing a compatible model. Any access or compatibility blocker should be raised to the team before spending weeks on model training.

## Main broker: Dynamic Security on port 1885

Use `mosquitto-dynsec.conf` for ongoing development and the planned final system.

| Configuration | Port | Status |
|---|---|---|
| `broker/config/mosquitto-dynsec.conf` | 1885 | Main setup: Dynamic Security accounts/roles, event collection and enforcement |
| `broker/config/mosquitto.conf` | 1884 | Original setup, kept as a backup/reference; no need to start it |

These are two configurations of the same Mosquitto software. Starting both creates separate broker processes. Accounts and permissions do not transfer automatically between them.

### Current main-broker accounts

| Account | Purpose / permission |
|---|---|
| `admin` | Administers Dynamic Security; not an ordinary device account |
| `test_sensor` | Has role `temperature_publisher`, allowing publish to `home/livingroom/temp` |

The original `temp_sensor` and `home_controller` accounts belong to the old setup. Do not assume they exist on 1885. Additional device/controller accounts and permissions still need to be created. The innocent-second-account test is not completed yet.

The listener remains `127.0.0.1` only. Devices on other laptops cannot connect directly. For independent development, reproduce this setup locally; integrate all programs on one computer initially. TLS is not configured in this local prototype.

## Local setup and daily commands

Run commands from your project root in PowerShell. Python scripts use the standard library and require no extra packages.

```text
broker/
  config/
    mosquitto-dynsec.conf
    dynamic-security.json       # generated local accounts/roles; do not commit
    mosquitto.conf              # original backup configuration
    acl                        # original permissions, not used by the new config
    passwords                  # original credential file, not used by the new config
  scripts/
    collect_events.py
    enforce.py
    test-alert.json
  logs/
    dynsec.log
  data/
    dynsec-live.csv
    enforcement.jsonl
```

### First-time initialization on a new machine only

Do not repeat initialization over an existing working JSON file. Install Mosquitto, create the log folder and initialize local admin credentials:

```powershell
New-Item -ItemType Directory -Force .\broker\logs
& "C:\Program Files\mosquitto\mosquitto_ctrl.exe" dynsec init ".\broker\config\dynamic-security.json" admin
```

Choose a local admin password at the prompt. Save `broker/config/mosquitto-dynsec.conf`, replacing `C:/YOUR/PROJECT` with your own absolute path:

```conf
listener 1885 127.0.0.1
allow_anonymous false
plugin C:/Program Files/mosquitto/mosquitto_dynamic_security.dll
plugin_opt_config_file C:/YOUR/PROJECT/broker/config/dynamic-security.json
log_dest stdout
log_dest file C:/YOUR/PROJECT/broker/logs/dynsec.log
log_type all
connection_messages true
```

This config does not load the old `password_file` or `acl_file`. The plugin stores and updates accounts and roles in `dynamic-security.json`; do not edit that file manually while the broker runs.

### Terminal 1 — main broker

```powershell
& "C:\Program Files\mosquitto\mosquitto.exe" -c ".\broker\config\mosquitto-dynsec.conf" -v
```

Leave running. Closing this terminal stops the broker; saved accounts/roles persist. A connection-refused error usually means the broker is not listening on the selected port.

On a new setup, use another terminal to create the test sensor and its role. Replace `ADMIN_PASSWORD`; the first command prompts for a sensor password:

```powershell
& "C:\Program Files\mosquitto\mosquitto_ctrl.exe" -h 127.0.0.1 -p 1885 -u admin -P 'ADMIN_PASSWORD' dynsec createClient test_sensor
& "C:\Program Files\mosquitto\mosquitto_ctrl.exe" -h 127.0.0.1 -p 1885 -u admin -P 'ADMIN_PASSWORD' dynsec createRole temperature_publisher
& "C:\Program Files\mosquitto\mosquitto_ctrl.exe" -h 127.0.0.1 -p 1885 -u admin -P 'ADMIN_PASSWORD' dynsec addRoleACL temperature_publisher publishClientSend home/livingroom/temp allow
& "C:\Program Files\mosquitto\mosquitto_ctrl.exe" -h 127.0.0.1 -p 1885 -u admin -P 'ADMIN_PASSWORD' dynsec addClientRole test_sensor temperature_publisher
```

These initialization/account-creation steps are already completed on Member 1's machine. Do not recreate existing accounts/roles on every startup.

### Terminal 2 — live event collector

```powershell
python .\broker\scripts\collect_events.py --input .\broker\logs\dynsec.log --output .\broker\data\dynsec-live.csv --follow
```

Leave running. It reads existing log entries, then follows new complete lines. Stop with Ctrl+C. Each start overwrites the chosen output CSV; preserve experiment artifacts before restarting. Restart collection after log rotation/truncation.

### Terminal 3 — publish a test message

Use the password chosen for the Dynamic Security sensor:

```powershell
& "C:\Program Files\mosquitto\mosquitto_pub.exe" -h 127.0.0.1 -p 1885 -V mqttv5 -i unified_test_01 -u test_sensor -P 'SENSOR_PASSWORD' -t "home/livingroom/temp" -m "28.5" -q 1 -d
```

Expected: CONNACK 0 and PUBACK RC:0 or RC:16. RC:16 means no matching subscribers, not publish denial. No subscriber/controller account has yet been provisioned in this main setup.

Check collected events:

```powershell
Import-Csv .\broker\data\dynsec-live.csv |
    Where-Object { $_.client_id -eq 'unified_test_01' -and $_.event_type -eq 'publish_received' } |
    Format-Table client_id, username, topic, payload_size
```

Expected: `unified_test_01`, `test_sensor`, `home/livingroom/temp`, size `4`. Repeating the same client ID may produce multiple matching rows.

### Terminal 3 — Python enforcement

Disable and restore access; each command prompts for the admin password:

```powershell
python .\broker\scripts\enforce.py --action disable --username test_sensor
python .\broker\scripts\enforce.py --action enable --username test_sensor
```

Run one action, verify it with a separate client, then run the other. Disabled sensor: reconnect rejected with CONNACK 135. Enabled sensor: reconnect/publish accepted. The script defaults to port 1885 and permits modifying only `test_sensor` unless explicitly configured otherwise. It records request/results in `broker/data/enforcement.jsonl`; command completion alone is not proof of traffic restriction.

### Test alert interface for Members 3 and 4

`broker/scripts/test-alert.json` currently contains this fabricated request:

```json
{
  "action": "disable",
  "username": "test_sensor",
  "reason": "Fabricated alert for controller testing; not an AI detection"
}
```

Process it with:

```powershell
python .\broker\scripts\enforce.py --alert .\broker\scripts\test-alert.json
```

This disables the account. Verify rejection, then explicitly re-enable it. The controller currently reads one local request file per invocation; it is not an automatically running detector listener. Members 3 and 4 should agree the alert contract with Member 1 before integrating their detector. A real alert must identify the authenticated username, not blindly substitute a client ID.

### CSV interface for Members 3 and 4

```text
timestamp,timestamp_utc,event_type,client_id,username,topic,qos,retain,payload_size,outcome,reason,source_line
```

Current event types: `connect`, `disconnect`, `publish_received`, and explicitly identifiable `connection_rejected`. Empty fields mean unavailable/not applicable. A rejected connection's username is deliberately left empty rather than guessed. `publish_received` means observed incoming traffic, not proven authorization/delivery. Source lines refer to the input log and are not globally unique event IDs.

Historical `events.csv` and `live.csv` were collected from the original broker. Use `dynsec-live.csv` for current integration. Do not concatenate overlapping snapshots. These samples are not an adequate model-training dataset.

### Verified on the main broker

Based on the session's reported terminal tests:

- Test sensor connects and publishes to its allowed topic.
- Manual disabling disconnects an already-connected client and prevents reconnection.
- Re-enabling allows publishing again.
- Python disable/enable commands and a fabricated alert file successfully control access.
- Incoming publish and blocked-connection events appear in `dynsec-live.csv` while enforcement targets the same broker on 1885.

Still pending: innocent-second-account continuity, full device/controller permission migration, detector integration and performance/load evaluation. Historical ACL tests on 1884 do not prove the corresponding new roles on 1885 are correct; repeat them after migration.

### Share and commit

Share this README, configuration templates and scripts. Keep actual passwords, `passwords`, `dynamic-security.json`, logs and generated CSV/audit files out of source control. Use reviewed sample artifacts separately when needed. Command-line credentials can remain in shell history; the Python controller prompts instead of embedding a password in code, although it passes that password to the local control subprocess. The current unencrypted setup is local only.


## Team timeline: academic Weeks 6–16

Week 6 is the current week, not the sixth week of completed project implementation. Week 16 is the final presentation. Core implementation and planned experiments should finish by the end of Week 13. Weeks 14 and 15 are protected for debugging, report/PPT completion and rehearsal; Week 16 is presentation and submission readiness. If the actual report deadline is earlier, move its finalization accordingly.

### Responsibility agreement

For this schedule, use the following proposed split between the two AI members. Confirm it together before beginning the next stage; their individual split has not previously been finalized.

| Member | Owns | Main handoff |
|---|---|---|
| 1 | Broker, authentication, topic permissions, raw-event collection and structured-event adapter; enforcement controller | Structured events to Member 3; restriction outcome to Member 4 |
| 2 | Persistent device simulators, normal/attack traffic, configurable scenarios and timestamped ground truth | Repeatable scenarios and labels to Members 3 and 4 |
| 3 | Feature windows, dataset construction, data validation and rule-based detector | Identical feature format to Member 4; baseline alerts/results to evaluation |
| 4 | Isolation Forest, threshold selection, ML alerts and detection-quality analysis | Alerts to Member 1; ML results compared with Member 3's baseline |

Member 1's adapter produces individual structured events. Member 3 aggregates them into per-client time windows and feature rows. Member 4 consumes those feature rows. Each member tests and documents their own component; all four share integration, final experiments and presentation work.

### Scope for the core project

- Normal traffic from at least a temperature sensor and one other device type, with separate accounts and stable client IDs.
- Two required controlled scenarios: forbidden-topic publishing and publish flooding by an authenticated account. The first demonstrates access control; the second exercises behavior detection.
- Manual topic permissions, a rule-based baseline, one Isolation Forest model and one supported restriction/recovery action.
- Use MQTTEEB-D as the planned real-world dataset and collect complementary local testbed data. Verify dataset access, labels and compatibility in Week 7; create the usable pipeline in Week 8. Keep training, threshold-validation and final test runs separate.
- Failed-login bursts are optional after the core loop works. Do not promise that per-client ML will cover failed logins; identity may be incomplete.
- Custom native plugins, autoencoders, learned permissions, trust scores, homeowner approval, per-client rate limiting and Slowite are outside the core schedule. MQTTEEB-D evaluation is planned; dataset-to-live model transfer is conditional on feature compatibility.

The proposed restriction is temporary account disabling using a supported broker mechanism, subject to an early feasibility test. This is blocking, not rate limiting. Recovery can be an explicit administrative action; do not promise automatic return-to-normal detection while a client is blocked.

### Weekly team milestones

| Week | Team focus and concrete work | Completion checkpoint |
|---|---|---|
| **6 — Foundation and agreement** | Finish documenting existing broker checks. Share configuration/ACL and log sample. Member 2 connects a first Python sensor locally. Members 3 and 4 agree feature/model responsibilities. Agree account/topic mapping, event fields, timestamps and repository folders. | Another member can reproduce the broker setup; one Python device publishes successfully; a short interface specification exists. |
| **7 — Data and enforcement feasibility** | Member 1 prototypes structured events and tests an existing runtime restriction mechanism. Member 2 adds a second persistent device and scenario timestamps. Member 3 builds sample windows. Member 4 establishes the model input contract. | Known message count matches collected events; a test account can be restricted and restored; sample features can be loaded by the ML code. |
| **8 — First usable datasets** | Generate varied normal runs, implement controlled flooding and forbidden-topic attempts, finish the first feature pipeline and rule baseline, and train an initial Isolation Forest. Use fabricated alerts to exercise enforcement independently. | Raw events → feature rows → baseline/ML output works offline; alert → restriction works separately. |
| **9 — First integrated loop** | Connect the real detector to enforcement. Run a normal–attack–recovery scenario. Verify the intended account is restricted and an innocent device continues. Record timestamps at every boundary. | A reproducible end-to-end demonstration works. A detector miss is recorded honestly rather than hidden. |
| **10 — Tune and harden** | Use validation runs to tune rules/model thresholds. Handle duplicate alerts, account mapping, reconnect attempts and reset procedures. Confirm collector completeness at the intended experimental rates. | Both detector paths can run through the same interfaces; configuration choices and known limitations are documented. |
| **11 — Pilot experiments and feature freeze** | Run a small trial of every planned comparison/scenario. Agree final metrics, trial counts, run durations, seeds/configurations and result naming. Repair measurement issues. Freeze features at week end. | One complete pilot result set, working collection/analysis steps and an approved-by-team experiment checklist exist. |
| **12 — Main experiments** | Execute the fixed comparison matrix across repeated trials. Preserve raw data, settings, labels, alerts, enforcement actions and measurements. All members help run/check trials; each debugs their own component. | Most planned trials are complete, traceable and usable; missing/invalid runs are listed. |
| **13 — Finish evidence and freeze release** | Complete remaining valid trials, analyze results and finalize figures. Each member supplies their report draft and demo explanation. Freeze the reproducible code/configuration and record a backup demo. | Core implementation, planned experiments, figures and full first report draft are complete. |
| **14 — Protected buffer: debugging and report** | Fix demonstrated defects, rerun only affected trials, review figures/claims and integrate the report. Do not add features. Recheck clean setup on the presentation machine. | Report is near final; remaining issues are resolved or clearly documented; demo starts reliably. |
| **15 — Protected buffer: PPT and rehearsal** | Finalize report/slides, reconcile numbers, rehearse timing and questions, and practice failure recovery. Test backup video/screenshots and archive final deliverables. | A full timed rehearsal succeeds; slides/report/demo package are ready before Week 16. |
| **16 — Final presentation** | Run a short smoke test, present the frozen demo/results and submit the required materials. Use the backup recording if live execution fails. | Presentation and required submissions completed. |


