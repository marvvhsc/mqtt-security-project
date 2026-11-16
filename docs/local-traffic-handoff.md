# Record traffic and build features

The traffic scenario runs temperature messages at a normal rate, raises the
rate briefly, then returns to normal. Humidity can run alongside it as background
traffic.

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

## Reproduce the event CSV

`collect_events.py` converts the Mosquitto log into `events.csv`. After the
scenario finishes, run this from the repository root. If your broker writes to
a different file, use the path from its `log_dest file` setting.

```powershell
$run = '.local/runs/scenario-check'
Copy-Item -LiteralPath 'broker/logs/dynsec.log' -Destination "$run/broker.log"
python broker/scripts/collect_events.py --input "$run/broker.log" --output "$run/events.csv"
Import-Csv "$run/events.csv" | Group-Object event_type | Select-Object Name, Count
```

For a saved normal or attack recording, set `$run` to its folder and skip
`Copy-Item` if it already contains `broker.log`. Use a different `--output`
path to keep an existing CSV. The collector reports how many events it wrote
from the whole log, including activity outside the scenario. Keep earlier
connection lines so it can associate later publishes with the right account and
session.

To collect while the broker is running, use the active log as `--input` and add
`--follow`. It reads existing lines first, then appends new events until you
press Ctrl+C. Restart it with a fresh output path if the broker log is replaced
or truncated.

To reproduce the dataset:

```powershell
& "$env:USERPROFILE\miniconda3\python.exe" -B .\broker\scripts\collect_normal.py --sessions 48 --steady-seconds 3390 --seed 14
```

Let it run for about **one day**. This schedule alternates 24 steady sessions
of 56 minutes and 30 seconds each with 24 varied sessions of 3–4 minutes each.

## Build features

The scenario's `ground-truth.jsonl` marks the phase times. Keep it alongside
the broker log and CSVs so the feature builder can label the recorded traffic.

```powershell
python broker/scripts/build_feature.py --events "$run/events.csv" --ground-truth "$run/ground-truth.jsonl" --device-registry broker/config/device-registry.json --output "$run/window-features/features.csv"
```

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

The current prepared CSVs are in `broker/data/splits/`. To reproduce them
exactly, you need the original normal recordings listed in
`broker/data/splits/novelty-reference.json`. Those recordings are kept locally
outside Git. Existing [detection results](detector-results.md) use the prepared CSVs.
