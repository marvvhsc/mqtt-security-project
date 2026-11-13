"""Repeatable local Windows setup: prepare files, then provision a running broker.

Existing passwords are never reset. Run prepare with the broker stopped.
Provision uses the Dynamic Security JSON API and requires paho-mqtt 2.x.
"""
import argparse
import getpass
import json
from pathlib import Path
import queue
import subprocess
import threading
import uuid

def acl(kind, topic):
    return dict(acltype=kind, topic=topic, allow=True)


COMMAND_TOPIC = 'home/livingroom/plug/set'
STATE_TOPIC = 'home/livingroom/plug/state'
ACCOUNTS = [
    ('test_sensor', 'temperature_publisher', [acl('publishClientSend', 'home/livingroom/temp')]),
    ('humidity_sensor', 'humidity_publisher', [acl('publishClientSend', 'home/livingroom/humidity')]),
    ('motion_sensor', 'motion_publisher', [acl('publishClientSend', 'home/hallway/motion')]),
    ('smart_plug', 'smart_plug_actuator', [acl('publishClientSend', STATE_TOPIC),
        acl('subscribeLiteral', COMMAND_TOPIC), acl('publishClientReceive', COMMAND_TOPIC)]),
    ('home_controller', 'plug_controller', [acl('publishClientSend', COMMAND_TOPIC),
        acl('subscribeLiteral', STATE_TOPIC), acl('publishClientReceive', STATE_TOPIC)]),
]


def config_text(root, installation, port):
    return (f'listener {port} 127.0.0.1\nallow_anonymous false\n\n'
            f'plugin {(installation / "mosquitto_dynamic_security.dll").as_posix()}\n'
            f'plugin_opt_config_file {(root / "broker/config/dynamic-security.json").as_posix()}\n\n'
            f'log_dest stdout\nlog_dest file {(root / "broker/logs/dynsec.log").as_posix()}\n'
            'log_type all\nconnection_messages true\n')


def effective(text):
    return [line.strip() for line in text.splitlines()
            if line.strip() and not line.lstrip().startswith('#')]


def prepare(args, root):
    installation = args.mosquitto_dir
    for name in ['mosquitto.exe', 'mosquitto_ctrl.exe', 'mosquitto_dynamic_security.dll']:
        if not (installation / name).is_file():
            raise RuntimeError(f'Missing installation file: {installation / name}')
    config = root / 'broker/config/mosquitto-dynsec.conf'
    state = config.with_name('dynamic-security.json')
    desired = config_text(root, installation, args.port)
    if config.exists() and effective(config.read_text(encoding='utf-8-sig')) != effective(desired):
        raise RuntimeError(f'Existing configuration differs: {config}. No files changed. '
                           'Review its paths/settings manually; setup will not overwrite it.')
    print('Configuration:', 'already matches' if config.exists() else 'will create')
    print('Account database:', 'preserve existing file/passwords' if state.exists() else 'will initialize admin interactively')
    if args.dry_run:
        print('DRY RUN: no files changed; no broker started.')
        return
    config.parent.mkdir(parents=True, exist_ok=True)
    (root / 'broker/logs').mkdir(parents=True, exist_ok=True)
    if not state.exists():
        # The official utility prompts twice; no password is stored in this script.
        result = subprocess.run([str(installation / 'mosquitto_ctrl.exe'),
                                 'dynsec', 'init', str(state), 'admin'], shell=False)
        if result.returncode or not state.is_file():
            raise RuntimeError('Admin initialization failed; inspect output before retrying.')
    if not config.exists():
        with config.open('x', encoding='utf-8') as target:
            target.write(desired)
    print('Prepared. Start the broker in a separate terminal:')
    print(f'& "{installation / "mosquitto.exe"}" -c "{config}" -v')
    print('Then run: python .\\broker\\scripts\\setup_broker.py provision')


class AdminAPI:
    def __init__(self, port, password):
        try:
            import paho.mqtt.client as mqtt
        except ImportError:
            raise RuntimeError('Install: python -m pip install "paho-mqtt>=2,<3"') from None
        if not hasattr(mqtt, 'CallbackAPIVersion'):
            raise RuntimeError('paho-mqtt 2.x is required')
        self.responses = queue.Queue()
        self.ready = threading.Event()
        self.error = None
        self.client = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2,
                                  client_id='setup-' + uuid.uuid4().hex[:12],
                                  protocol=mqtt.MQTTv5, reconnect_on_failure=False)
        self.client.connect_timeout = 5
        self.client.username_pw_set('admin', password)

        def connect(client, userdata, flags, reason, properties):
            if reason.is_failure:
                self.error = f'Admin login rejected: {reason}'
                self.ready.set()
            else:
                client.subscribe('$CONTROL/dynamic-security/v1/response', qos=1)

        def subscribe(client, userdata, mid, reasons, properties):
            if any(reason.is_failure for reason in reasons):
                self.error = 'Admin response subscription rejected'
            self.ready.set()

        def message(client, userdata, incoming):
            try:
                self.responses.put(json.loads(incoming.payload))
            except (ValueError, UnicodeError):
                self.responses.put({'invalid': True})

        self.client.on_connect = connect
        self.client.on_subscribe = subscribe
        self.client.on_message = message
        try:
            self.client.connect('127.0.0.1', port, keepalive=30)
            self.client.loop_start()
            if not self.ready.wait(10):
                raise RuntimeError('Timed out waiting for admin connection/subscription')
            if self.error:
                raise RuntimeError(self.error)
        except BaseException:
            self.close()
            raise

    def request(self, command, missing_ok=False, **fields):
        correlation = uuid.uuid4().hex
        payload = dict(command=command, correlationData=correlation, **fields)
        self.client.publish('$CONTROL/dynamic-security/v1', json.dumps({'commands': [payload]}), qos=1)
        import time
        deadline = time.monotonic() + 10
        while time.monotonic() < deadline:
            try:
                response = self.responses.get(timeout=max(0.01, deadline-time.monotonic()))
            except queue.Empty:
                break
            for answer in response.get('responses', []):
                if answer.get('correlationData') != correlation:
                    continue
                error = answer.get('error')
                if error:
                    if missing_ok and 'not found' in error.lower():
                        return None
                    raise RuntimeError(f'{command}: {error}')
                return answer.get('data', {})
        raise RuntimeError(f'{command}: response timed out; state may have changed. Rerun to inspect.')

    def close(self):
        self.client.disconnect()
        self.client.loop_stop()


