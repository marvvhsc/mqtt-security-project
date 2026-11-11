"""Build five-second per-session feature rows from collector events.

Use the full collector CSV so pre-run connections and broker restarts are known.
Idle sessions produce zero-activity windows within their observed lifetime.
Use recording metadata to select devices and dates, or scenario JSONL to add labels.
Pass --split-output to also write per-device CSVs and a broker-wide CSV.
Use --device-registry with a recording or scenario to merge sessions by account
and export independent broker windows. The account export lists session_ids as
JSON and the broker export counts the collector's recorded rejections.
These exports include the busiest logged second and compare device publish
attempts with the registry's exact allow_publish topics when provided.
Use --capture-coverage for verified observation intervals and explicit missing windows.

Example (run from the project root):
  python broker/scripts/build_feature.py --events broker/data/events.csv --output broker/data/features.csv
"""

import argparse
from collections import Counter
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
DEVICE_ACCOUNT_FIELDS = ["session_ids" if field == "session_id" else field for field in FIELDS] + [
    "publish_peak_1s", "unexpected_topic_count",
]
FULL_BROKER_FIELDS = BROKER_FIELDS + ["connection_rejected_count", "publish_peak_1s", "tcp_accept_count"]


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


def session_history(events, *, include_control=False):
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
                or not event["session_id"]
                or (not include_control and event["topic"].startswith("$CONTROL/"))):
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


def registry_accounts(registry):
    devices = registry.get("devices") if isinstance(registry, dict) else None
    if not isinstance(devices, list) or not devices:
        raise ValueError("Device registry must contain a nonempty devices list")
    accounts, permissions, client_ids = {}, {}, set()
    for device in devices:
        if not isinstance(device, dict):
            raise ValueError("Each device registry entry must be an object")
        username, client_id = device.get("username"), device.get("client_id")
        if any(not isinstance(value, str) or not value.strip() for value in (username, client_id)):
            raise ValueError("Registry entries need a username and client ID")
        if username in accounts or client_id in client_ids:
            raise ValueError("Registry usernames and client IDs must each be unique")
        if "allow_publish" in device:
            topics = device["allow_publish"]
            if not isinstance(topics, list) or any(
                    not isinstance(topic, str) or not topic or any(char in topic for char in "+#\0")
                    for topic in topics):
                raise ValueError(f"Registry allow_publish must list exact topic names for {username}")
            permissions[username] = set(topics)
        accounts[username] = client_id
        client_ids.add(client_id)
    return accounts, permissions


