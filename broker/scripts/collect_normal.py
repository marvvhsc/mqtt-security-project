"""Record separate normal sessions from the four existing smart-home simulators."""

import argparse
from collections import Counter
import csv
from datetime import datetime, timezone
import json
import math
from pathlib import Path
import queue
import random
import secrets
import socket
import subprocess
import sys
import tempfile
import time

from collect_events import collect
from setup_broker import AdminAPI


ROOT = Path(__file__).resolve().parents[2]
REGISTRY = ROOT / "broker/config/device-registry.json"
HOST = "127.0.0.1"
PLUG_COMMAND = "home/livingroom/plug/set"
PLUG_STATE = "home/livingroom/plug/state"
CONTROLLER = "normal_controller"
CONTROLLER_ID = "normal_controller_01"
DEVICES = {"temp_sensor": "test_sensor", "humidity_sensor": "humidity_sensor",
           "motion_sensor": "motion_sensor", "smart_plug": "smart_plug"}


def plan_session(rng, kind="varied", steady_seconds=600):
    if kind not in {"steady", "varied"}:
        raise ValueError("Expected a steady or varied session")
    if steady_seconds < 120:
        raise ValueError("Steady sessions need at least 120 seconds to observe heartbeats and quiet periods")
    actions = []

    def add(at, action, device, value=None):
        actions.append(dict(at=at, action=action, device=device, value=value))

    defaults = {"temp_sensor": rng.choice((4, 5, 6)), "humidity_sensor": rng.choice((6, 7, 8)),
                "motion_sensor": rng.choice(((15, 30), (24, 40), (10, 20))), "smart_plug": None}
    order = rng.sample(list(defaults), len(defaults))
    add(6, "start", CONTROLLER)
    for device, at in zip(order, (6, 6, rng.randint(6, 10), rng.randint(10, 13))):
        add(at, "start", device, defaults[device])
    finish = steady_seconds if kind == "steady" else rng.randint(180, 240)
    if kind == "varied":
        # Only selected devices change, in different orders and at different times.
        selected = rng.sample(["temp_sensor", "humidity_sensor", "motion_sensor"], rng.randint(1, 3))
        for index, device in enumerate(selected):
            at = rng.randint(40, finish - 65)
            add(at, "stop", device)
            actions[-1]["shutdown"] = "graceful" if index % 2 == 0 else "abrupt"
            value = rng.choice(((2, 4), (24, 40))) if device == "motion_sensor" else rng.randint(10, 16)
            add(at + rng.randint(2, 20), "start", device, value)
    command_count = rng.choice((2, 4, 6)) if kind == "varied" else rng.choice((0, 2))
    for index, at in enumerate(sorted(rng.sample(range(22, finish - 10 - 4 * command_count), command_count))):
        # Keep response deadlines separate even when the random sample is adjacent.
        add(at + 4 * index, "command", "smart_plug", "ON" if index % 2 == 0 else "OFF")
    add(finish, "finish", None)
    return sorted(actions, key=lambda item: item["at"])


def stop(process, graceful=False):
    if process.poll() is None:
        if graceful:
            try:
                process.stdin.close()
                code = process.wait(timeout=3)
                return "graceful" if code == 0 else "failed"
            except (BrokenPipeError, OSError, subprocess.TimeoutExpired):
                pass
        process.terminate()
        try:
            process.wait(timeout=3)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait(timeout=3)
        if process.stdin is not None:
            process.stdin.close()
        return "forced" if graceful else "abrupt"
    return "failed"


def provision(port, password, accounts):
    admin = AdminAPI(port, password)
    try:
        for account, client_id, topics in accounts:
            admin.request("createRole", rolename=account)
            acls = [("publishClientSend", topic) for topic in topics]
            if account == "smart_plug":
                acls += [(kind, PLUG_COMMAND) for kind in ("subscribeLiteral", "publishClientReceive")]
            if account == CONTROLLER:
                acls += [(kind, PLUG_STATE) for kind in ("subscribeLiteral", "publishClientReceive")]
            for kind, topic in acls:
                admin.request("addRoleACL", rolename=account, acltype=kind, topic=topic, allow=True)
            admin.request("createClient", username=account, clientid=client_id, password=password)
            admin.request("addClientRole", username=account, rolename=account)
    finally:
        admin.close()


