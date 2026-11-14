import argparse
import threading
import time

import paho.mqtt.client as mqtt

from shutdown import shutdown_event


class SmartPlugState:
    def __init__(self, initial_state="OFF"):
        self.lock = threading.Lock()
        self.state = initial_state

    def set_state(self, new_state):
        with self.lock:
            self.state = new_state
            return self.state

    def get_state(self):
        with self.lock:
            return self.state


def on_connect(client, userdata, flags, reason_code, properties=None):
    plug, connected, command_topic, state_topic = userdata
    if reason_code == 0:
        connected.set()
        print("[SUCCESS] Connected to MQTT broker.", flush=True)

        # 1. Subscribe to command topic to receive control instructions
        client.subscribe(command_topic, qos=1)
        print(f"[SUBSCRIBED] Listening for commands on: {command_topic}", flush=True)

        # 2. Publish initial state confirmation
        initial = plug.get_state()
        res = client.publish(state_topic, payload=initial, qos=1)
        print(f"[STATUS] Initial state reported as '{initial}' (mid {res.mid})", flush=True)
    else:
        connected.clear()
        print(f"[ERROR] Connection rejected: {reason_code}", flush=True)


def on_disconnect(client, userdata, *args):
    _, connected, _, _ = userdata
    connected.clear()
    print("[DISCONNECTED] Actuator offline; waiting for reconnect.", flush=True)


def on_subscribe(client, userdata, mid, reason_codes, properties=None):
    print(f"[ACK] Subscription {mid} confirmed by broker.", flush=True)


def on_publish(client, userdata, mid, reason_code=None, properties=None):
    if reason_code is None:
        print(f"[ACK] State report {mid} acknowledged.", flush=True)
    elif reason_code.is_failure:
        print(f"[REJECTED] State report {mid}: {reason_code}", flush=True)
    else:
        print(f"[ACCEPTED] State report {mid}: {reason_code}", flush=True)


def on_message(client, userdata, msg):
    plug, connected, _, state_topic = userdata
    try:
        command = msg.payload.decode("utf-8").strip().upper()
    except UnicodeDecodeError:
        print("[WARN] Received non-UTF8 command payload; ignoring.", flush=True)
        return

    print(f"\n[COMMAND RECEIVED] Topic: {msg.topic} | Instruction: '{command}'", flush=True)

    if command in ("ON", "OFF"):
        new_state = plug.set_state(command)
        print(f"[RELAY SWITCHED] Smart plug is now {new_state}!", flush=True)

        # Publish the new state back as confirmation
        res = client.publish(state_topic, payload=new_state, qos=1)
        if res.rc == mqtt.MQTT_ERR_SUCCESS:
            print(f"[QUEUED] State update '{new_state}' sent to {state_topic} (mid {res.mid})\n", flush=True)
    else:
        print(f"[WARN] Unknown command '{command}'; state unchanged.\n", flush=True)


def main():
    parser = argparse.ArgumentParser(description="Bidirectional smart plug actuator simulator")
    parser.add_argument("--host", default="127.0.0.1", help="Broker host")
    parser.add_argument("--port", type=int, default=1885, help="Broker port")
    parser.add_argument("--username", default="smart_plug", help="MQTT username")
    parser.add_argument("--password", required=True, help="MQTT password for the selected username")
    parser.add_argument("--client_id", default="smart_plug_01", help="Client ID")
    parser.add_argument("--command-topic", default="home/livingroom/plug/set", help="Topic to receive commands")
    parser.add_argument("--state-topic", default="home/livingroom/plug/state", help="Topic to publish state")
    parser.add_argument("--heartbeat", type=float, default=45.0, help="Heartbeat interval to re-report state (s)")
    args, stopping = shutdown_event(parser)

    plug = SmartPlugState(initial_state="OFF")
    connected = threading.Event()
    userdata = (plug, connected, args.command_topic, args.state_topic)

    if hasattr(mqtt, "CallbackAPIVersion"):
        client = mqtt.Client(
            mqtt.CallbackAPIVersion.VERSION2,
            client_id=args.client_id, protocol=mqtt.MQTTv5, userdata=userdata,
        )
    else:
        client = mqtt.Client(
            client_id=args.client_id, protocol=mqtt.MQTTv5, userdata=userdata,
        )

    client.on_connect = on_connect
    client.on_disconnect = on_disconnect
    client.on_subscribe = on_subscribe
    client.on_publish = on_publish
    client.on_message = on_message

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

        while not stopping.is_set():
            # Sleep for heartbeat duration while checking connection
            deadline = time.monotonic() + args.heartbeat
            while time.monotonic() < deadline and connected.is_set() and not stopping.is_set():
                stopping.wait(max(0, min(1.0, deadline - time.monotonic())))

            if stopping.is_set() or not connected.is_set():
                continue

            # Heartbeat: confirm current state to broker
            current = plug.get_state()
            res = client.publish(args.state_topic, payload=current, qos=1)
            print(f"[HEARTBEAT] Re-confirmed state '{current}' to {args.state_topic} (mid {res.mid})", flush=True)

    except KeyboardInterrupt:
        print("\nStopping smart plug...", flush=True)
    finally:
        client.disconnect()
        client.loop_stop()


if __name__ == "__main__":
    main()