def window_metrics(events, window_seconds, *, include_peak=False):
    publishes = [event for event in events if event["event_type"] == "publish_received"]
    sizes = [int(event["payload_size"]) for event in publishes]
    count = len(publishes)
    total = sum(sizes)
    metrics = {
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
    if include_peak:
        publishes_by_second = Counter(int(float(event["timestamp"])) for event in publishes)
        metrics["publish_peak_1s"] = max(publishes_by_second.values(), default=0)
    return metrics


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


def full_windows(begin, finish, window_seconds):
    first = math.ceil(begin / window_seconds) * window_seconds
    stop = math.floor(finish / window_seconds) * window_seconds
    return range(first, stop, window_seconds)


def capture_windows(coverage, begin, finish, window_seconds):
    intervals = coverage.get("complete_intervals") if isinstance(coverage, dict) else None
    if not isinstance(intervals, list):
        raise ValueError("Capture coverage must contain a complete_intervals list")
    spans = []
    for interval in intervals:
        if not isinstance(interval, dict) or any(
                not isinstance(interval.get(key), str) for key in ("start_utc", "end_utc")):
            raise ValueError("Capture intervals need start_utc and end_utc timestamps")
        start = stamp(interval["start_utc"]).timestamp()
        end = stamp(interval["end_utc"]).timestamp()
        if end <= start:
            raise ValueError("Capture interval end must follow its start")
        spans.append((start, end))
    merged = []
    for start, end in sorted(spans):
        if merged and start <= merged[-1][1]:
            merged[-1] = (merged[-1][0], max(merged[-1][1], end))
        else:
            merged.append((start, end))
    covered = {start for first, last in merged
               for start in full_windows(max(begin, first), min(finish, last), window_seconds)}
    starts = full_windows(begin, finish, window_seconds)
    if not starts:
        raise ValueError("Capture coverage export needs at least one full window inside the run")
    return {start: start in covered for start in starts}


def capture_metrics(metrics, capture, start):
    if capture is None:
        return metrics
    if capture[start]:
        return {**metrics, "capture_status": "complete"}
    return {**dict.fromkeys(metrics), "capture_status": "missing"}


def broker_event_windows(events, lower, upper, window_seconds, *, starts=None):
    windows = {}
    for event in events:
        timestamp = float(event["timestamp"])
        if lower <= timestamp <= upper:
            start = int(timestamp // window_seconds) * window_seconds
            windows.setdefault(start, []).append(event)
    if starts is None:
        if not windows:
            raise ValueError("No broker events observed in this run")
        first = lower // window_seconds * window_seconds
        last = upper // window_seconds * window_seconds
        starts = range(first, last + window_seconds, window_seconds)
    return {start: windows.get(start, []) for start in starts}


def build_feature_tables(events, records=None, window_seconds=5, *, metadata=None,
                         include_broker=False, registry=None, coverage=None):
    if type(window_seconds) is not int or window_seconds <= 0:
        raise ValueError("Window seconds must be a positive integer")
    if records is not None and metadata is not None:
        raise ValueError("Choose either ground truth or recording metadata")
    if registry is not None and records is None and metadata is None:
        raise ValueError("A device registry needs recording metadata or scenario ground truth")
    if coverage is not None and registry is None:
        raise ValueError("Capture coverage needs a device registry")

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

    capture = capture_windows(coverage, begin, finish, window_seconds) if coverage is not None else None
    allowed_starts = capture
    if allowed_starts is None and devices is not None:
        allowed_starts = full_windows(begin, finish, window_seconds)

    # Match package_experiment.py: include the whole first and last log second.
    lower, upper = (int(begin), int(finish)) if begin is not None else (-math.inf, math.inf)
    groups, closed = session_history(events, include_control=registry is not None)
    accounts, permissions = registry_accounts(registry) if registry is not None else (None, {})
    if accounts is not None and devices is not None and not devices.issubset(accounts.values()):
        raise ValueError("All devices listed in recording metadata must be in the registry")
    if accounts is not None and target is not None and target[1] not in accounts:
        raise ValueError("The scenario account must be in the device registry")

    rows = []
    broker_windows = {}
    account_windows = {}
    for key, session_events in sorted(groups.items()):
        session_id, client, username = key
        client_id = client if accounts is None else accounts.get(username)
        if client_id is None or (devices is not None and client_id not in devices):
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
            if allowed_starts is not None and window_start not in allowed_starts:
                continue
            current = windows.get(window_start, [])
            if accounts is not None:
                sessions = account_windows.setdefault((client_id, username, window_start), {})
                sessions[session_id] = current
                continue
            label = "unlabeled"
            if target is None or target == (client_id, username):
                label = phase_label(phases, window_start, window_start + window_seconds)
            rows.append({
                **window_columns(run_id, scenario_type, window_start, window_seconds, label),
                "session_id": session_id, "client_id": client_id, "username": username,
                **window_metrics(current, window_seconds),
            })
            if include_broker:
                broker_windows.setdefault(window_start, []).extend(current)

    if capture is not None:
        for username, client_id in accounts.items():
            if devices is None or client_id in devices:
                for start in capture:
                    account_windows.setdefault((client_id, username, start), {})

    for (client_id, username, start), sessions in sorted(account_windows.items()):
        label = phase_label(phases, start, start + window_seconds) \
            if target is None or target[1] == username else "unlabeled"
        current = [event for entries in sessions.values() for event in entries]
        # Include control topics in the permission check and keep the telemetry counters scoped.
        traffic = [event for event in current if not event["topic"].startswith("$CONTROL/")]
        attempted_topics = {event["topic"] for event in current if event["topic"]
                            and event["event_type"] in {"publish_received", "publish_denied"}}
        metrics = window_metrics(traffic, window_seconds, include_peak=True)
        metrics["unexpected_topic_count"] = len(attempted_topics - permissions[username]) \
            if username in permissions else None
        rows.append({
            **window_columns(run_id, scenario_type, start, window_seconds, label),
            "session_ids": json.dumps(sorted(sessions)), "client_id": client_id, "username": username,
            **capture_metrics(metrics, capture, start),
        })

    if accounts is not None and include_broker:
        broker_windows = broker_event_windows(events, lower, upper, window_seconds, starts=capture)
    # Older event exports and logs without connection messages cannot establish a zero.
    tcp_accepts_observed = accounts is not None and any(
        event["event_type"] == "tcp_accept" for current in broker_windows.values() for event in current)
    broker_rows = []
    for start, current in sorted(broker_windows.items()):
        if allowed_starts is not None and start not in allowed_starts:
            continue
        label = phase_label(phases, start, start + window_seconds)
        metrics = window_metrics(current, window_seconds, include_peak=accounts is not None)
        if accounts is not None:
            metrics["connection_rejected_count"] = sum(e["event_type"] == "connection_rejected" for e in current)
            metrics["tcp_accept_count"] = sum(e["event_type"] == "tcp_accept" for e in current) \
                if tcp_accepts_observed else None
        broker_rows.append({
            **window_columns(run_id, scenario_type, start, window_seconds, label),
            **capture_metrics(metrics, capture, start),
        })
    return rows, broker_rows


def build_features(events, records=None, window_seconds=5, *, metadata=None):
    rows, _ = build_feature_tables(events, records, window_seconds, metadata=metadata)
    return rows


def device_filename(client_id):
    reserved = re.fullmatch(r"con|prn|aux|nul|com[0-9]|lpt[0-9]", client_id)
    if re.fullmatch(r"[a-z0-9_-]{1,80}", client_id) and not reserved:
        return f"{client_id}.csv"
    return f"device~{hashlib.sha256(client_id.encode('utf-8')).hexdigest()}.csv"


def csv_outputs(output, rows, broker_rows, *, by_account=False, has_coverage=False):
    device_fields = DEVICE_ACCOUNT_FIELDS if by_account else FIELDS
    broker_fields = FULL_BROKER_FIELDS if by_account else BROKER_FIELDS
    if has_coverage:
        device_fields = device_fields + ["capture_status"]
        broker_fields = broker_fields + ["capture_status"]
    outputs = [(output, device_fields, rows)]
    if broker_rows:
        devices = {}
        for row in rows:
            devices.setdefault(row["client_id"], []).append(row)
        folder = output.parent.resolve()
        outputs.append((folder / "broker-features.csv", broker_fields, broker_rows))
        outputs.extend((folder / "per-device" / device_filename(client), device_fields, device_rows)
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


def load_optional_json(path, label):
    if path is None:
        return None
    data = json.loads(path.read_text(encoding="utf-8-sig"))
    if data is None:
        raise ValueError(f"{label} must be a JSON object")
    return data


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--events", required=True, type=Path)
    scope = parser.add_mutually_exclusive_group()
    scope.add_argument("--ground-truth", type=Path, help="Scenario JSONL for phase labels")
    scope.add_argument("--metadata", type=Path, help="Recording JSON for the time range and device IDs")
    parser.add_argument("--device-registry", type=Path,
                        help="Export device account windows and independent broker windows using this registry")
    parser.add_argument("--capture-coverage", type=Path,
                        help="With a device registry, mark windows outside verified capture intervals")
    parser.add_argument("--output", required=True, type=Path)
    parser.add_argument("--split-output", action="store_true",
                        help="Also write per-device/ and broker-features.csv next to the combined output")
    parser.add_argument("--window-seconds", type=int, default=5)
    args = parser.parse_args()
    try:
        inputs = [path for path in (args.events, args.ground_truth, args.metadata,
                                    args.device_registry, args.capture_coverage) if path is not None]
        with args.events.open(encoding="utf-8-sig", newline="") as source:
            reader = csv.DictReader(source)
            required = {"timestamp", "event_type", "client_id", "username",
                        "session_id", "topic", "payload_size"}
            if not reader.fieldnames or not required.issubset(reader.fieldnames):
                raise ValueError("Events must use the enriched collector schema; regenerate the CSV")
            events = list(reader)
        records = None
        if args.ground_truth:
            records = [json.loads(line) for line in args.ground_truth.read_text(
                encoding="utf-8-sig").splitlines() if line.strip()]
        metadata = load_optional_json(args.metadata, "Recording metadata")
        registry = load_optional_json(args.device_registry, "Device registry")
        coverage = load_optional_json(args.capture_coverage, "Capture coverage")
        rows, broker_rows = build_feature_tables(
            events, records, args.window_seconds, metadata=metadata,
            include_broker=args.split_output or registry is not None,
            registry=registry, coverage=coverage)
        if not rows and not broker_rows:
            raise ValueError("No usable session events found for this run")
        outputs = csv_outputs(args.output, rows, broker_rows, by_account=registry is not None,
                              has_coverage=coverage is not None)
        write_outputs(outputs, inputs)
    except (OSError, ValueError, KeyError, TypeError) as exc:
        parser.exit(1, f"Error: {exc}\n")
    for path, _, exported_rows in outputs:
        print(f"Wrote {len(exported_rows)} feature windows to {path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