def plan_account(user, role, expected_acls, client_data, role_data):
    commands = []
    if role_data is None:
        commands.append(('createRole', dict(rolename=role)))
        commands.extend(('addRoleACL', dict(rolename=role, **entry)) for entry in expected_acls)
    else:
        acls = role_data['role'].get('acls', [])
        def signature(entry):
            return entry.get('acltype'), entry.get('topic'), entry.get('allow')
        if (len(acls) != len(expected_acls)
                or any(a.get('allow') is not True for a in acls)
                or {signature(a) for a in acls} != {signature(a) for a in expected_acls}):
            raise RuntimeError(f'Conflicting ACLs in {role}; review manually. No provisioning applied.')
    if client_data is None:
        commands += [('createClient', dict(username=user)),
                     ('addClientRole', dict(username=user, rolename=role))]
    else:
        client = client_data['client']
        if client.get('disabled') or client.get('clientid') or client.get('groups'):
            raise RuntimeError(f'{user} has disabled/bound/group settings; review manually.')
        roles = {entry['rolename'] for entry in client.get('roles', [])}
        if roles - {role}:
            raise RuntimeError(f'{user} has extra roles; review manually.')
        if role not in roles:
            commands.append(('addClientRole', dict(username=user, rolename=role)))
    return commands


def provisioning_plan(api):
    defaults = api.request('getDefaultACLAccess').get('acls', [])
    for kind in ('publishClientSend', 'subscribe'):
        if not any(a.get('acltype') == kind and a.get('allow') is False for a in defaults):
            raise RuntimeError(f'Default {kind} is not explicitly deny; review broker policy manually.')
    commands = []
    for user, role, expected in ACCOUNTS:
        client = api.request('getClient', missing_ok=True, username=user)
        role_data = api.request('getRole', missing_ok=True, rolename=role)
        commands.extend(plan_account(user, role, expected, client, role_data))
        print(f'{user}: ' + ('will create' if client is None else 'preserve existing account/password'))
    return commands


def provision(args):
    if args.dry_run:
        print('DRY RUN: would inspect deny defaults, four device accounts, home_controller and their roles.')
        print('No connection or account changes. Passwords for existing accounts are never reset.')
        return
    password = getpass.getpass('Existing Dynamic Security admin password: ')
    if not password:
        raise RuntimeError('Password cannot be empty')
    api = AdminAPI(args.port, password)
    try:
        # Preflight all accounts/roles before any mutation; fail closed on conflicts.
        commands = provisioning_plan(api)
        for command, fields in commands:
            if command == 'createClient':
                first = getpass.getpass(f"New password for {fields['username']}: ")
                second = getpass.getpass('Repeat new password: ')
                if not first or first != second:
                    raise RuntimeError('Passwords empty or mismatched; rerun to continue partial setup safely.')
                fields = dict(fields, password=first)
            api.request(command, **fields)
            print(f'Completed: {command}')
        # Inspect resulting roles/accounts instead of relying on command submission.
        for user, role, expected in ACCOUNTS:
            remaining = plan_account(user, role, expected,
                                    api.request('getClient', username=user),
                                    api.request('getRole', rolename=role))
            if remaining:
                raise RuntimeError(f'Post-setup check incomplete for {user}')
        print('Setup verified: four devices and home_controller have expected roles. Existing passwords unchanged.')
        print('Next: python .\\broker\\scripts\\verify_permissions.py')
        print('This verifies policy structure; the permission check verifies actual MQTT behavior.')
    finally:
        api.close()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('stage', choices=['prepare', 'provision'])
    parser.add_argument('--port', type=int, default=1885)
    parser.add_argument('--mosquitto-dir', type=Path, default=Path('C:/Program Files/mosquitto'))
    parser.add_argument('--dry-run', action='store_true')
    args = parser.parse_args()
    if not 1 <= args.port <= 65535:
        parser.error('Invalid port')
    try:
        root = Path(__file__).resolve().parents[2]
        if args.stage == 'prepare':
            prepare(args, root)
        else:
            provision(args)
        return 0
    except KeyboardInterrupt:
        print('\nStopped. Setup can be partial; rerun to inspect and continue.')
        return 1
    except (OSError, ValueError, RuntimeError, KeyError, EOFError) as exc:
        print(f'Error: {exc}')
        return 1


if __name__ == '__main__':
    raise SystemExit(main())
