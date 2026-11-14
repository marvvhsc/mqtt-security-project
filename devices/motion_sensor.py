import argparse
import math
import random
import threading
import time

import paho.mqtt.client as mqtt

from shutdown import shutdown_event


def on_connect(client, userdata, flags, reason_code, properties=None):
    if reason_code == 0:
        userdata.set()
        print("[SUCCESS] Connected to MQTT broker.", flush=True)
    else:
        userdata.clear()
        print(f"[ERROR] Connection rejected: {reason_code}", flush=True)


def on_disconnect(client, userdata, *args):
    userdata.clear()
    print("[DISCONNECTED] Event publishing paused until connected.", flush=True)


def on_publish(client, userdata, mid, reason_code=None, properties=None):
    if reason_code is None:
        print(f"[ACK] Event {mid} acknowledged; check broker log for reason code.", flush=True)
    elif reason_code.is_failure:
        print(f"[REJECTED] Event {mid}: {reason_code}", flush=True)
    else:
        print(f"[ACCEPTED] Event {mid}: {reason_code}", flush=True)


def main():
    parser = argparse.ArgumentParser(description="Event-driven MQTT v5 motion sensor with quiet periods")
    parser.add_argument("--host", default="127.0.0.1", help="Broker host")
    parser.add_argument("--port", type=int, default=1885, help="Broker port")
    parser.add_argument("--username", default="motion_sensor", help="MQTT username")
    parser.add_argument("--password", required=True, help="MQTT password for the selected username")
    parser.add_argument("--client_id", default="motion_sensor_01", help="Client ID")
    parser.add_argument("--topic", default="home/hallway/motion", help="Publish topic")
    parser.add_argument("--min-quiet", type=float, default=15.0, help="Minimum quiet interval (seconds)")
    parser.add_argument("--max-quiet", type=float, default=30.0, help="Maximum quiet interval (seconds)")
    args, stopping = shutdown_event(parser)

    if args.min_quiet <= 0 or args.max_quiet < args.min_quiet:
        parser.error("Quiet intervals must be positive, and max-quiet must be >= min-quiet")

    connected = threading.Event()
    if hasattr(mqtt, "CallbackAPIVersion"):
        client = mqtt.Client(
            mqtt.CallbackAPIVersion.VERSION2,
            client_id=args.client_id, protocol=mqtt.MQTTv5, userdata=connected,
        )
    else:
        client = mqtt.Client(
            client_id=args.client_id, protocol=mqtt.MQTTv5, userdata=connected,
        )

    client.on_connect = on_connect
    client.on_disconnect = on_disconnect
    client.on_publish = on_publish
    client.max_queued_messages_set(1)
    client.username_pw_set(args.username, args.password)

    print(f"Connecting to {args.host}:{args.port} as '{args.client_id}'...", flush=True)
    try:
        client.connect(args.host, args.port, keepalive=60)
    except OSError as error:
        parser.exit(1, f"Connection failed: {error}\n")

    client.loop_start()

    try:
        if not connected.wait(timeout=10):
            parser.exit(1, "No successful connection within 10 seconds; check credentials and broker.\n")

        print("[STATUS] Motion sensor online. Entering idle monitoring state...", flush=True)
        while not stopping.is_set():
            # Random quiet period where device stays connected but produces zero messages
            quiet_duration = random.uniform(args.min_quiet, args.max_quiet)
            print(f"[IDLE] Hallway quiet. Sleeping for {quiet_duration:.1f}s...", flush=True)
            
            # Sleep for the quiet duration while monitoring connection
            deadline = time.monotonic() + quiet_duration
            while time.monotonic() < deadline and connected.is_set() and not stopping.is_set():
                stopping.wait(max(0, min(1.0, deadline - time.monotonic())))

            if stopping.is_set() or not connected.is_set():
                continue

            # Motion event triggered
            print("\n[EVENT TRIGGERED] Movement detected in hallway!", flush=True)
            res1 = client.publish(args.topic, payload="detected", qos=1)
            if res1.rc == mqtt.MQTT_ERR_SUCCESS:
                print(f"[QUEUED] 'detected' to {args.topic} (mid {res1.mid})", flush=True)

            # Hold active state for 3-5 seconds (person walking past)
            stopping.wait(random.uniform(3.0, 5.0))

            if stopping.is_set() or not connected.is_set():
                continue

            # Motion cleared
            print("[EVENT CLEARED] Hallway movement stopped.", flush=True)
            res2 = client.publish(args.topic, payload="clear", qos=1)
            if res2.rc == mqtt.MQTT_ERR_SUCCESS:
                print(f"[QUEUED] 'clear' to {args.topic} (mid {res2.mid})\n", flush=True)

    except KeyboardInterrupt:
        print("\nStopping motion sensor...", flush=True)
    finally:
        client.disconnect()
        client.loop_stop()


if __name__ == "__main__":
    main()