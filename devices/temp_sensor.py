import argparse
import random
import time
import paho.mqtt.client as mqtt


def on_connect(client, userdata, flags, rc, properties=None):
    if rc == 0:
        print("[SUCCESS] Connected to MQTT Broker successfully!")
    else:
        print(f"[ERROR] Failed to connect, return code: {rc}")


def on_publish(client, userdata, mid, reason_code=None, properties=None):
    pass  # Keeps terminal output clean


def main():
    # Make settings configurable via command-line arguments (with easy defaults)
    parser = argparse.ArgumentParser(description="Simulated MQTT v5 Smart Home Temperature Sensor")
    parser.add_argument("--host", default="127.0.0.1", help="Broker host")
    parser.add_argument("--port", type=int, default=1884, help="Broker port")
    parser.add_argument("--username", default="temp_sensor", help="MQTT username")
    parser.add_argument("--password", required=True, help="MQTT password for temp_sensor")
    parser.add_argument("--client_id", default="temp_sensor_01", help="Client ID")
    parser.add_argument("--topic", default="home/livingroom/temp", help="Topic to publish to")
    parser.add_argument("--interval", type=int, default=5, help="Publish interval in seconds")

    args = parser.parse_args()

    # Initialize client for MQTT v5 (supports paho-mqtt v2.x and v1.x)
    try:
        client = mqtt.Client(
            mqtt.CallbackAPIVersion.VERSION2,
            client_id=args.client_id,
            protocol=mqtt.MQTTv5,
        )
    except AttributeError:
        # Fallback for older paho-mqtt versions
        client = mqtt.Client(
            client_id=args.client_id,
            protocol=mqtt.MQTTv5,
        )

    # Set callbacks and credentials
    client.on_connect = on_connect
    client.on_publish = on_publish
    client.username_pw_set(args.username, args.password)

    print(f"Connecting to {args.host}:{args.port} as '{args.client_id}'...")
    client.connect(args.host, args.port, keepalive=60)
    client.loop_start()

    # Base temperature
    current_temp = 25.0

    try:
        while True:
            # Add slight realistic drift to the temperature (+/- 0.3 °C)
            current_temp += random.uniform(-0.3, 0.3)
            current_temp = round(max(20.0, min(30.0, current_temp)), 1)

            payload = str(current_temp)

            # Publish with QoS 1 as required by ACL
            client.publish(args.topic, payload=payload, qos=1)
            print(f"[PUBLISHED] Sent {payload}°C to topic: {args.topic}")

            time.sleep(args.interval)

    except KeyboardInterrupt:
        print("\nStopping temperature sensor...")
    finally:
        client.loop_stop()
        client.disconnect()
        print("Disconnected cleanly.")


if __name__ == "__main__":
    main()