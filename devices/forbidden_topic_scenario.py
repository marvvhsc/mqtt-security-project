"""Bounded local normal/forbidden-topic/normal scenario with separate JSONL ground truth."""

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
    parser.add_argument("--port", type=int, default=1885, help="Broker port")
    parser.add_argument("--username", default="test_sensor", help="MQTT username")
    parser.add_argument("--client-id", default="temp_sensor_01", help="Client ID")
    parser.add_argument("--normal-topic", default="home/livingroom/temp", help="Authorized topic for this device")
    parser.add_argument("--forbidden-topic", default="home/livingroom/plug/set", help="Unauthorized topic to probe")
    parser.add_argument("--normal-seconds", type=float, default=15.0, help="Duration of normal phases")
    parser.add_argument("--attack-seconds", type=float, default=10.0, help="Duration of forbidden topic phase")
    parser.add_argument("--normal-rate", type=float, default=0.5, help="Messages per second for normal phases")
    parser.add_argument("--attack-rate", type=float, default=1.0, help="Messages per second for attack phase")
    parser.add_argument("--max-messages", type=int, default=500, help="Maximum allowed messages for scenario")
    parser.add_argument("--seed", type=int, default=7, help="Random seed for temperature drift")
    parser.add_argument("--output", type=Path, help="Explicit JSONL ground truth output path")
    parser.add_argument("--dry-run", action="store_true", help="Print scenario plan and exit")
    args = parser.parse_args()

    values = (args.normal_seconds, args.attack_seconds, args.normal_rate, args.attack_rate)
    if any(not math.isfinite(val) or val <= 0 for val in values):
        parser.error("Durations and rates must be finite numbers greater than zero")

    phases = [
        ("normal_before", args.normal_seconds, args.normal_rate, args.normal_topic, "normal"),
        ("forbidden_attempt", args.attack_seconds, args.attack_rate, args.forbidden_topic, "abnormal"),
        ("normal_after", args.normal_seconds, args.normal_rate, args.normal_topic, "normal"),
    ]

    planned = sum(math.ceil(dur * rate) for _, dur, rate, _, _ in phases)
    if planned > args.max_messages:
        parser.error(f"Plan needs up to {planned} messages, exceeding --max-messages ({args.max_messages})")

    print(f"[SCENARIO PLAN] Target Broker: 127.0.0.1:{args.port}", flush=True)
    print(f"Authorized topic: {args.normal_topic} | Forbidden topic: {args.forbidden_topic}", flush=True)
    print(f"Total planned messages: ~{planned}", flush=True)
    for name, dur, rate, top, label in phases:
        print(f"  - Phase '{name}' ({dur}s @ {rate}/s) -> Topic: '{top}' [Label: {label}]", flush=True)

    if args.dry_run:
        print("[DRY RUN COMPLETE] Plan verified successfully.")
        return

    import paho.mqtt.client as mqtt

    if not hasattr(mqtt, "CallbackAPIVersion"):
        parser.error("This runner requires paho-mqtt 2.x for broker acknowledgement reasons")

    run_id = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ") + "-" + uuid.uuid4().hex[:8]
    output = args.output or Path("broker/data/scenarios") / f"{run_id}.jsonl"
    password = getpass.getpass(f"Password for {args.username}: ")

    connected = threading.Event()
    connection_answered = threading.Event()
    audit_lock = threading.Lock()
    counts = {"attempted": 0, "queued": 0, "accepted": 0, "rejected": 0}
    rng = random.Random(args.seed)

    output.parent.mkdir(parents=True, exist_ok=True)
    with output.open("x", encoding="utf-8") as audit:
        def record(event, **fields):
            with audit_lock:
                audit.write(
                    json.dumps(
                        dict(
                            run_id=run_id,
                            timestamp_utc=datetime.now(timezone.utc).isoformat(),
                            event=event,
                            **fields,
                        )
                    )
                    + "\n"
                )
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
            if reason.is_failure:
                print(f"[REJECTED AS EXPECTED] Message {mid} blocked by broker ACL: {reason}", flush=True)
            else:
                print(f"[ACCEPTED] Message {mid} acknowledged: {reason}", flush=True)

        client = mqtt.Client(
            mqtt.CallbackAPIVersion.VERSION2,
            client_id=args.client_id,
            protocol=mqtt.MQTTv5,
        )
        client.on_connect = on_connect
        client.on_disconnect = on_disconnect
        client.on_publish = on_publish
        client.max_queued_messages_set(1)
        client.username_pw_set(args.username, password)

        record(
            "run_start",
            host="127.0.0.1",
            port=args.port,
            username=args.username,
            client_id=args.client_id,
            normal_topic=args.normal_topic,
            forbidden_topic=args.forbidden_topic,
            qos=1,
            seed=args.seed,
            phases=[[p[0], p[1], p[2], p[3], p[4]] for p in phases],
            max_messages=args.max_messages,
        )

        status = "completed"
        loop_started = False
        try:
            client.connect("127.0.0.1", args.port, keepalive=60)
            client.loop_start()
            loop_started = True

            if not connection_answered.wait(10) or not connected.is_set():
                raise RuntimeError("Connection rejected; check credentials and broker status")

            temperature = 25.0
            for phase, duration, rate, topic, label in phases:
                record(
                    "phase_start",
                    phase=phase,
                    intended_label=label,
                    duration_seconds=duration,
                    rate_per_second=rate,
                    topic=topic,
                )
                print(f"\n>>> [STARTING PHASE] {phase.upper()} ({duration}s @ {rate}/s) on '{topic}'", flush=True)
                deadline = time.monotonic() + duration

                while time.monotonic() < deadline:
                    if not connected.is_set():
                        raise RuntimeError("Disconnected; scenario aborted")
                    if counts["attempted"] >= args.max_messages:
                        raise RuntimeError("Message cap reached")

                    started = time.monotonic()

                    # Payload: realistic temperature for normal topic, actuation command for forbidden topic
                    if topic == args.normal_topic:
                        temperature = round(max(20.0, min(30.0, temperature + rng.uniform(-0.3, 0.3))), 1)
                        payload = f"{temperature:.1f}"
                    else:
                        payload = "ON"  # Attacker attempting to turn on smart plug

                    counts["attempted"] += 1
                    result = client.publish(topic, payload, qos=1)
                    record("publish_attempt", phase=phase, mid=result.mid, topic=topic, payload=payload, result_code=int(result.rc))

                    if result.rc != mqtt.MQTT_ERR_SUCCESS:
                        raise RuntimeError(f"Local publish queue failed: {mqtt.error_string(result.rc)}")

                    counts["queued"] += 1
                    result.wait_for_publish(timeout=5)

                    time.sleep(max(0.0, min(deadline, started + 1.0 / rate) - time.monotonic()))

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

        print(f"\n[RUN FINISHED] Status: {status} | Final Stats: {counts}", flush=True)
        print(f"Ground truth written to: {output}", flush=True)

        if status != "completed":
            raise SystemExit(1)


if __name__ == "__main__":
    main()