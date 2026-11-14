"""Split normal recordings in time order and add novelty counts fitted on training only."""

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
    if output.exists():
        raise FileExistsError(f"Output already exists: {output}")
    normal_paths = [normal_run] if isinstance(normal_run, Path) else list(normal_run)
    evaluation_paths = [evaluation_run] if isinstance(evaluation_run, Path) else list(evaluation_run)
    if not normal_paths or not evaluation_paths or len(normal_paths) == 2:
        raise ValueError("Use one legacy normal recording or at least three whole normal recordings, plus evaluation data")
    sources = []
    for path in normal_paths:
        metadata = json.loads((path / "metadata.json").read_text(encoding="utf-8-sig"))
        begin, finish, _ = recording_scope(metadata)
        devices, broker, observations, width = read_recording(path, begin, finish)
        if not metadata.get("recording_id") or metadata["recording_id"] != broker[0]["run_id"]:
            raise ValueError("Normal windows must match the recording ID in metadata")
        if metadata.get("condition") != "normal" or any(row["label"] != "normal" for row in devices + broker):
            raise ValueError("The normal source must contain only confirmed normal labels")
        profiles = {(r["username"], r["client_id"]) for r in devices}
        starts = {window_start(r) for r in broker}
        if not profiles or any({window_start(r) for r in devices if (r["username"], r["client_id"]) == profile}
                               != starts for profile in profiles):
            raise ValueError("Each normal device needs a complete window for every broker window")
        sources.append(dict(path=path, devices=devices, broker=broker, observations=observations,
                            width=width, profiles=profiles))
    sources.sort(key=lambda source: window_start(source["broker"][0]))
    width = sources[0]["width"]
    normal_ids = {s["broker"][0]["run_id"] for s in sources}
    if len(normal_ids) != len(sources) or any(s["width"] != width or s["profiles"] != sources[0]["profiles"] for s in sources):
        raise ValueError("Normal recordings must have distinct IDs, matching devices and window sizes")
    if any(stamp(a["broker"][-1]["window_end_utc"]) > stamp(b["broker"][0]["window_start_utc"])
           for a, b in zip(sources, sources[1:])):
        raise ValueError("Normal recordings must not overlap in time")
    percentages = {"train": 70, "validation": 15, "test": 15}
    whole_sessions = len(sources) > 1
    if whole_sessions:
        count = len(sources)
        train_end = min(count - 2, max(1, count * 70 // 100))
        validation_end = min(count - 1, train_end + max(1, count * 15 // 100))
    else:
        source = sources[0]
        count = len(source["broker"])
        train_end, validation_end = count * 70 // 100, count * 85 // 100
        if not 0 < train_end < validation_end < count:
            raise ValueError("Too few normal windows to create nonempty train, validation and test splits")
        sources = []
        for rows in (source["broker"][:train_end], source["broker"][train_end:validation_end], source["broker"][validation_end:]):
            starts = {window_start(row) for row in rows}
            sources.append({**source, "broker": rows,
                            "devices": [r for r in source["devices"] if window_start(r) in starts]})
        train_end, validation_end = 1, 2
    partitions = [("train", sources[:train_end]), ("validation", sources[train_end:validation_end]),
                  ("test", sources[validation_end:])]
    known_topics, known_clients = defaultdict(set), set()
    for source in partitions[0][1]:
        fitted = fit_reference(source["observations"], {window_start(r) for r in source["broker"]})
        for user, topics in fitted["known_topics"].items():
            known_topics[user].update(topics)
        known_clients.update(fitted["known_client_ids"])
    reference = dict(known_topics={user: sorted(topics) for user, topics in sorted(known_topics.items())},
                     known_client_ids=sorted(known_clients))
    for source in sources:
        source["devices"], source["broker"] = add_novelty(
            source["devices"], source["broker"], source["observations"], reference)

    evaluation_devices, evaluation_broker, evaluations = [], [], []
    seen = set(normal_ids)
    for path in evaluation_paths:
        records = [json.loads(line) for line in (path / "ground-truth.jsonl").read_text(encoding="utf-8-sig").splitlines() if line.strip()]
        scenario, begin, finish, _, _ = scenario_scope(records)
        devices, broker, observations, evaluation_width = read_recording(path, begin, finish)
        run_id = scenario["run_id"]
        if evaluation_width != width or broker[0]["run_id"] != run_id or run_id in seen:
            raise ValueError("Evaluation runs must have distinct IDs separate from normal data, and matching window sizes")
        seen.add(run_id)
        devices, broker = add_novelty(devices, broker, observations, reference)
        evaluation_devices.extend(devices)
        evaluation_broker.extend(broker)
        evaluations.append(dict(run_id=run_id, scenario_type=broker[0]["scenario_type"],
                                window_count=len(broker), source=path.as_posix()))

    def describe(source):
        rows = source["broker"]
        return dict(run_id=rows[0]["run_id"], first_window_utc=rows[0]["window_start_utc"],
                    end_utc=rows[-1]["window_end_utc"], window_count=len(rows), source=source["path"].as_posix(),
                    source_sha256={name: digest(source["path"] / name) for name in
                        ("metadata.json", "events.csv", f"{FEATURE_FOLDER}/features.csv", f"{FEATURE_FOLDER}/broker-features.csv")})

    manifest = {**reference, "window_seconds": width, "evaluation_runs": evaluations,
                "normal_split_unit": "recording" if whole_sessions else "window",
                "normal_split_target_percentages" if whole_sessions else "normal_split_percentages": percentages,
                "normal_partitions": {}}
    if len(evaluations) == 1:
        manifest["evaluation_run_id"] = evaluations[0]["run_id"]
    if not whole_sessions:
        manifest["normal_run_id"] = next(iter(normal_ids))
    for split, selected in partitions:
        manifest["normal_partitions"][split] = dict(
            first_window_utc=selected[0]["broker"][0]["window_start_utc"],
            end_utc=selected[-1]["broker"][-1]["window_end_utc"],
            window_count=sum(len(s["broker"]) for s in selected))
        if whole_sessions:
            manifest["normal_partitions"][split]["runs"] = [describe(s) for s in selected]
    if not whole_sessions:
        manifest["normal_source_sha256"] = describe(sources[0])["source_sha256"]
    manifest["normal_capture_status_available"] = all("capture_status" in s["broker"][0] for s in sources)
    output.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(dir=output.parent) as temporary:
        staged = Path(temporary) / "dataset"
        for split, selected in partitions:
            folder = staged / ("test-normal" if split == "test" else split)
            write_partition(folder, [r for s in selected for r in s["devices"]],
                            [r for s in selected for r in s["broker"]], split)
        write_partition(staged / "test-attack", evaluation_devices, evaluation_broker, "test")
        (staged / "novelty-reference.json").write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
        staged.rename(output)
    return manifest


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--normal", type=Path, nargs="+", required=True, help="One legacy recording or at least three whole normal recording folders")
    parser.add_argument("--evaluation", type=Path, nargs="+", required=True, help="Development scenario folders with window features")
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
