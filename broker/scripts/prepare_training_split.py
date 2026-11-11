"""Split saved feature windows chronologically and add frozen novelty counts."""

import argparse
from collections import defaultdict
import csv
import json
from pathlib import Path
from tempfile import TemporaryDirectory

from build_feature import device_filename, recording_scope, scenario_scope
from package_experiment import digest, stamp


FEATURE_FOLDER = "window-features"


def window_start(row):
    return int(stamp(row["window_start_utc"]).timestamp())


def window_observations(events, window_seconds):
    topics, clients, connections = defaultdict(set), defaultdict(set), defaultdict(set)
    for event in events:
        timestamp = float(event["timestamp"])
        start = int(timestamp // window_seconds) * window_seconds
        client = event["client_id"]
        if client and event["session_id"]:
            clients[start].add(client)
        if client and event["event_type"] == "connect":
            connections[start].add(client)
        if (event["event_type"] == "publish_received" and event["session_id"]
                and event["username"] and event["topic"] and not event["topic"].startswith("$CONTROL/")):
            topics[event["username"], start].add(event["topic"])
    return topics, clients, connections


def fit_reference(observations, training_starts):
    topics, clients, _ = observations
    known_topics = defaultdict(set)
    for (username, start), observed in topics.items():
        if start in training_starts:
            known_topics[username].update(observed)
    return {
        "known_topics": {username: sorted(names) for username, names in sorted(known_topics.items())},
        "known_client_ids": sorted({client for start in training_starts for client in clients.get(start, ())}),
    }


def add_novelty(device_rows, broker_rows, observations, reference):
    topics, _, connections = observations
    known_topics = {username: set(names) for username, names in reference["known_topics"].items()}
    known_clients = set(reference["known_client_ids"])
    return (
        [{**row, "new_topic_count": len(topics.get((row["username"], window_start(row)), set())
                                       - known_topics.get(row["username"], set()))} for row in device_rows],
        [{**row, "new_client_count": len(connections.get(window_start(row), set()) - known_clients)}
         for row in broker_rows],
    )


def read_csv(path):
    with path.open(encoding="utf-8-sig", newline="") as source:
        return list(csv.DictReader(source))


def read_recording(run, begin, finish):
    # Respect the saved window selection and exclude explicit missing captures.
    features = run / FEATURE_FOLDER
    broker = [row for row in read_csv(features / "broker-features.csv")
              if row.get("capture_status", "complete") == "complete"]
    if not broker:
        raise ValueError(f"No usable broker windows in {run}")
    broker.sort(key=window_start)
    starts = {window_start(row) for row in broker}
    devices = [row for row in read_csv(features / "features.csv")
               if window_start(row) in starts and row.get("capture_status", "complete") == "complete"]
    widths = {int(row["window_seconds"]) for row in broker + devices}
    run_ids = {row["run_id"] for row in broker + devices}
    device_keys = {(row["username"], window_start(row)) for row in devices}
    if (len(widths) != 1 or min(widths) <= 0 or len(run_ids) != 1
            or len(starts) != len(broker) or len(device_keys) != len(devices)):
        raise ValueError(f"Expected one run and unique, equally sized feature windows in {run}")
    width = widths.pop()
    # Match the original builder's scope at the first and last logged second.
    events = (event for event in read_csv(run / "events.csv")
              if int(begin) <= float(event["timestamp"]) <= int(finish))
    topics, clients, connections = window_observations(events, width)
    topics = {key: values for key, values in topics.items() if key in device_keys}
    return devices, broker, (topics, clients, connections), width


def write_csv(path, rows):
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("x", encoding="utf-8", newline="") as target:
        writer = csv.DictWriter(target, fieldnames=list(rows[0]))
        writer.writeheader()
        writer.writerows(rows)


def write_partition(folder, device_rows, broker_rows, split):
    devices = defaultdict(list)
    for row in sorted(device_rows, key=window_start):
        devices[row["client_id"]].append({**row, "split": split})
    for client_id, rows in devices.items():
        write_csv(folder / "per-device" / device_filename(client_id), rows)
    write_csv(folder / "broker-features.csv", [{**row, "split": split} for row in broker_rows])


def prepare(normal_run, evaluation_run, output):
    metadata_path = normal_run / "metadata.json"
    metadata = json.loads(metadata_path.read_text(encoding="utf-8-sig"))
    begin, finish, _ = recording_scope(metadata)
    devices, broker, observations, width = read_recording(normal_run, begin, finish)
    if metadata.get("recording_id") != broker[0]["run_id"]:
        raise ValueError("Normal windows must match the recording ID in metadata")
    if metadata.get("condition") != "normal" or any(row["label"] != "normal" for row in devices + broker):
        raise ValueError("The normal source must contain only confirmed normal labels")
    percentages = {"train": 70, "validation": 15, "test": 15}
    train_end = len(broker) * percentages["train"] // 100
    validation_end = len(broker) * (percentages["train"] + percentages["validation"]) // 100
    if not 0 < train_end < validation_end < len(broker):
        raise ValueError("Too few normal windows to create nonempty train, validation and test splits")
    reference = fit_reference(observations, {window_start(row) for row in broker[:train_end]})
    devices, broker = add_novelty(devices, broker, observations, reference)
    partitions = [
        ("train", broker[:train_end]),
        ("validation", broker[train_end:validation_end]),
        ("test", broker[validation_end:]),
    ]

    truth_path = evaluation_run / "ground-truth.jsonl"
    records = [json.loads(line) for line in truth_path.read_text(encoding="utf-8-sig").splitlines() if line.strip()]
    scenario, begin, finish, _, _ = scenario_scope(records)
    evaluation_devices, evaluation_broker, evaluation_observations, evaluation_width = read_recording(
        evaluation_run, begin, finish)
    if evaluation_width != width or evaluation_broker[0]["run_id"] != scenario["run_id"]:
        raise ValueError("Evaluation windows must match the scenario ID and training window size")
    if scenario["run_id"] == broker[0]["run_id"]:
        raise ValueError("Training and evaluation must use separate recordings")
    evaluation_devices, evaluation_broker = add_novelty(
        evaluation_devices, evaluation_broker, evaluation_observations, reference)

    manifest = {
        **reference,
        "normal_run_id": broker[0]["run_id"],
        "evaluation_run_id": scenario["run_id"],
        "window_seconds": width,
        "normal_split_percentages": percentages,
        "normal_partitions": {
            split: {"first_window_utc": rows[0]["window_start_utc"],
                    "end_utc": rows[-1]["window_end_utc"], "window_count": len(rows)}
            for split, rows in partitions
        },
        "normal_capture_status_available": "capture_status" in broker[0],
        "normal_source_sha256": {
            name: digest(normal_run / name)
            for name in ("metadata.json", "events.csv",
                         f"{FEATURE_FOLDER}/features.csv", f"{FEATURE_FOLDER}/broker-features.csv")
        },
    }

    output.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(dir=output.parent) as temporary:
        staged = Path(temporary) / "dataset"
        for split, rows in partitions:
            starts = {window_start(row) for row in rows}
            folder = staged / ("test-normal" if split == "test" else split)
            write_partition(folder, [row for row in devices if window_start(row) in starts], rows, split)
        write_partition(staged / "test-attack", evaluation_devices, evaluation_broker, "test")
        (staged / "novelty-reference.json").write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
        staged.rename(output)
    return manifest


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--normal", type=Path, required=True, help="Normal recording folder with saved window features")
    parser.add_argument("--evaluation", type=Path, required=True, help="Held-out scenario folder with window features")
    parser.add_argument("--output", type=Path, required=True, help="New folder for split files and frozen reference")
    args = parser.parse_args()
    try:
        output = args.output.resolve()
        if output.exists():
            raise ValueError("Output folder already exists. Choose a new folder to preserve the split.")
        manifest = prepare(args.normal, args.evaluation, output)
    except (OSError, ValueError, KeyError, TypeError) as exc:
        parser.exit(1, f"Error: {exc}\n")
    for split, info in manifest["normal_partitions"].items():
        print(f"{split}: {info['window_count']} normal broker windows")
    print(f"Wrote split exports and novelty reference to {output}")


if __name__ == "__main__":
    main()
