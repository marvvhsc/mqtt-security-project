"""Build five-second per-session feature rows from collector events.

Use the full collector CSV so pre-run connections and broker restarts are known.
Idle sessions produce zero-activity windows within their observed lifetime.
Use recording metadata to select devices and dates, or scenario JSONL to add labels.
Pass --split-output to also write per-device CSVs and a broker-wide CSV.

Example (run from the project root):
  python broker/scripts/build_feature.py --events broker/data/events.csv --output broker/data/features.csv
"""

import argparse
import csv
from datetime import datetime, timezone
import hashlib
import json
import math
from pathlib import Path
import re
from tempfile import NamedTemporaryFile

from package_experiment import stamp


FIELDS = [
    "run_id", "session_id", "client_id", "username",
    "window_start_utc", "window_end_utc", "window_seconds",
    "publish_count", "publish_rate", "publish_denied_count",
    "unique_topic_count", "payload_bytes_total", "payload_size_mean",
    "payload_size_max", "connect_count", "disconnect_count",
    "label", "scenario_type", "split",
]
BROKER_FIELDS = [field for field in FIELDS if field not in {"session_id", "client_id", "username"}]


def phase_intervals(records, begin, finish):
    paired = {"phase_start": {}, "phase_end": {}}
    for record in records:
        kind = record.get("event")
        if kind not in paired:
            continue
        name = record["phase"]
        if not isinstance(name, str) or not name or name in paired[kind]:
            raise ValueError("Phase names must be nonempty and unique within starts/ends")
        paired[kind][name] = record
    starts, ends = paired["phase_start"], paired["phase_end"]
    if not starts or starts.keys() != ends.keys():
        raise ValueError("Each phase must have exactly one start and end")
    phases = []
    for name, record in starts.items():
        first = stamp(record["timestamp_utc"]).timestamp()
        last = stamp(ends[name]["timestamp_utc"]).timestamp()
        if not begin <= first < last <= finish:
            raise ValueError("Phase intervals must be positive and contained within the run")
        label = record["intended_label"]
        if label not in {"normal", "abnormal"}:
            raise ValueError("Phase labels must be normal or abnormal")
        phases.append((first, last, label))
    phases.sort()
    if any(left[1] > right[0] for left, right in zip(phases, phases[1:])):
        raise ValueError("Phase intervals must not overlap")
    return phases


def session_history(events):
    groups, closed, active = {}, {}, {}
    observations = sorted(((float(e["timestamp"]), e) for e in events), key=lambda item: item[0])
    for timestamp, event in observations:
        if not math.isfinite(timestamp) or timestamp < 0:
            raise ValueError("Event timestamps must be finite and nonnegative")
        kind = event["event_type"]
        if kind in {"broker_start", "broker_stop"}:
            closed.update({key: timestamp for key in active.values()})
            active.clear()
            continue
        if kind in {"publish_received", "publish_denied"}:
            if not str(event["payload_size"]).isdecimal():
                raise ValueError("Payload size must be a nonnegative integer")
        if (kind not in {"connect", "disconnect", "publish_received", "publish_denied"}
                or not event["session_id"] or event["topic"].startswith("$CONTROL/")):
            continue
        client = event["client_id"]
        key = (event["session_id"], client, event["username"])
        if kind == "connect" and client in active:
            closed[active[client]] = timestamp
        groups.setdefault(key, []).append((timestamp, event))
        if kind == "disconnect":
            closed[key] = timestamp
            if active.get(client) == key:
                del active[client]
        else:
            active[client] = key
    return groups, closed


def scenario_scope(records):
    starts = [r for r in records if r.get("event") == "run_start"]
    ends = [r for r in records if r.get("event") == "run_end"]
    if len(starts) != 1 or len(ends) != 1 or ends[0].get("status") != "completed":
        raise ValueError("Expected exactly one completed scenario run")
    start, end = starts[0], ends[0]
    run_id = start.get("run_id", "")
    if not run_id or any(r.get("run_id") != run_id for r in records):
        raise ValueError("Ground truth contains mixed or missing run IDs")
    begin, finish = stamp(start["timestamp_utc"]), stamp(end["timestamp_utc"])
    if finish < begin:
        raise ValueError("Run end precedes start")

    phases = phase_intervals(records, begin.timestamp(), finish.timestamp())
    scenario_type = start.get("scenario_type") or (
        "elevated_rate" if any(r.get("phase") == "elevated" for r in records)
        else "unspecified")
    return start, begin.timestamp(), finish.timestamp(), phases, scenario_type


def recording_scope(metadata):
    if not isinstance(metadata, dict):
        raise ValueError("Recording metadata must be a JSON object")
    devices = metadata.get("devices")
    if not isinstance(devices, list) or not devices or any(
            not isinstance(device, str) or not device for device in devices):
        raise ValueError("Recording metadata must list the recorded device IDs")
    if any(not isinstance(metadata.get(key), str) for key in ("start_utc", "end_utc")):
        raise ValueError("Recording metadata must contain start_utc and end_utc timestamps")
    begin = stamp(metadata["start_utc"]).timestamp()
    finish = stamp(metadata["end_utc"]).timestamp()
    if finish <= begin:
        raise ValueError("Recording end must follow its start")
    return begin, finish, set(devices)


