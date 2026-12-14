"""Compare whole-account blocking with command-only restriction on a temporary broker.

Uses synthetic response requests and the existing real smart-plug simulator.
No detector is invoked, no usual broker database is read, and no credentials
are written into reports. An explicit run creates a new experiment directory.
"""
import argparse
from contextlib import contextmanager, ExitStack
from datetime import datetime, timezone
import csv
import json
import math
import os
from pathlib import Path
import queue
import secrets
from types import SimpleNamespace
import socket
import subprocess
import sys
import tempfile
import threading
import time
import uuid

import setup_broker as setup
from verify_permissions import Probe

SCRIPTS = Path(__file__).resolve().parent
ROOT = SCRIPTS.parents[1]


def require(condition, message):
    if not condition:
        raise RuntimeError(message)


def drain(messages):
    result = []
    while True:
        try:
            result.append(messages.get_nowait())
        except queue.Empty:
            return result


def wait_payload(probe, topic, payload, timeout=5):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        try:
            value = probe.messages.get(timeout=max(.01, deadline-time.monotonic()))
        except queue.Empty:
            break
        if value == (topic, payload.encode()):
            return
    raise RuntimeError(f'Expected MQTT delivery not observed: {topic} / {payload}')


@contextmanager
def isolated_broker(installation, output):
    """Fresh database, random passwords and a separate loopback port."""
    for name in ('mosquitto.exe', 'mosquitto_ctrl.exe', 'mosquitto_pub.exe', 'mosquitto_dynamic_security.dll'):
        require((installation/name).is_file(), f'Missing Mosquitto file: {installation/name}')
    with tempfile.TemporaryDirectory(prefix='mqtt-capability-study-') as directory:
        root = Path(directory)
        state = root/'dynamic-security.json'
        admin_password = secrets.token_urlsafe(24)
        passwords = {user: secrets.token_urlsafe(24) for user, _, _ in setup.ACCOUNTS}
        result = subprocess.run([str(installation/'mosquitto_ctrl.exe'), 'dynsec', 'init',
                                 str(state), 'admin', admin_password], capture_output=True, text=True, timeout=15)
        require(result.returncode == 0 and state.is_file(), 'Temporary account initialization failed')
        with socket.socket() as reservation:
            reservation.bind(('127.0.0.1', 0))
            port = reservation.getsockname()[1]
        config = root/'mosquitto.conf'
        config.write_text(f'listener {port} 127.0.0.1\nallow_anonymous false\n'
                          f'plugin {(installation/"mosquitto_dynamic_security.dll").as_posix()}\n'
                          f'plugin_opt_config_file {state.as_posix()}\nlog_type all\n', encoding='utf-8')
        with (output/'broker.log').open('w', encoding='utf-8') as log, (output/'plug.log').open('w', encoding='utf-8') as plug_log:
            broker = subprocess.Popen([str(installation/'mosquitto.exe'), '-c', str(config)],
                                      stdout=log, stderr=subprocess.STDOUT)
            try:
                deadline = time.monotonic() + 8
                while True:
                    try:
                        with socket.create_connection(('127.0.0.1', port), timeout=.2):
                            break
                    except OSError:
                        require(broker.poll() is None and time.monotonic() < deadline,
                                'Temporary broker did not start')
                        time.sleep(.1)
                api = setup.AdminAPI(port, admin_password)
                try:
                    for command, fields in setup.provisioning_plan(api):
                        if command == 'createClient':
                            fields = dict(fields, password=passwords[fields['username']])
                        api.request(command, **fields)
                    require(not setup.provisioning_plan(api), 'Temporary provisioning verification failed')
                finally:
                    api.close()
                yield SimpleNamespace(port=port, installation=installation, passwords=passwords,
                                      admin_password=admin_password, plug_log=plug_log, output=output)
            finally:
                broker.terminate()
                broker.wait(timeout=8)


def response(lab, strategy, restore=False):
    if strategy == 'whole_account':
        arguments = [str(SCRIPTS/'enforce.py'), '--action', 'enable' if restore else 'disable',
                     '--username', 'home_controller', '--allow-user', 'home_controller',
                     '--ctrl', str(lab.installation/'mosquitto_ctrl.exe')]
    else:
        arguments = [str(SCRIPTS/'restrict_capability.py'), '--action', 'restore' if restore else 'restrict',
                     '--username', 'home_controller', '--capability', 'plug_commands']
    environment = os.environ.copy()
    environment['MOSQUITTO_ADMIN_PASSWORD'] = lab.admin_password
    result = subprocess.run([sys.executable, '-B', *arguments, '--port', str(lab.port),
                             '--audit', str(lab.output/'audit.jsonl')],
                            capture_output=True, text=True, env=environment, timeout=30)
    # Never include command arguments containing generated passwords in reports.
    require(result.returncode == 0, 'Response command failed; inspect experiment audit and broker log')