def launch_broker(installation, config_dir, broker_log, password, errors):
    with socket.socket() as sock:
        sock.bind((HOST, 0))
        port = sock.getsockname()[1]
    state = config_dir / "dynamic-security.json"
    result = subprocess.run([str(installation / "mosquitto_ctrl.exe"), "dynsec", "init",
                             str(state), "admin", password], stdout=errors, stderr=errors, timeout=15)
    if result.returncode or not state.is_file():
        raise RuntimeError("Could not initialize the session broker")
    config = config_dir / "mosquitto.conf"
    config.write_text(f"listener {port} {HOST}\nallow_anonymous false\n"
                      f"plugin {(installation / 'mosquitto_dynamic_security.dll').as_posix()}\n"
                      f"plugin_opt_config_file {state.as_posix()}\n"
                      f"log_dest file {broker_log.as_posix()}\nlog_type all\nconnection_messages true\n",
                      encoding="utf-8")
    broker = subprocess.Popen([str(installation / "mosquitto.exe"), "-c", str(config)],
                              stdout=errors, stderr=errors)
    try:
        deadline = time.monotonic() + 10
        while broker.poll() is None and time.monotonic() < deadline:
            if broker_log.exists() and " running\n" in broker_log.read_text(encoding="utf-8"):
                return broker, port
            time.sleep(0.1)
        raise RuntimeError("Session broker did not start")
    except BaseException:
        stop(broker)
        raise


def start_device(device, value, port, password, errors):
    arguments = []
    if device in {"temp_sensor", "humidity_sensor"}:
        arguments = ["--interval", str(value)]
    elif device == "motion_sensor":
        arguments = ["--min-quiet", str(value[0]), "--max-quiet", str(value[1])]
    return subprocess.Popen([sys.executable, "-B", "-X", "utf8", str(ROOT / f"devices/{device}.py"),
                             "--port", str(port), f"--password={password}", "--stop-on-stdin-close", *arguments],
                            stdin=subprocess.PIPE, stdout=subprocess.DEVNULL, stderr=errors)


def confirm_command(client, value, acknowledgements, states, timeout=3):
    # Discard earlier reports; a broker PUBACK is not an actuator response.
    while True:
        try:
            states.get_nowait()
        except queue.Empty:
            break
    issued = time.monotonic()
    deadline = issued + timeout
    sent = client.publish(PLUG_COMMAND, value, qos=1)
    if sent.rc != 0:
        raise RuntimeError(f"Could not publish smart plug command: {sent.rc}")
    try:
        mid, reason = acknowledgements.get(timeout=max(0, deadline - time.monotonic()))
    except queue.Empty:
        raise RuntimeError("No acknowledgement for smart plug command") from None
    if mid != sent.mid or reason != 0:
        raise RuntimeError(f"Smart plug command {value} was not accepted with a subscriber: {reason}")
    while True:
        try:
            received, timestamp, state = states.get(timeout=max(0, deadline - time.monotonic()))
        except queue.Empty:
            raise RuntimeError(f"No fresh smart plug state report confirming {value}") from None
        if issued <= received <= deadline and state == value:
            return dict(observed_state=state, state_confirmed_utc=timestamp)