def shared_publish_gaps(groups, devices, begin, finish, gap_seconds):
    times = sorted({timestamp for (_, client, _), entries in groups.items() if client in devices
                    for timestamp, event in entries if begin <= timestamp < finish
                    and event["event_type"] == "publish_received"})
    # Keep the last observed log second before each gap.
    return [(before + 1, after) for before, after in zip(times, times[1:])
            if after - before >= gap_seconds]


def window_metrics(events, window_seconds):
    publishes = [event for event in events if event["event_type"] == "publish_received"]
    sizes = [int(event["payload_size"]) for event in publishes]
    count = len(publishes)
    total = sum(sizes)
    return {
        "publish_count": count,
        "publish_rate": count / window_seconds,
        "publish_denied_count": sum(e["event_type"] == "publish_denied" for e in events),
        "unique_topic_count": len({e["topic"] for e in publishes}),
        "payload_bytes_total": total,
        "payload_size_mean": total / count if count else 0.0,
        "payload_size_max": max(sizes, default=0),
        "connect_count": sum(e["event_type"] == "connect" for e in events),
        "disconnect_count": sum(e["event_type"] == "disconnect" for e in events),
    }


def window_columns(run_id, scenario_type, start, window_seconds, label):
    return {
        "run_id": run_id,
        "window_start_utc": datetime.fromtimestamp(start, timezone.utc).isoformat(),
        "window_end_utc": datetime.fromtimestamp(start + window_seconds, timezone.utc).isoformat(),
        "window_seconds": window_seconds,
        "label": label,
        "scenario_type": scenario_type,
        "split": "unassigned",
    }


def phase_label(phases, start, end):
    if not phases:
        return "unlabeled"
    return next((label for begin, finish, label in phases if begin <= start and end <= finish), "boundary")


