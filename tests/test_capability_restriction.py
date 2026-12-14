"""Capability response checks; optional comparison on a temporary broker."""
from copy import deepcopy
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

SCRIPTS = Path(__file__).resolve().parents[1]/'broker/scripts'
sys.path.insert(0, str(SCRIPTS))
import restrict_capability as capability
import setup_broker as setup


def baseline():
    return ({'client': {'roles': [dict(rolename=capability.BASE_ROLE, priority=-1)]}},
            {'role': {'acls': deepcopy(setup.ACCOUNTS[-1][2])}}, None)


def restricted():
    client, base, _ = baseline()
    client['client']['roles'].append(dict(rolename=capability.DENY_ROLE, priority=capability.DENY_PRIORITY))
    return client, base, {'role': {'acls': [deepcopy(capability.DENY_ACL)]}}


class CapabilityPlanningTests(unittest.TestCase):
    def test_restriction_only_adds_one_exact_topic_deny(self):
        before = baseline()
        saved = deepcopy(before)
        commands = capability.plan_change('restrict', *before)
        self.assertEqual(before, saved, 'Planning must not edit the original grants')
        self.assertEqual(commands, [
            ('createRole', dict(rolename=capability.DENY_ROLE)),
            ('addRoleACL', dict(rolename=capability.DENY_ROLE, **capability.DENY_ACL)),
            ('addClientRole', dict(username='home_controller', rolename=capability.DENY_ROLE, priority=100000))])

    def test_restore_removes_only_deny_assignment_and_repeat_is_noop(self):
        self.assertEqual(capability.plan_change('restore', *restricted()), [
            ('removeClientRole', dict(username='home_controller', rolename=capability.DENY_ROLE))])
        self.assertEqual(capability.plan_change('restrict', *restricted()), [])
        self.assertEqual(capability.plan_change('restore', *baseline()), [])

    def test_unsafe_or_unexpected_existing_policy_is_refused(self):
        cases = []
        for key, value in [('disabled', True), ('groups', [{'groupname': 'broad'}])]:
            data = list(baseline()); data[0]['client'][key] = value; cases.append(data)
        data = list(baseline()); data[0]['client']['roles'].append({'rolename': 'extra'}); cases.append(data)
        data = list(baseline()); data[0]['client']['roles'][0]['priority'] = 100000; cases.append(data)
        data = list(baseline()); data[1]['role']['acls'][0]['topic'] = '#'; cases.append(data)
        data = list(restricted()); data[0]['client']['roles'][1]['priority'] = -1; cases.append(data)
        data = list(restricted()); data[2]['role']['acls'][0]['allow'] = True; cases.append(data)
        data = list(restricted()); data[2]['role']['acls'].append(setup.acl('publishClientReceive', '#')); cases.append(data)
        cases.extend([(None, baseline()[1], None), (baseline()[0], None, None)])
        for index, data in enumerate(cases):
            for action in ('restrict', 'restore'):
                with self.subTest(case=index, action=action), self.assertRaises(ValueError):
                    capability.plan_change(action, *data)

    def test_conflict_is_detected_before_any_mutation(self):
        class API:
            def __init__(self):
                self.commands = []

            def request(self, command, **fields):
                self.commands.append(command)
                if command == 'getDefaultACLAccess':
                    return {'acls': [dict(acltype=k, allow=False) for k in ('publishClientSend', 'subscribe')]}
                if command == 'getClient':
                    return baseline()[0]
                if command == 'getRole':
                    return baseline()[1] if fields['rolename'] == capability.BASE_ROLE else {'role': {'acls': []}}
                raise AssertionError('A mutation was attempted')

        api = API()
        with self.assertRaises(ValueError):
            capability.change_capability(api, 'restrict', lambda *args, **kwargs: None)
        self.assertTrue(all(c.startswith('get') for c in api.commands))

    def test_permissive_defaults_are_refused(self):
        class API:
            def request(self, command, **fields):
                return {'acls': [dict(acltype='publishClientSend', allow=True)]}

        with self.assertRaises(ValueError):
            capability.inspect(API())

    def preview(self, request):
        with tempfile.TemporaryDirectory() as folder:
            alert = Path(folder)/'alert.json'
            audit = Path(folder)/'audit.jsonl'
            alert.write_text(json.dumps(request), encoding='utf-8')
            result = subprocess.run([sys.executable, '-B', str(SCRIPTS/'restrict_capability.py'),
                                     '--alert', str(alert), '--audit', str(audit), '--dry-run'],
                                    capture_output=True, text=True, timeout=10)
            self.assertFalse(audit.exists())
            self.assertNotIn('Traceback', result.stderr)
            return result

    def test_request_preview_accepts_explicit_capability_only(self):
        for action in ('restrict', 'restore'):
            result = self.preview(dict(action=action, username='home_controller', capability='plug_commands'))
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertIn('no change made', result.stdout)
        for request in [[], dict(action='disable', username='test_sensor'),
                        dict(action='restrict', username='admin', capability='plug_commands'),
                        dict(action='restrict', username='test_sensor', capability='plug_commands'),
                        dict(action='restrict', username='home_controller', capability='#'),
                        dict(action='restrict', username='home_controller', capability='plug_commands', reason=[])]:
            with self.subTest(request=request):
                self.assertEqual(self.preview(request).returncode, 1)


@unittest.skipUnless(os.environ.get('MQTT_RUN_INTEGRATION') == '1', 'Opt-in temporary broker comparison')
class LiveCapabilityTests(unittest.TestCase):
    def test_both_methods_contain_commands_but_only_selective_preserves_status(self):
        from compare_restrictions import run_study
        installation = Path(os.environ.get('MOSQUITTO_DIR', 'C:/Program Files/mosquitto'))
        with tempfile.TemporaryDirectory() as folder:
            output = Path(folder)/'comparison'
            rows = run_study(installation, output, repeats=1, attempts=2, observation_seconds=.6)
            by_strategy = {row['strategy']: row for row in rows}
            for row in rows:
                self.assertEqual(row['blocked_attempts'], 2)
                self.assertEqual(row['command_deliveries_while_restricted'], 0)
                self.assertEqual(row['innocent_sensor_deliveries'], 3)
                self.assertTrue(row['recovery_verified'])
            self.assertEqual(by_strategy['whole_account']['target_status_messages'], 0)
            self.assertGreater(by_strategy['command_only']['target_status_messages'], 0)
            self.assertTrue(by_strategy['whole_account']['target_disconnected'])
            self.assertTrue(by_strategy['command_only']['target_disconnected'])
            self.assertTrue(by_strategy['command_only']['status_access_reconnected'])
            self.assertFalse(by_strategy['whole_account']['status_access_reconnected'])
            self.assertFalse((output/'INCOMPLETE.txt').exists())
            audit = [json.loads(line) for line in (output/'audit.jsonl').read_text().splitlines()]
            self.assertTrue(any(r['status'] == 'policy_verified' for r in audit))
            self.assertFalse(any('password' in key.lower() for r in audit for key in r))


if __name__ == '__main__':
    unittest.main()