def play_session(actions, broker, port, password, errors):
    import paho.mqtt.client as mqtt

    client = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2, client_id=CONTROLLER_ID,
                         protocol=mqtt.MQTTv5, reconnect_on_failure=False)
    client.username_pw_set(CONTROLLER, password)
    acknowledgements = queue.Queue()
    states = queue.Queue()
    ready = queue.Queue()
    client.on_publish = lambda _, __, mid, reason, ___: acknowledgements.put((mid, reason))

    def connected(client, userdata, flags, reason, properties):
        if reason.is_failure:
            ready.put(f"Controller login rejected: {reason}")
        else:
            result, _ = client.subscribe(PLUG_STATE, qos=1)
            if result != 0:
                ready.put(f"Controller could not subscribe to plug state: {result}")

    def subscribed(client, userdata, mid, reasons, properties):
        ready.put("Controller state subscription rejected" if any(r.is_failure for r in reasons) else None)

    def state_received(client, userdata, message):
        if message.topic == PLUG_STATE and not message.retain:
            states.put((time.monotonic(), datetime.now(timezone.utc).isoformat(),
                        message.payload.decode("utf-8", errors="replace")))

    client.on_connect = connected
    client.on_subscribe = subscribed
    client.on_message = state_received
    processes = {}
    audit = []
    origin = last_tick = time.monotonic()
    start = last_wall = datetime.now(timezone.utc)
    try:
        for item in actions:
            while True:
                now, wall = time.monotonic(), datetime.now(timezone.utc)
                wall_delta = (wall - last_wall).total_seconds()
                if now - last_tick > 5 or wall_delta > 5 or wall_delta < -1:
                    raise RuntimeError("Capture was interrupted or the system clock changed")
                last_tick, last_wall = now, wall
                if broker.poll() is not None:
                    raise RuntimeError("The session broker stopped during capture")
                for device, process in processes.items():
                    if process.poll() is not None:
                        raise RuntimeError(f"{device} stopped unexpectedly")
                remaining = origin + item["at"] - now
                if remaining <= 0:
                    break
                time.sleep(min(remaining, 0.5))
            action, device, value = item["action"], item["device"], item["value"]
            details = {}
            if action == "start" and device == CONTROLLER:
                client.connect(HOST, port, keepalive=30)
                client.loop_start()
                try:
                    error = ready.get(timeout=3)
                except queue.Empty:
                    raise RuntimeError("Controller state subscription did not become ready") from None
                if error:
                    raise RuntimeError(error)
            elif action == "start":
                processes[device] = start_device(device, value, port, password, errors)
            elif action == "stop":
                requested = item.get("shutdown", "graceful")
                details["shutdown_observed"] = stop(processes.pop(device), graceful=requested == "graceful")
                if details["shutdown_observed"] != requested:
                    raise RuntimeError(f"{device} did not stop as requested: {details['shutdown_observed']}")
            elif action == "command":
                details = confirm_command(client, value, acknowledgements, states)
            audit.append({**item, "timestamp_utc": wall.isoformat(), **details})
        return start, wall, audit
    finally:
        client.disconnect()
        client.loop_stop()
        for device, process in processes.items():
            method = stop(process, graceful=True)
            audit.append(dict(action="cleanup", device=device, value=None, shutdown="graceful",
                              shutdown_observed=method, timestamp_utc=datetime.now(timezone.utc).isoformat()))
        # Give the broker time to observe the final socket closures before it is stopped.
        time.sleep(0.5)


def verify_recording(events, begin, end, actions):
    expected = Counter(DEVICES.get(item["device"], item["device"])
                       for item in actions if item["action"] == "start")
    with events.open(newline="", encoding="utf-8") as source:
        rows = list(csv.DictReader(source))
    in_run = [row for row in rows if int(begin.timestamp()) <= float(row["timestamp"]) <= end.timestamp()]
    for event in ("connect", "disconnect"):
        actual = Counter(row["username"] for row in in_run if row["event_type"] == event
                         and row["username"] in expected)
        if (event == "connect" and actual != expected or event == "disconnect" and
                any(actual[user] < count - 1 for user, count in expected.items())):
            raise RuntimeError(f"Broker log is missing planned {event} activity")
    if not any(row["event_type"] == "broker_start" and float(row["timestamp"]) <= begin.timestamp()
               for row in rows) or not any(row["event_type"] == "disconnect" and row["username"] in expected
                                           and float(row["timestamp"]) >= int(end.timestamp()) for row in rows):
        raise RuntimeError("Broker log does not span the recording")
    if any(row["event_type"] in {"publish_denied", "connection_rejected"} for row in in_run):
        raise RuntimeError("Broker rejected traffic during a normal session")
    published = {row["username"] for row in in_run if row["event_type"] == "publish_received"}
    required_publishers = set(DEVICES.values())
    if any(item["action"] == "command" for item in actions):
        required_publishers.add(CONTROLLER)
    if required_publishers - published:
        raise RuntimeError("Broker log is missing expected publishes")
    for device, user in DEVICES.items():
        starts = [item for item in actions if item["action"] == "start" and item["device"] == device]
        connections = [row for row in in_run if row["event_type"] == "connect" and row["username"] == user]
        for action, connection in zip(starts, connections):
            session = connection["session_id"]
            connected = float(connection["timestamp"])
            disconnected = min([end.timestamp()] + [float(row["timestamp"]) for row in rows
                if row["event_type"] == "disconnect" and row["username"] == user and row["session_id"] == session])
            times = sorted(float(row["timestamp"]) for row in in_run
                if row["event_type"] == "publish_received" and row["username"] == user
                and row["session_id"] == session and connected <= float(row["timestamp"]) <= disconnected)
            periodic = device in {"temp_sensor", "humidity_sensor"}
            interval = float(action["value"]) if periodic else (
                max(float(action["value"][1]), 5) if device == "motion_sensor" else 45)
            # Broker timestamps have whole-second precision; allow scheduling slack too.
            points = [connected, *times, disconnected]
            if any(right - left > interval + 2 for left, right in zip(points, points[1:])):
                raise RuntimeError(f"{user} has a publishing gap in session {session}")
            if device != "motion_sensor" and (not times or times[0] - connected > 3):
                raise RuntimeError(f"{user} did not publish promptly after connecting")
            if periodic and len(times) > math.ceil((disconnected - connected) / interval) + 2:
                raise RuntimeError(f"{user} published faster than its planned interval in session {session}")
    for item in actions:
        if "shutdown" in item and item.get("shutdown_observed") != item["shutdown"]:
            raise RuntimeError("A planned shutdown failed or lacks its observed outcome")
        if item["action"] == "command" and (
                item.get("observed_state") != item["value"] or not item.get("state_confirmed_utc")):
            raise RuntimeError("Smart plug command lacks an observed matching state report")


