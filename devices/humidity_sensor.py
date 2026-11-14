import argparse
import math
import random
import threading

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
    print("[DISCONNECTED] Publishing paused until connected.", flush=True)


def on_publish(client, userdata, mid, reason_code=None, properties=None):
    # Paho 2 supplies the MQTT v5 PUBACK reason; Paho 1 omits it.
    if reason_code is None:
        print(f"[ACK] Message {mid} acknowledged; check broker log for reason code.", flush=True)
    elif reason_code.is_failure:
        print(f"[REJECTED] Message {mid}: {reason_code}", flush=True)
    else:
        print(f"[ACCEPTED] Message {mid}: {reason_code}", flush=True)


def main():
    parser = argparse.ArgumentParser(description="Persistent MQTT v5 humidity sensor")
    parser.add_argument("--host", default="127.0.0.1", help="Broker host")
    parser.add_argument("--port", type=int, default=1885, help="Broker port")
    parser.add_argument("--username", default="humidity_sensor", help="MQTT username")
    parser.add_argument("--password", required=True, help="MQTT password for the selected username")
    parser.add_argument("--client_id", default="humidity_sensor_01", help="Client ID")
    parser.add_argument("--topic", default="home/livingroom/humidity", help="Publish topic")
    parser.add_argument("--interval", type=float, default=7, help="Seconds between readings")
    args, stopping = shutdown_event(parser)
    if not math.isfinite(args.interval) or args.interval <= 0:
        parser.error("--interval must be a finite number greater than zero")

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
    client.username_pw_set(args.username, args.password)

    print(f"Connecting to {args.host}:{args.port} as '{args.client_id}'...", flush=True)
    try:
        client.connect(args.host, args.port, keepalive=60)
    except OSError as error:
        parser.exit(1, f"Connection failed: {error}\n")
    client.loop_start()
    humidity = 55.0
    try:
        if not connected.wait(timeout=10):
            parser.exit(1, "No successful connection within 10 seconds; check credentials and broker.\n")
        while not stopping.is_set():
            # Wait during disconnection; the network loop handles reconnects.
            if not connected.wait(timeout=1):
                continue
            humidity = round(max(30.0, min(70.0, humidity + random.uniform(-0.5, 0.5))), 1)
            payload = f"{humidity:.1f}"
            result = client.publish(args.topic, payload=payload, qos=1)
            if result.rc == mqtt.MQTT_ERR_SUCCESS:
                print(f"[QUEUED] {payload}% humidity to {args.topic} (message {result.mid})", flush=True)
            else:
                print(f"[ERROR] Publish returned: {mqtt.error_string(result.rc)}", flush=True)
            stopping.wait(args.interval)
    except KeyboardInterrupt:
        print("\nStopping humidity sensor...", flush=True)
    finally:
        client.disconnect()
        client.loop_stop()


if __name__ == "__main__":
    main()
