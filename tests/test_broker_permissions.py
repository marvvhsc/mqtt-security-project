"""Policy planning checks; optional isolated Mosquitto integration test.

Live test: py -B -m unittest discover -s tests -p test_broker_permissions.py -v
Set MQTT_RUN_INTEGRATION=1 to include the temporary-broker test.
"""
import os
from contextlib import ExitStack
from pathlib import Path
import secrets
import socket
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

SCRIPTS = Path(__file__).resolve().parents[1] / 'broker/scripts'
sys.path.insert(0, str(SCRIPTS))
import setup_broker as setup
from verify_permissions import Probe, verify


class PolicyPlanningTests(unittest.TestCase):
    def test_existing_accounts_are_unchanged(self):
        for user, role, entries in setup.ACCOUNTS:
            with self.subTest(user=user):
                client = {'client': {'roles': [{'rolename': role}]}}
                role_data = {'role': {'acls': list(reversed(entries))}}
                self.assertEqual(setup.plan_account(user, role, entries, client, role_data), [])

    def test_conflicting_role_and_account_are_rejected(self):
        for client, role in [
            ({'client': {'roles': [{'rolename': 'broad_access'}]}}, None),
            ({'client': {'disabled': True}}, None),
            (None, {'role': {'acls': [setup.acl('publishClientSend', '#')]}}),
        ]:
            with self.subTest(client=client, role=role), self.assertRaises(RuntimeError):
                setup.plan_account(*setup.ACCOUNTS[0], client, role)

    def test_permissive_subscription_default_stops_setup(self):
        class API:
            def request(self, command):
                return {'acls': [dict(acltype='publishClientSend', allow=False),
                                 dict(acltype='subscribe', allow=True)]}
        with self.assertRaisesRegex(RuntimeError, 'subscribe'):
            setup.provisioning_plan(API())