def save_recording(folder, actions, installation, accounts, seed, session, kind="varied"):
    folder.mkdir(parents=True)
    print(f"Recording {folder.name} (about {actions[-1]['at']} seconds)", flush=True)
    password = secrets.token_urlsafe(24)
    log = folder / "broker.log"
    with tempfile.TemporaryDirectory(prefix="mqtt-normal-") as config_dir, \
            (folder / "process-errors.log").open("ab") as errors:
        broker, port = launch_broker(installation, Path(config_dir), log, password, errors)
        try:
            provision(port, password, accounts)
            begin, end, audit = play_session(actions, broker, port, password, errors)
        finally:
            stop(broker)

    events = folder / "events.csv"
    collect(log, events)
    verify_recording(events, begin, end, audit)
    interval = dict(start_utc=begin.isoformat(), end_utc=end.isoformat())
    metadata = dict(recording_id=folder.name, condition="normal", **interval,
                    devices=[client_id for account, client_id, _ in accounts if account != CONTROLLER],
                    plan_seed=seed, session_number=session, session_kind=kind, actions=audit)
    metadata_file = folder / "metadata.json"
    coverage_file = folder / "capture-coverage.json"
    metadata_file.write_text(json.dumps(metadata, indent=2) + "\n", encoding="utf-8")
    coverage_file.write_text(json.dumps({"complete_intervals": [interval]}, indent=2) + "\n", encoding="utf-8")
    subprocess.run([sys.executable, "-B", str(ROOT / "broker/scripts/build_feature.py"),
                    "--events", str(events), "--metadata", str(metadata_file),
                    "--device-registry", str(REGISTRY), "--capture-coverage", str(coverage_file),
                    "--output", str(folder / "window-features/features.csv")], check=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--sessions", type=int, default=4, help="Number of independent sessions (default: 4)")
    parser.add_argument("--seed", type=int, help="Repeat the schedule, excluding device and network timing")
    parser.add_argument("--steady-seconds", type=int, default=600,
                        help="Steady-session length, at least 120 seconds (default: 600)")
    parser.add_argument("--output", type=Path, default=ROOT / "broker/data/normal")
    parser.add_argument("--mosquitto-dir", type=Path, default=Path("C:/Program Files/mosquitto"))
    parser.add_argument("--dry-run", action="store_true", help="Print the planned actions without starting anything")
    args = parser.parse_args()
    if args.sessions < 1:
        parser.error("--sessions must be positive")
    if args.steady_seconds < 120:
        parser.error("--steady-seconds must be at least 120")
    seed = args.seed if args.seed is not None else secrets.randbits(32)
    rng = random.Random(seed)
    kinds = ["steady" if index % 2 == 0 else "varied" for index in range(args.sessions)]
    plans = [plan_session(rng, kind, args.steady_seconds) for kind in kinds]
    if args.dry_run:
        print(json.dumps(plans, indent=2))
        return 0

    for name in ("mosquitto.exe", "mosquitto_ctrl.exe", "mosquitto_dynamic_security.dll"):
        if not (args.mosquitto_dir / name).is_file():
            parser.error(f"Missing {name} in {args.mosquitto_dir}")
    registry = json.loads(REGISTRY.read_text(encoding="utf-8-sig"))["devices"]
    accounts = [(row["username"], row["client_id"], row["allow_publish"]) for row in registry
                if row["username"] in DEVICES.values()]
    accounts.append((CONTROLLER, CONTROLLER_ID, [PLUG_COMMAND]))
    batch = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")
    for session, actions in enumerate(plans, 1):
        kind = kinds[session - 1]
        folder = args.output.resolve() / f"normal-{kind}-{batch}-{session:02d}"
        try:
            save_recording(folder, actions, args.mosquitto_dir.resolve(), accounts, seed, session, kind)
        except (KeyboardInterrupt, OSError, RuntimeError, ValueError, subprocess.SubprocessError) as exc:
            print(f"Session incomplete: {folder}\n{exc or 'Interrupted'}", file=sys.stderr)
            return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
