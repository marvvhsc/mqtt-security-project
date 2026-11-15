# Record traffic and build features

The traffic scenario runs temperature messages at a normal rate, raises the
rate briefly, then returns to normal. Humidity can run alongside it as background
traffic.

For four-device normal recordings, use the [collection guide](normal-collection.md).
For saved training data, use the [detector guide](detector-prototype.md).

## Run the scenario

Start the broker using the [setup guide](broker-setup.md). Activate the project
Conda environment in each terminal below.

In a second terminal, start humidity with its account password:

```powershell
python devices/humidity_sensor.py --password 'YOUR_HUMIDITY_PASSWORD'
```

In a third terminal, preview and run the temperature scenario:

```powershell
python devices/traffic_scenario.py --dry-run
python devices/traffic_scenario.py --output .local/runs/scenario-check/ground-truth.jsonl
```

The real run asks for the temperature account password. Stop any other
temperature simulator first: using the same client ID disconnects its existing
connection. Use a new output folder for every run.

| Phase | Duration | Messages per second | Planned publishes |
|---|---:|---:|---:|
| Normal before | 20 seconds | 0.2 | 4 |
| Elevated rate | 10 seconds | 2 | 20 |
| Normal after | 20 seconds | 0.2 | 4 |

The runner waits for each broker acknowledgement. A disconnect, rejected publish
or timeout aborts the run. Check that the final status is `completed`.
An interrupted or aborted run must not be treated as a completed recording.
Stop humidity after the scenario ends.

## Export events and features

The scenario's JSONL file records what happened and when. The broker log records
what the broker observed. Keep both with the exported CSVs.

```powershell
python broker/scripts/collect_events.py --input broker/logs/dynsec.log --output .local/runs/scenario-check/events.csv
python broker/scripts/build_feature.py --events .local/runs/scenario-check/events.csv --ground-truth .local/runs/scenario-check/ground-truth.jsonl --device-registry broker/config/device-registry.json --output .local/runs/scenario-check/window-features/features.csv
```

The event exporter overwrites its output, so use a fresh folder. It reads the
whole log. Do not trim away earlier connections: the feature builder needs them
to identify device sessions.

The builder produces five-second device rows and a broker-wide CSV.
Labels follow the recorded scenario phases. A window crossing a phase boundary
is labelled `boundary`; it is excluded from normal/attack accuracy counts.
Labels and attack names must never become model inputs.

## Check recording coverage

No messages can mean a quiet device or missing observations. They need different
treatment.

When verified observation times are available, save them in
`capture-coverage.json` and pass it with `--capture-coverage`.
A normal recording uses `--metadata metadata.json` instead of `--ground-truth`.

- `capture_status=complete`: the whole window was observed. Quiet windows keep zeros.
- `capture_status=missing`: some or all of the window was not observed. Measurements stay blank.

Use complete windows for training. Never fill missing observations with zeros.
Without a coverage file, the export does not establish that recording was
continuous. The [normal collector](normal-collection.md) records coverage as part
of its checks.

## Reading the event files

Common scenario events are:

| Event | Meaning |
|---|---|
| `run_start`, `run_end` | Run settings and final status |
| `phase_start`, `phase_end` | Actual phase boundaries and intended labels |
| `connect`, `disconnect` | MQTT connection changes |
| `publish_attempt` | A message was submitted locally |
| `puback` | The broker accepted or rejected it |
| `error` | The run encountered a failure |

A local publish attempt does not prove broker acceptance. An accepted publish
does not prove subscriber delivery. Match acknowledgements by run and message ID,
not line order.

Broker event CSVs include time, event type, account, client ID, topic, message
size and session/message IDs. Broker timestamps have whole-second precision,
so events near phase boundaries cannot be matched with subsecond certainty.

`publish_received` means the broker received a publish.
`publish_denied` means the broker rejected a publishing attempt.
`tcp_accept` is an incoming network connection before MQTT authentication;
it may have no known account. Blank counts mean coverage is unknown.

## Prepare training data

Keep whole normal recordings together when assigning training, validation and
normal test sets. Keep attack recordings separate. See
[prepare training data](normal-collection.md#prepare-training-data) for the commands.

The current prepared CSVs are in `broker/data/splits/`. Their original normal
recordings are missing from this checkout, so a full rebuild needs those source
files. Existing [detection results](detector-results.md) use these prepared CSVs.