def blocked_attempt(lab, strategy):
    result = subprocess.run([str(lab.installation/'mosquitto_pub.exe'), '-h', '127.0.0.1',
                            '-p', str(lab.port), '-V', 'mqttv5', '-u', 'home_controller',
                            '-P', lab.passwords['home_controller'], '-t', setup.COMMAND_TOPIC,
                            '-m', 'OFF', '-q', '1', '-d'], capture_output=True, text=True, timeout=10)
    output = result.stdout + result.stderr
    expected = 'CONNACK (135)' if strategy == 'whole_account' else 'PUBACK (Mid: 1, RC:135)'
    require(expected in output, f'Expected explicit MQTT rejection was not observed: {expected}')


def compare_case(lab, strategy, repeat, attempts, observation_seconds):
    """Same denied commands and useful status function under both strategies."""
    with ExitStack() as stack:
        def probe(user, password=None):
            item = Probe(user, password or lab.passwords[user], lab.port)
            stack.callback(item.close)
            return item

        controller = probe('home_controller')
        controller.subscribe(setup.STATE_TOPIC, allowed=True)
        command_witness = probe('admin', lab.admin_password)
        command_witness.subscribe(setup.COMMAND_TOPIC, allowed=True)
        state_witness = probe('admin', lab.admin_password)
        state_witness.subscribe(setup.STATE_TOPIC, allowed=True)
        sensor_witness = probe('admin', lab.admin_password)
        sensors = {}
        innocent_disconnects = []
        for user, _, entries in setup.ACCOUNTS[:3]:
            sensors[user] = probe(user)
            sensors[user].client.on_disconnect = (
                lambda c, u, flags, reason, props, name=user: innocent_disconnects.append(name))
            sensor_witness.subscribe(entries[0]['topic'], allowed=True)
        disconnected = threading.Event()
        controller.client.on_disconnect = lambda c, u, flags, reason, props: disconnected.set()
        plug = subprocess.Popen([sys.executable, '-B', str(ROOT/'devices/smart_plug.py'),
                                 '--port', str(lab.port), '--password', lab.passwords['smart_plug'],
                                 '--client_id', 'study-plug-'+uuid.uuid4().hex[:10], '--heartbeat', '.2'],
                                stdout=lab.plug_log, stderr=subprocess.STDOUT)

        def stop_plug():
            plug.terminate()
            plug.wait(timeout=8)

        stack.callback(stop_plug)
        wait_payload(controller, setup.STATE_TOPIC, 'OFF')
        controller.publish(setup.COMMAND_TOPIC, 'ON', allowed=True)
        wait_payload(command_witness, setup.COMMAND_TOPIC, 'ON')
        wait_payload(controller, setup.STATE_TOPIC, 'ON')
        drain(command_witness.messages)
        started = time.perf_counter()
        try:
            response(lab, strategy)
            administration_seconds = time.perf_counter() - started
            # Mosquitto 2.1.2 also kicks the target on add/removeClientRole.
            # Selective restriction preserves permission to reconnect and read,
            # not an uninterrupted original TCP connection.
            require(disconnected.wait(5), 'Expected target disconnection was not observed')
            active_controller = controller
            status_access_seconds = None
            if strategy == 'command_only':
                active_controller = probe('home_controller')
                active_controller.subscribe(setup.STATE_TOPIC, allowed=True)
                wait_payload(active_controller, setup.STATE_TOPIC, 'ON')
                status_access_seconds = time.perf_counter() - started
                active_controller.publish(setup.COMMAND_TOPIC, 'OFF', allowed=False)
            for _ in range(attempts):
                blocked_attempt(lab, strategy)
            # Check innocent traffic with the same sensor connections.
            delivered_sensors = 0
            for user, _, entries in setup.ACCOUNTS[:3]:
                payload = f'{repeat}-{strategy}-{user}'
                sensors[user].publish(entries[0]['topic'], payload, allowed=True)
                wait_payload(sensor_witness, entries[0]['topic'], payload)
                delivered_sensors += 1
            # Equal-length observation after all attempts; discard earlier queued
            # heartbeats so pre-restriction deliveries cannot inflate availability.
            drain(active_controller.messages)
            drain(state_witness.messages)
            observations = []
            deadline = time.monotonic() + observation_seconds
            while time.monotonic() < deadline:
                try:
                    observations.append(active_controller.messages.get(timeout=max(.001, deadline-time.monotonic())))
                except queue.Empty:
                    break
            reference = drain(state_witness.messages)
            reached_plug = drain(command_witness.messages)
            require(not reached_plug, 'A restricted command reached a broker subscriber')
            require(reference and all(v == (setup.STATE_TOPIC, b'ON') for v in reference),
                    'Independent observer did not see the unchanged plug state')
            require(all(v == (setup.STATE_TOPIC, b'ON') for v in observations), 'Unexpected target status')
            require(bool(observations) == (strategy == 'command_only'), 'Unexpected status availability')
            require(not innocent_disconnects and plug.poll() is None, 'An innocent device stopped')
        finally:
            response(lab, strategy, restore=True)
        recovered = probe('home_controller')
        recovered.subscribe(setup.STATE_TOPIC, allowed=True)
        recovered.publish(setup.COMMAND_TOPIC, 'OFF', allowed=True)
        wait_payload(command_witness, setup.COMMAND_TOPIC, 'OFF')
        wait_payload(recovered, setup.STATE_TOPIC, 'OFF')
        return dict(repeat=repeat, strategy=strategy, blocked_attempts=attempts,
                    command_deliveries_while_restricted=len(reached_plug),
                    target_status_messages=len(observations), reference_status_messages=len(reference),
                    target_disconnected=disconnected.is_set(), innocent_sensor_deliveries=delivered_sensors,
                    status_access_reconnected=strategy == 'command_only',
                    status_access_recovery_seconds=round(status_access_seconds, 6) if status_access_seconds is not None else None,
                    administration_seconds=round(administration_seconds, 6),
                    observation_seconds=observation_seconds, recovery_verified=True)


