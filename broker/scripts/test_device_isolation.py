"""Local integration test: disabling temperature must not stop humidity.

Starts its own uniquely named MQTT clients; do not run other experiments using
test_sensor during this test. Requires an existing broker/accounts/roles and
paho-mqtt 2.x. Uses enforce.py for administration and restores temperature access
in finally. Successful PUBACKs prove broker acceptance, NOT subscriber delivery.
"""

import argparse
from datetime import datetime, timezone
import getpass
import json
import os
from pathlib import Path
import subprocess
import sys
import threading
import time
import uuid


class Device:
    def __init__(self, mqtt, host, port, username, password, client_id):
        self.mqtt = mqtt
        self.connected = threading.Event()
        self.answered = threading.Event()
        self.disconnected = threading.Event()
        self.reasons = {}
        self.lock = threading.Lock()
        self.connection_reason = None
        self.client = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2,
                                  client_id=client_id, protocol=mqtt.MQTTv5,
                                  reconnect_on_failure=False)
        self.client.connect_timeout = 5
        self.client.username_pw_set(username, password)

        def on_connect(client, userdata, flags, reason, properties):
            self.connection_reason = reason.value
            if reason == 0:
                self.connected.set()
            self.answered.set()

        def on_disconnect(client, userdata, flags, reason, properties):
            self.connected.clear()
            self.disconnected.set()

        def on_publish(client, userdata, mid, reason, properties):
            with self.lock:
                self.reasons[mid] = reason.value

        self.client.on_connect = on_connect
        self.client.on_disconnect = on_disconnect
        self.client.on_publish = on_publish
        try:
            self.client.connect(host, port, keepalive=30)
            self.client.loop_start()
            if not self.answered.wait(8):
                raise RuntimeError(f"No CONNACK for {username}")
        except BaseException:
            self.close()
            raise

    def send(self, topic, payload):
        if not self.connected.is_set():
            raise RuntimeError("Device unexpectedly disconnected")
        result = self.client.publish(topic, payload, qos=1)
        if result.rc != self.mqtt.MQTT_ERR_SUCCESS:
            raise RuntimeError(f"Publish submission failed: {result.rc}")
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline:
            with self.lock:
                reason = self.reasons.pop(result.mid, None)
            if reason is not None:
                if reason >= 128:
                    raise RuntimeError(f"Publish rejected: {reason}")
                return reason
            time.sleep(0.02)
        raise RuntimeError("No PUBACK within five seconds")

    def close(self):
        try:
            self.client.disconnect()
        finally:
            self.client.loop_stop()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--port', type=int, default=1885)
    parser.add_argument('--dry-run', action='store_true')
    args = parser.parse_args()
    if not 1 <= args.port <= 65535:
        parser.error('Invalid port')
    if args.dry_run:
        print('Plan: connect both → baseline → disable test_sensor → verify disconnect/rejected reconnect')
        print('→ verify humidity acceptance over 10 seconds → enable → verify temperature recovery.')
        print('No broker connection, account change or output file created.')
        return 0
    try:
        import paho.mqtt.client as mqtt
        if not hasattr(mqtt, 'CallbackAPIVersion'):
            raise ImportError('paho-mqtt 2.x is required')
    except ImportError as exc:
        print(f'{exc}. Install with: python -m pip install "paho-mqtt>=2,<3"')
        return 1

    root = Path(__file__).resolve().parents[2]
    run_id = datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%SZ') + '-' + uuid.uuid4().hex[:8]
    report_path = root / 'broker/data/isolation' / (run_id + '.json')
    report_path.parent.mkdir(parents=True, exist_ok=True)
    passwords = {
        'admin': getpass.getpass('Admin password: '),
        'test_sensor': getpass.getpass('Temperature account password: '),
        'humidity_sensor': getpass.getpass('Humidity account password: '),
    }
    report = dict(run_id=run_id, port=args.port, status='failed', checks=[],
                  evidence='MQTT connection outcomes and broker PUBACKs; not subscriber delivery')
    clients = []
    restore_needed = False

    def check(name, **details):
        report['checks'].append(dict(name=name, timestamp_utc=datetime.now(timezone.utc).isoformat(), **details))
        print(f'PASS: {name}', flush=True)

    def connect(username, suffix):
        device = Device(mqtt, '127.0.0.1', args.port, username,
                        passwords[username], f'isolation-{run_id}-{suffix}')
        clients.append(device)
        return device

    def administer(action):
        environment = os.environ.copy()
        environment['MOSQUITTO_ADMIN_PASSWORD'] = passwords['admin']
        result = subprocess.run(
            [sys.executable, str(root/'broker/scripts/enforce.py'), '--port', str(args.port),
             '--action', action, '--username', 'test_sensor'],
            env=environment, cwd=root, capture_output=True, text=True, timeout=25)
        if result.returncode:
            raise RuntimeError(f'{action} controller command failed; inspect broker/data/enforcement.jsonl')

    try:
        temp = connect('test_sensor', 'temp')
        humidity = connect('humidity_sensor', 'humidity')
        if not temp.connected.is_set() or not humidity.connected.is_set():
            raise RuntimeError('Both accounts must start enabled with correct passwords')
        temp.send('home/livingroom/temp', '25.0')
        humidity.send('home/livingroom/humidity', '55.0')
        check('Both accounts can publish before restriction')
        # Set before sending: even a lost response may follow an applied change.
        restore_needed = True
        administer('disable')
        if not temp.disconnected.wait(5):
            raise RuntimeError('Existing temperature connection was not disconnected')
        check('Existing temperature connection disconnected')
        probe = connect('test_sensor', 'blocked-probe')
        if probe.connection_reason != 135:
            raise RuntimeError(f'Expected Not authorized (135), got {probe.connection_reason}')
        check('Fresh temperature connection rejected', reason_code=135)
        probe.close()
        accepted = []
        for _ in range(10):
            if temp.connected.is_set() or humidity.disconnected.is_set():
                raise RuntimeError('Isolation state changed unexpectedly')
            accepted.append(humidity.send('home/livingroom/humidity', '55.0'))
            time.sleep(1)
        check('Humidity stayed connected and 10 publishes were accepted while temperature blocked',
              accepted_count=len(accepted), puback_codes=accepted)
        administer('enable')
        recovered = connect('test_sensor', 'recovered')
        if not recovered.connected.is_set():
            raise RuntimeError('Temperature failed to reconnect after enable')
        recovered.send('home/livingroom/temp', '25.5')
        humidity.send('home/livingroom/humidity', '55.5')
        check('Temperature recovered; humidity still accepts publishes')
        report['status'] = 'passed'
    except KeyboardInterrupt:
        report['status'] = 'interrupted'
        print('Interrupted; restoring access.', flush=True)
    except Exception as exc:
        message = str(exc)
        for secret in passwords.values():
            if secret:
                message = message.replace(secret, '[REDACTED]')
        report['error'] = message
        print(f'FAIL: {message}', flush=True)
    finally:
        if restore_needed:
            try:
                administer('enable')
                report['cleanup'] = 'Enable command completed; account intended to remain enabled'
            except Exception:
                report['cleanup'] = 'FAILED: manually re-enable test_sensor before further work'
                report['status'] = 'failed'
                print(report['cleanup'], flush=True)
        for client in clients:
            try:
                client.close()
            except Exception:
                pass
        report['finished_at_utc'] = datetime.now(timezone.utc).isoformat()
        report_path.write_text(json.dumps(report, indent=2), encoding='utf-8')
    print(f"Result: {report['status']}\nReport: {report_path}")
    return 0 if report['status'] == 'passed' else 1


if __name__ == '__main__':
    raise SystemExit(main())