def build_feature_tables(events, records=None, window_seconds=5, *, metadata=None,
                         exclude_gaps_seconds=None, include_broker=False):
    if type(window_seconds) is not int or window_seconds <= 0:
        raise ValueError("Window seconds must be a positive integer")
    if records is not None and metadata is not None:
        raise ValueError("Choose either ground truth or recording metadata")
    if exclude_gaps_seconds is not None and (metadata is None or exclude_gaps_seconds < 2):
        raise ValueError("Gap exclusion needs recording metadata and a cutoff of at least 2 seconds")

    begin = finish = target = devices = None
    run_id, scenario_type, phases = "", "unspecified", ()
    if records is not None:
        start, begin, finish, phases, scenario_type = scenario_scope(records)
        run_id = start["run_id"]
        target = (start["client_id"], start["username"])
    elif metadata is not None:
        begin, finish, devices = recording_scope(metadata)
        run_id = metadata.get("recording_id", "")
        if metadata.get("condition") == "normal":
            scenario_type = "normal_onboarding"
            phases = [(begin, finish, "normal")]

    # Match package_experiment.py: include the whole first and last log second.
    lower, upper = (int(begin), int(finish)) if begin is not None else (-math.inf, math.inf)
    groups, closed = session_history(events)
    gaps = shared_publish_gaps(groups, devices, begin, finish, exclude_gaps_seconds) \
        if exclude_gaps_seconds is not None else ()

    rows = []
    broker_windows = {}
    for key, session_events in sorted(groups.items()):
        session_id, client_id, username = key
        if devices is not None and client_id not in devices:
            continue
        windows = {}
        for timestamp, event in session_events:
            if lower <= timestamp <= upper:
                window_start = int(timestamp // window_seconds) * window_seconds
                windows.setdefault(window_start, []).append(event)
        first = int(max(lower, session_events[0][0]) // window_seconds) * window_seconds
        if finish is None:
            last = closed.get(key, session_events[-1][0])
        else:
            last = min(finish, closed.get(key, finish))
        stop = math.ceil(last / window_seconds) * window_seconds
        # Preserve explicit disconnects even at an exact window boundary.
        if windows:
            stop = max(stop, max(windows) + window_seconds)
        for window_start in range(first, stop, window_seconds):
            window_end = window_start + window_seconds
            if devices is not None and (window_start < begin or window_end > finish or any(
                    window_start < end and window_end > start for start, end in gaps)):
                continue
            current = windows.get(window_start, [])
            label = "unlabeled"
            if target is None or target == (client_id, username):
                label = phase_label(phases, window_start, window_end)
            rows.append({
                **window_columns(run_id, scenario_type, window_start, window_seconds, label),
                "session_id": session_id, "client_id": client_id, "username": username,
                **window_metrics(current, window_seconds),
            })
            if include_broker:
                broker_windows.setdefault(window_start, []).extend(current)
    broker_rows = []
    for start, current in sorted(broker_windows.items()):
        label = phase_label(phases, start, start + window_seconds)
        broker_rows.append({
            **window_columns(run_id, scenario_type, start, window_seconds, label),
            **window_metrics(current, window_seconds),
        })
    return rows, broker_rows


def build_features(events, records=None, window_seconds=5, *, metadata=None, exclude_gaps_seconds=None):
    rows, _ = build_feature_tables(events, records, window_seconds, metadata=metadata,
                                   exclude_gaps_seconds=exclude_gaps_seconds)
    return rows


def device_filename(client_id):
    reserved = re.fullmatch(r"con|prn|aux|nul|com[0-9]|lpt[0-9]", client_id)
    if re.fullmatch(r"[a-z0-9_-]{1,80}", client_id) and not reserved:
        return f"{client_id}.csv"
    return f"device~{hashlib.sha256(client_id.encode('utf-8')).hexdigest()}.csv"


def csv_outputs(output, rows, broker_rows):
    outputs = [(output, FIELDS, rows)]
    if broker_rows:
        devices = {}
        for row in rows:
            devices.setdefault(row["client_id"], []).append(row)
        folder = output.parent.resolve()
        outputs.append((folder / "broker-features.csv", BROKER_FIELDS, broker_rows))
        outputs.extend((folder / "per-device" / device_filename(client), FIELDS, device_rows)
                       for client, device_rows in sorted(devices.items()))
    return outputs


def write_outputs(outputs, inputs):
    # Use the same destinations for containment checks, alias checks and writes.
    folder = outputs[0][0].parent.resolve()
    destinations = [(path.resolve(), fields, rows) for path, fields, rows in outputs]
    if any(not path.is_relative_to(folder) for path, _, _ in destinations[1:]):
        raise ValueError("Split output must stay within the output directory")
    used_paths = {path.resolve() for path in inputs}
    used_files = {(info.st_dev, info.st_ino) for info in (path.stat() for path in inputs)}
    for destination, _, _ in destinations:
        if destination in used_paths:
            raise ValueError(f"Output must be different from each input and other output: {destination}")
        used_paths.add(destination)
        if destination.exists():
            if not destination.is_file():
                raise ValueError(f"Output must be a file: {destination}")
            info = destination.stat()
            identity = (info.st_dev, info.st_ino)
            if identity in used_files:
                raise ValueError(f"Output aliases an input or another output: {destination}")
            used_files.add(identity)

    staged = []
    try:
        for destination, fields, rows in destinations:
            destination.parent.mkdir(parents=True, exist_ok=True)
            with NamedTemporaryFile(mode="w", encoding="utf-8", newline="", delete=False,
                                    dir=destination.parent) as target:
                staged.append((Path(target.name), destination))
                writer = csv.DictWriter(target, fieldnames=fields)
                writer.writeheader()
                writer.writerows(rows)
        for temporary, destination in staged:
            temporary.replace(destination)
    finally:
        for temporary, _ in staged:
            temporary.unlink(missing_ok=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--events", required=True, type=Path)
    scope = parser.add_mutually_exclusive_group()
    scope.add_argument("--ground-truth", type=Path, help="Scenario JSONL for phase labels")
    scope.add_argument("--metadata", type=Path, help="Recording JSON for the time range and device IDs")
    parser.add_argument("--exclude-gaps-seconds", type=int,
                        help="With metadata, omit gaps this long between publishes from all selected devices")
    parser.add_argument("--output", required=True, type=Path)
    parser.add_argument("--split-output", action="store_true",
                        help="Also write per-device/ and broker-features.csv next to the combined output")
    parser.add_argument("--window-seconds", type=int, default=5)
    args = parser.parse_args()
    try:
        inputs = [path for path in (args.events, args.ground_truth, args.metadata) if path is not None]
        with args.events.open(encoding="utf-8-sig", newline="") as source:
            reader = csv.DictReader(source)
            required = {"timestamp", "event_type", "client_id", "username",
                        "session_id", "topic", "payload_size"}
            if not reader.fieldnames or not required.issubset(reader.fieldnames):
                raise ValueError("Events must use the enriched collector schema; regenerate the CSV")
            events = list(reader)
        records = None
        metadata = None
        if args.ground_truth:
            records = [json.loads(line) for line in args.ground_truth.read_text(
                encoding="utf-8-sig").splitlines() if line.strip()]
        if args.metadata:
            metadata = json.loads(args.metadata.read_text(encoding="utf-8-sig"))
            if metadata is None:
                raise ValueError("Recording metadata must be a JSON object")
        rows, broker_rows = build_feature_tables(
            events, records, args.window_seconds, metadata=metadata,
            exclude_gaps_seconds=args.exclude_gaps_seconds, include_broker=args.split_output)
        if not rows:
            raise ValueError("No usable session events found for this run")
        outputs = csv_outputs(args.output, rows, broker_rows)
        write_outputs(outputs, inputs)
    except (OSError, ValueError, KeyError, TypeError) as exc:
        parser.exit(1, f"Error: {exc}\n")
    for path, _, exported_rows in outputs:
        print(f"Wrote {len(exported_rows)} feature windows to {path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