def run_study(installation, output, repeats=3, attempts=5, observation_seconds=2):
    require(1 <= repeats <= 20 and 1 <= attempts <= 20, 'Repeats and attempts must be between 1 and 20')
    require(math.isfinite(observation_seconds) and .5 <= observation_seconds <= 30,
            'Observation seconds must be between 0.5 and 30')
    output.mkdir(parents=True, exist_ok=False)
    marker = output/'INCOMPLETE.txt'
    marker.write_text('Experiment incomplete; do not report as a successful comparison.\n', encoding='utf-8')
    rows = []
    with isolated_broker(installation, output) as lab:
        for repeat in range(1, repeats+1):
            order = ('whole_account', 'command_only') if repeat % 2 else ('command_only', 'whole_account')
            for strategy in order:
                row = compare_case(lab, strategy, repeat, attempts, observation_seconds)
                rows.append(row)
                (output/'results.json').write_text(json.dumps(dict(
                    experiment='explicit_response_comparison', detector_invoked=False,
                    scope='home_controller sending OFF to plug/set; preserve plug/state reception',
                    trials=rows), indent=2)+'\n', encoding='utf-8')
                print(f"PASS: {strategy}, repeat {repeat}: {attempts}/{attempts} attempts blocked; "
                      f"{row['target_status_messages']} status messages; recovery verified", flush=True)
    with (output/'results.csv').open('w', newline='', encoding='utf-8') as target:
        writer = csv.DictWriter(target, fieldnames=list(rows[0]))
        writer.writeheader()
        writer.writerows(rows)
    summary = ['# Command restriction comparison', '',
               'Synthetic response requests; real MQTT broker and existing plug simulator. No detector was invoked.', '',
               '| Strategy | Trials | Blocked attempts | Commands delivered while restricted | Target status messages | Innocent sensor deliveries |',
               '|---|---:|---:|---:|---:|---:|']
    for strategy in ('whole_account', 'command_only'):
        selected = [r for r in rows if r['strategy'] == strategy]
        summary.append(f"| {strategy} | {len(selected)} | {sum(r['blocked_attempts'] for r in selected)} | "
                       f"{sum(r['command_deliveries_while_restricted'] for r in selected)} | "
                       f"{sum(r['target_status_messages'] for r in selected)} | "
                       f"{sum(r['innocent_sensor_deliveries'] for r in selected)} |")
    summary += ['', 'Both methods must prevent these command attempts; only command-only restriction preserves target status access.',
                'Administration time includes Python/CLI startup and role checks. It is not attack-to-containment latency.',
                'Mosquitto 2.1.2 disconnects the target on role changes too. Command-only restriction allows a fresh connection and status subscription.',
                'Status access recovery time measures response invocation to the first status after an explicit test-client reconnect, not a production auto-reconnect loop.',
                'Counts come from bounded observation intervals, not a throughput or reliability guarantee.',
                'This does not measure detector accuracy, false alarms, confidentiality loss, or other attack types.',
                'Preserved status access is still available to whoever holds the controller credentials.',
                'Recovery was explicitly requested and tested; credentials were not repaired or rotated.',
                'Temporary account database/passwords were deleted when the broker stopped.']
    (output/'summary.md').write_text('\n'.join(summary)+'\n', encoding='utf-8')
    marker.unlink()
    print(f'Completed. Report: {output / "summary.md"}', flush=True)
    return rows


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--mosquitto-dir', type=Path, default=Path(os.environ.get('MOSQUITTO_DIR', 'C:/Program Files/mosquitto')))
    parser.add_argument('--output', type=Path)
    parser.add_argument('--repeats', type=int, default=3)
    parser.add_argument('--attempts', type=int, default=5)
    parser.add_argument('--observation-seconds', type=float, default=2)
    args = parser.parse_args()
    output = args.output or ROOT/'.local/capability-study'/(
        datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%SZ')+'-'+uuid.uuid4().hex[:8])
    try:
        run_study(args.mosquitto_dir, output, args.repeats, args.attempts, args.observation_seconds)
        return 0
    except (OSError, ValueError, RuntimeError, KeyError, queue.Empty, ImportError, subprocess.TimeoutExpired) as exc:
        print(f'FAIL: {exc or "MQTT response timed out"}', file=sys.stderr)
        print(f'Inspect incomplete output if created: {output}', file=sys.stderr)
        return 1


if __name__ == '__main__':
    raise SystemExit(main())
