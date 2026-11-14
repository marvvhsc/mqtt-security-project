"""Check all five accounts against a running local broker without changing policy.

Stop other experiments first: this sends test telemetry and ON/OFF commands.
Unique client IDs avoid replacing existing device connections. No credentials
are saved. Test clients demonstrate delivery; they do not run the device simulators.
"""
import argparse
import getpass
import queue
import threading
import uuid

from setup_broker import ACCOUNTS, COMMAND_TOPIC, STATE_TOPIC


class Probe:
    def __init__(self, username, password, port):
        import paho.mqtt.client as mqtt
        self.messages = queue.Queue()
        self.acks = queue.Queue()
        self.subscriptions = queue.Queue()
        self.ready = threading.Event()
        self.reason = None
        self.client = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2,
                                  client_id='permission-' + uuid.uuid4().hex[:12],
                                  protocol=mqtt.MQTTv5, reconnect_on_failure=False)
        self.client.connect_timeout = 5
        self.client.username_pw_set(username, password)

        def connected(client, userdata, flags, reason, properties):
            self.reason = reason
            self.ready.set()

        self.client.on_connect = connected
        self.client.on_publish = lambda c, u, mid, reason, p: self.acks.put((mid, reason))
        self.client.on_subscribe = lambda c, u, mid, reasons, p: self.subscriptions.put((mid, reasons))
        self.client.on_message = lambda c, u, msg: self.messages.put((msg.topic, msg.payload))
        try:
            self.client.connect('127.0.0.1', port, keepalive=30)
            self.client.loop_start()
            if not self.ready.wait(8) or self.reason.is_failure:
                raise RuntimeError(f'{username}: login failed or timed out')
        except BaseException:
            self.close()
            raise

    def publish(self, topic, payload, *, allowed):
        result = self.client.publish(topic, payload, qos=1, retain=False)
        if result.rc:
            raise RuntimeError(f'Publish submission failed: {result.rc}')
        mid, reason = self.acks.get(timeout=8)
        if mid != result.mid or reason.is_failure == allowed:
            raise RuntimeError(f'Unexpected PUBACK for {topic}: {reason}')
        if not allowed and reason.value != 135:
            raise RuntimeError(f'Expected Not authorized for {topic}, got {reason}')

    def subscribe(self, topic, *, allowed):
        rc, expected_mid = self.client.subscribe(topic, qos=1)
        if rc:
            raise RuntimeError(f'Subscription submission failed: {rc}')
        mid, reasons = self.subscriptions.get(timeout=8)
        if mid != expected_mid or len(reasons) != 1 or reasons[0].is_failure == allowed:
            raise RuntimeError(f'Unexpected SUBACK for {topic}: {reasons}')

    def receive(self, topic, payload):
        received = self.messages.get(timeout=8)
        if received != (topic, payload.encode()):
            raise RuntimeError(f'Unexpected delivery: {received!r}')

    def close(self):
        self.client.disconnect()
        self.client.loop_stop()


def verify(port, passwords):
    probes = {}
    checks = []

    def passed(message):
        checks.append(message)
        print('PASS:', message)

    try:
        for user, _, _ in ACCOUNTS:
            probes[user] = Probe(user, passwords[user], port)
        passed('All four devices and controller authenticate')
        plug, controller = probes['smart_plug'], probes['home_controller']
        plug.subscribe(COMMAND_TOPIC, allowed=True)
        controller.subscribe(STATE_TOPIC, allowed=True)
        for user, _, entries in ACCOUNTS[:3]:
            sensor = probes[user]
            sensor.publish(entries[0]['topic'], '25.0', allowed=True)
            sensor.publish(COMMAND_TOPIC, 'ON', allowed=False)
            sensor.subscribe(COMMAND_TOPIC, allowed=False)
            passed(f'{user}: own publish accepted; plug publish/subscription denied')
        try:
            unexpected = plug.messages.get(timeout=.3)
        except queue.Empty:
            pass
        else:
            raise RuntimeError(f'Rejected sensor command was delivered: {unexpected!r}')
        plug.publish('home/livingroom/temp', '25.0', allowed=False)
        controller.publish('home/livingroom/temp', '25.0', allowed=False)
        plug.subscribe('home/livingroom/temp', allowed=False)
        controller.subscribe(COMMAND_TOPIC, allowed=False)
        passed('Plug and controller cannot use unrelated publish/subscription topics')
        for state in ('ON', 'OFF'):
            controller.publish(COMMAND_TOPIC, state, allowed=True)
            plug.receive(COMMAND_TOPIC, state)
            plug.publish(STATE_TOPIC, state, allowed=True)
            controller.receive(STATE_TOPIC, state)
            passed(f'{state}: command delivered to plug test client; state delivered to controller')
        passed('No rejected sensor command reached the plug test client during the observation interval')
        return checks
    finally:
        for probe in probes.values():
            probe.close()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--port', type=int, default=1885)
    args = parser.parse_args()
    if not 1 <= args.port <= 65535:
        parser.error('Invalid port')
    print('Stop other experiments first. This check sends telemetry and plug ON/OFF commands.')
    passwords = {user: getpass.getpass(f'Password for {user}: ') for user, _, _ in ACCOUNTS}
    if not all(passwords.values()):
        parser.exit(1, 'Passwords must not be empty.\n')
    try:
        checks = verify(args.port, passwords)
    except (OSError, RuntimeError, queue.Empty, ImportError, AttributeError) as exc:
        parser.exit(1, f'FAIL: {exc or "Timed out waiting for MQTT response/delivery"}\n')
    print(f'Permission checks passed ({len(checks)} checks). Policy and passwords were not changed.')


if __name__ == '__main__':
    main()
