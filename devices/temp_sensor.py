import argparse
import random
import threading
import paho.mqtt.client as mqtt

from shutdown import shutdown_event


def on_connect(client, userdata, flags, rc, properties=None):
    if rc == 0:
        userdata.set()
        print("[SUCCESS] Connected to MQTT Broker successfully!")
    else:
        userdata.clear()
        print(f"[ERROR] Failed to connect, return code: {rc}")


def on_disconnect(client, userdata, *args):
    userdata.clear()
    print("[DISCONNECTED] Publishing paused until connected.", flush=True)


def on_publish(client, userdata, mid, reason_code=None, properties=None):
    # Older Paho versions do not expose the MQTT v5 PUBACK reason here.
    if reason_code is None:
        print(f"[ACK] Message {mid} acknowledged; check broker log for reason code.", flush=True)
    elif reason_code.is_failure:
        print(f"[REJECTED] Message {mid}: {reason_code}", flush=True)
    else:
        print(f"[ACCEPTED] Message {mid}: {reason_code}", flush=True)


def main():
    # Make settings configurable via command-line arguments (with easy defaults)
    parser = argparse.ArgumentParser(description="Simulated MQTT v5 Smart Home Temperature Sensor")
    parser.add_argument("--host", default="127.0.0.1", help="Broker host")
    parser.add_argument("--port", type=int, default=1885, help="Broker port")
    parser.add_argument("--username", default="test_sensor", help="MQTT username")
    parser.add_argument("--password", required=True, help="MQTT password for the selected username")
    parser.add_argument("--client_id", default="temp_sensor_01", help="Client ID")
    parser.add_argument("--topic", default="home/livingroom/temp", help="Topic to publish to")
    parser.add_argument("--interval", type=int, default=5, help="Publish interval in seconds")

    args, stopping = shutdown_event(parser)
    if args.interval <= 0:
        parser.error("--interval must be greater than zero")

    connected = threading.Event()

    # Initialize client for MQTT v5 (supports paho-mqtt v2.x and v1.x)
    try:
        client = mqtt.Client(
            mqtt.CallbackAPIVersion.VERSION2,
            client_id=args.client_id,
            protocol=mqtt.MQTTv5,
            userdata=connected,
        )
    except AttributeError:
        # Fallback for older paho-mqtt versions
        client = mqtt.Client(
            client_id=args.client_id,
            protocol=mqtt.MQTTv5,
            userdata=connected,
        )

    # Set callbacks and credentials
    client.on_connect = on_connect
    client.on_disconnect = on_disconnect
    client.on_publish = on_publish
    # Bound pending QoS 1 messages even if disconnection races with publish().
    client.max_queued_messages_set(1)
    client.username_pw_set(args.username, args.password)

    print(f"Connecting to {args.host}:{args.port} as '{args.client_id}'...")
    client.connect(args.host, args.port, keepalive=60)
    client.loop_start()

    # Base temperature
    current_temp = 25.0

    try:
        if not connected.wait(timeout=10):
            parser.exit(1, "No successful connection within 10 seconds; check credentials and broker.\n")
        while not stopping.is_set():
            # Do not generate readings while offline; loop_start handles reconnects.
            if not connected.wait(timeout=1):
                continue
            # Add slight realistic drift to the temperature (+/- 0.3 °C)
            current_temp += random.uniform(-0.3, 0.3)
            current_temp = round(max(20.0, min(30.0, current_temp)), 1)

            payload = str(current_temp)

            result = client.publish(args.topic, payload=payload, qos=1)
            if result.rc == mqtt.MQTT_ERR_SUCCESS:
                print(f"[QUEUED] {payload}°C to {args.topic} (message {result.mid})", flush=True)
            else:
                print(f"[ERROR] Publish returned: {mqtt.error_string(result.rc)}", flush=True)

            stopping.wait(args.interval)

    except KeyboardInterrupt:
        print("\nStopping temperature sensor...")
    finally:
        client.disconnect()
        client.loop_stop()
        print("Disconnected cleanly.")


if __name__ == "__main__":
    main()