@unittest.skipUnless(os.environ.get('MQTT_RUN_INTEGRATION') == '1', 'Opt-in temporary broker test')
class LivePermissionsTests(unittest.TestCase):
    def test_provisioning_delivery_and_real_actuator(self):
        installation = Path(os.environ.get('MOSQUITTO_DIR', 'C:/Program Files/mosquitto'))
        with tempfile.TemporaryDirectory(prefix='mqtt-permissions-') as directory:
            root = Path(directory)
            state = root / 'dynamic-security.json'
            admin_password = secrets.token_urlsafe(24)
            passwords = {user: secrets.token_urlsafe(24) for user, _, _ in setup.ACCOUNTS}
            subprocess.run([str(installation/'mosquitto_ctrl.exe'), 'dynsec', 'init',
                            str(state), 'admin', admin_password], check=True, capture_output=True)
            with socket.socket() as reservation:
                reservation.bind(('127.0.0.1', 0))
                port = reservation.getsockname()[1]
            config = root / 'mosquitto.conf'
            config.write_text(f'listener {port} 127.0.0.1\nallow_anonymous false\n'
                              f'plugin {(installation/"mosquitto_dynamic_security.dll").as_posix()}\n'
                              f'plugin_opt_config_file {state.as_posix()}\n', encoding='utf-8')
            with (root/'broker.log').open('w') as log:
                broker = subprocess.Popen([str(installation/'mosquitto.exe'), '-c', str(config)],
                                          stdout=log, stderr=subprocess.STDOUT)
                try:
                    deadline = time.monotonic() + 8
                    while True:
                        try:
                            with socket.create_connection(('127.0.0.1', port), timeout=.2):
                                break
                        except OSError:
                            if broker.poll() is not None or time.monotonic() > deadline:
                                self.fail('Temporary broker did not start')
                            time.sleep(.1)
                    answers = [admin_password]
                    for user, _, _ in setup.ACCOUNTS:
                        answers.extend([passwords[user], passwords[user]])
                    with patch.object(setup.getpass, 'getpass', side_effect=answers):
                        setup.provision(type('Args', (), {'port': port, 'dry_run': False})())
                    # Repeat provisioning must preserve credentials and require no device passwords.
                    with patch.object(setup.getpass, 'getpass', side_effect=[admin_password]):
                        setup.provision(type('Args', (), {'port': port, 'dry_run': False})())
                    self.assertGreaterEqual(len(verify(port, passwords)), 7)
                    controller = Probe('home_controller', passwords['home_controller'], port)
                    actuator = None
                    try:
                        controller.subscribe(setup.STATE_TOPIC, allowed=True)
                        actuator = subprocess.Popen([
                            sys.executable, '-B', str(SCRIPTS.parents[1]/'devices/smart_plug.py'),
                            '--port', str(port), '--password', passwords['smart_plug'],
                            '--client_id', 'permission-real-plug'], stdout=log, stderr=subprocess.STDOUT)
                        controller.receive(setup.STATE_TOPIC, 'OFF')
                        for state_value in ('ON', 'OFF'):
                            controller.publish(setup.COMMAND_TOPIC, state_value, allowed=True)
                            controller.receive(setup.STATE_TOPIC, state_value)
                        self.assertIsNone(actuator.poll())

                        # Restrict temperature through the actual enforcement CLI,
                        # retaining the same innocent connections throughout.
                        with ExitStack() as stack:
                            peers = {}
                            for user in ('test_sensor', 'humidity_sensor', 'motion_sensor'):
                                peer = Probe(user, passwords[user], port)
                                stack.callback(peer.close)
                                peers[user] = peer
                            disconnected = threading.Event()
                            peers['test_sensor'].client.on_disconnect = (
                                lambda c, u, flags, reason, props: disconnected.set())
                            innocent_disconnects = []
                            for user in ('humidity_sensor', 'motion_sensor'):
                                peers[user].client.on_disconnect = (
                                    lambda c, u, flags, reason, props, name=user:
                                    innocent_disconnects.append(name))
                            controller.client.on_disconnect = (
                                lambda c, u, flags, reason, props:
                                innocent_disconnects.append('home_controller'))
                            peers['test_sensor'].publish('home/livingroom/temp', '25.0', allowed=True)

                            def enforce(action):
                                environment = os.environ.copy()
                                environment['MOSQUITTO_ADMIN_PASSWORD'] = admin_password
                                result = subprocess.run([
                                    sys.executable, '-B', str(SCRIPTS/'enforce.py'),
                                    '--port', str(port), '--action', action,
                                    '--username', 'test_sensor', '--audit', str(root/'enforcement.jsonl')],
                                    env=environment, capture_output=True, text=True, timeout=20)
                                self.assertEqual(result.returncode, 0,
                                                 'Enforcement command failed; inspect test environment')

                            try:
                                enforce('disable')
                                self.assertTrue(disconnected.wait(5), 'Temperature was not disconnected')
                                rejected = subprocess.run([
                                    str(installation/'mosquitto_pub.exe'), '-h', '127.0.0.1',
                                    '-p', str(port), '-V', 'mqttv5', '-u', 'test_sensor',
                                    '-P', passwords['test_sensor'], '-t', 'home/livingroom/temp',
                                    '-m', 'blocked-test', '-q', '1', '-d'],
                                    capture_output=True, text=True, timeout=10)
                                self.assertNotEqual(rejected.returncode, 0)
                                self.assertIn('CONNACK (135)', rejected.stdout + rejected.stderr)
                                for state_value in ('ON', 'OFF', 'ON'):
                                    peers['humidity_sensor'].publish('home/livingroom/humidity', '55.0', allowed=True)
                                    peers['motion_sensor'].publish('home/hallway/motion', 'motion', allowed=True)
                                    controller.publish(setup.COMMAND_TOPIC, state_value, allowed=True)
                                    controller.receive(setup.STATE_TOPIC, state_value)
                                    self.assertIsNone(actuator.poll(), 'Smart plug stopped during restriction')
                                    time.sleep(.3)
                                self.assertEqual(innocent_disconnects, [],
                                                 'An innocent connection disconnected')
                                print('PASS: Temperature disconnected/reconnect denied; humidity, motion and real plug continued')
                            finally:
                                # Restore even if an assertion fails; all state is temporary.
                                enforce('enable')
                            recovered = Probe('test_sensor', passwords['test_sensor'], port)
                            stack.callback(recovered.close)
                            recovered.publish('home/livingroom/temp', '25.5', allowed=True)
                            peers['humidity_sensor'].publish('home/livingroom/humidity', '55.5', allowed=True)
                            peers['motion_sensor'].publish('home/hallway/motion', 'clear', allowed=True)
                            controller.publish(setup.COMMAND_TOPIC, 'OFF', allowed=True)
                            controller.receive(setup.STATE_TOPIC, 'OFF')
                            self.assertEqual(innocent_disconnects, [])
                            print('PASS: Temperature recovered; all other devices still work')
                            # Remove this observer before normal cleanup disconnects.
                            controller.client.on_disconnect = None
                    finally:
                        controller.close()
                        if actuator is not None:
                            actuator.terminate()
                            actuator.wait(timeout=8)
                finally:
                    broker.terminate()
                    broker.wait(timeout=8)


if __name__ == '__main__':
    unittest.main()
