"""Bounded local normal/elevated/normal traffic with separate JSONL ground truth."""

import argparse
from datetime import datetime, timezone
import getpass
import json
import math
from pathlib import Path
import random
import threading
import time
import uuid

def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", type=int, default=1885)
    parser.add_argument("--username", default="test_sensor")
    parser.add_argument("--client-id", default="temp_sensor_01")
    parser.add_argument("--topic", default="home/livingroom/temp")
    parser.add_argument("--normal-seconds", type=float, default=20)
    parser.add_argument("--elevated-seconds", type=float, default=10)
    parser.add_argument("--normal-rate", type=float, default=0.2, help="Messages per second")
    parser.add_argument("--elevated-rate", type=float, default=2, help="Messages per second; maximum 20")
    parser.add_argument("--max-messages", type=int, default=500)
    parser.add_argument("--seed", type=int, default=7)
    parser.add_argument("--output", type=Path, help="New JSONL file; existing files are never overwritten")
    parser.add_argument("--dry-run", action="store_true", help="Print plan without connecting or writing files")
    args = parser.parse_args()
    values = (args.normal_seconds, args.elevated_seconds, args.normal_rate, args.elevated_rate)
    if any(not math.isfinite(value) or value <= 0 for value in values):
        parser.error("Durations and rates must be finite and greater than zero")
    if max(args.normal_rate, args.elevated_rate) > 20 or args.elevated_rate <= args.normal_rate:
        parser.error("Rates must be at most 20/s, with elevated rate greater than normal rate")
    if 2 * args.normal_seconds + args.elevated_seconds > 600:
        parser.error("Total duration must not exceed 600 seconds")
    if not 1 <= args.max_messages <= 10000 or not 1 <= args.port <= 65535:
        parser.error("Invalid port or message cap (1–10000)")
    phases = [("normal_before", args.normal_seconds, args.normal_rate),
              ("elevated", args.elevated_seconds, args.elevated_rate),
              ("normal_after", args.normal_seconds, args.normal_rate)]
    planned = sum(math.ceil(duration * rate) for _, duration, rate in phases)
    if planned > args.max_messages:
        parser.error(f"Plan needs up to {planned} messages, exceeding --max-messages")
    print(f"Local broker 127.0.0.1:{args.port}; up to {planned} messages: {phases}", flush=True)
    if args.dry_run:
        return
    import paho.mqtt.client as mqtt

    if not hasattr(mqtt, "CallbackAPIVersion"):
        parser.error("This runner requires paho-mqtt 2.x for broker acknowledgement reasons")

    run_id = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ") + "-" + uuid.uuid4().hex[:8]
    output = args.output or Path("broker/data/scenarios") / f"{run_id}.jsonl"
    password = getpass.getpass(f"Password for {args.username}: ")
    connected = threading.Event()
    connection_answered = threading.Event()
    # Used by callbacks and main thread: keep complete audit records together.
    audit_lock = threading.Lock()
    counts = {"attempted": 0, "queued": 0, "accepted": 0, "rejected": 0}
    rng = random.Random(args.seed)
    output.parent.mkdir(parents=True, exist_ok=True)
    with output.open("x", encoding="utf-8") as audit:
        def record(event, **fields):
            with audit_lock:
                audit.write(json.dumps(dict(run_id=run_id, timestamp_utc=datetime.now(timezone.utc).isoformat(),
                                           event=event, **fields)) + "\n")
                audit.flush()

        def on_connect(client, userdata, flags, reason, properties):
            if reason == 0:
                connected.set()
            else:
                connected.clear()
            record("connect", reason=str(reason))
            connection_answered.set()

        def on_disconnect(client, userdata, flags, reason, properties):
            connected.clear()
            record("disconnect", reason=str(reason))

        def on_publish(client, userdata, mid, reason, properties):
            outcome = "rejected" if reason.is_failure else "accepted"
            with audit_lock:
                counts[outcome] += 1
            record("puback", mid=mid, outcome=outcome, reason=str(reason))

        client = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2,
                             client_id=args.client_id, protocol=mqtt.MQTTv5)
        client.on_connect, client.on_disconnect, client.on_publish = on_connect, on_disconnect, on_publish
        client.max_queued_messages_set(1)
        client.username_pw_set(args.username, password)
        record("run_start", host="127.0.0.1", port=args.port, username=args.username,
               client_id=args.client_id, topic=args.topic, qos=1, seed=args.seed,
               phases=phases, max_messages=args.max_messages)
        status = "completed"
        loop_started = False
        try:
            client.connect("127.0.0.1", args.port, keepalive=60)
            client.loop_start()
            loop_started = True
            if not connection_answered.wait(10) or not connected.is_set():
                raise RuntimeError("Connection not accepted; check broker and credentials")
            temperature = 25.0
            for phase, duration, rate in phases:
                record("phase_start", phase=phase, intended_label="abnormal" if phase == "elevated" else "normal",
                       duration_seconds=duration, rate_per_second=rate)
                print(f"[PHASE] {phase}: {duration:g}s at {rate:g} messages/s", flush=True)
                deadline = time.monotonic() + duration
                while time.monotonic() < deadline:
                    if not connected.is_set():
                        raise RuntimeError("Disconnected; scenario aborted to avoid buffered traffic")
                    if counts["attempted"] >= args.max_messages:
                        raise RuntimeError("Message cap reached")
                    started = time.monotonic()
                    temperature = round(max(20, min(30, temperature + rng.uniform(-0.3, 0.3))), 1)
                    payload = f"{temperature:.1f}"
                    counts["attempted"] += 1
                    result = client.publish(args.topic, payload, qos=1)
                    record("publish_attempt", phase=phase, mid=result.mid, payload=payload, result_code=int(result.rc))
                    if result.rc != mqtt.MQTT_ERR_SUCCESS:
                        raise RuntimeError(f"Publish failed: {mqtt.error_string(result.rc)}")
                    counts["queued"] += 1
                    # One outstanding publish; delayed ACKs reduce actual rate, never trigger catch-up bursts.
                    result.wait_for_publish(timeout=5)
                    if not result.is_published():
                        raise RuntimeError("PUBACK timeout")
                    if counts["rejected"]:
                        raise RuntimeError("Broker rejected a publish")
                    time.sleep(max(0, min(deadline, started + 1 / rate) - time.monotonic()))
                record("phase_end", phase=phase)
        except KeyboardInterrupt:
            status = "interrupted"
        except (OSError, RuntimeError, ValueError) as error:
            status = "aborted"
            record("error", message=str(error))
            print(f"[ERROR] {error}", flush=True)
        finally:
            client.disconnect()
            if loop_started:
                client.loop_stop()
            record("run_end", status=status, **counts)
        print(f"{status}: {counts}\nGround truth: {output}", flush=True)
        if status != "completed":
            raise SystemExit(1)


if __name__ == "__main__":
    main()
