import sys
from pathlib import Path
_ROOT = Path(__file__).resolve().parents[1]
for _p in (str(_ROOT / 'broker' / 'scripts'), str(Path(__file__).resolve().parent)):
    if _p not in sys.path:
        sys.path.insert(0, _p)
import csv
from datetime import datetime, timedelta, timezone
from pathlib import Path
import queue
import random
import subprocess
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import MagicMock, patch

import collect_normal as collector
from collect_events import FIELDS


def recording(kind='varied'):
    begin = datetime(2026, 11, 14, tzinfo=timezone.utc)
    plan = collector.plan_session(random.Random(7), kind)
    end = begin + timedelta(seconds=plan[-1]['at'])
    actions = [dict(a, timestamp_utc=(begin+timedelta(seconds=a['at'])).isoformat()) for a in plan]
    rows, active, sequence = [], {}, 0

    def event(at, kind, user='', session=''):
        row = dict.fromkeys(FIELDS, '')
        row.update(timestamp=str(begin.timestamp()+at), event_type=kind, username=user, session_id=session)
        rows.append(row)

    event(-1, 'broker_start')
    for action in actions:
        kind, device, at = action['action'], action['device'], action['at']
        user = collector.DEVICES.get(device, device)
        if kind == 'start':
            sequence += 1
            session = f's{sequence}'
            active[device] = session
            event(at, 'connect', user, session)
            if device == collector.CONTROLLER:
                continue
            stop = next((a['at'] for a in actions if a['at'] > at and a['device'] == device and a['action'] == 'stop'), plan[-1]['at'])
            if device == 'motion_sensor':
                when = at+action['value'][1]
                while when < stop:
                    event(when, 'publish_received', user, session)
                    if when+5 < stop:
                        event(when+5, 'publish_received', user, session)
                    when += action['value'][1]+5
            else:
                interval = action['value'] if device in {'temp_sensor','humidity_sensor'} else 45
                when = at
                while when < stop:
                    event(when, 'publish_received', user, session)
                    when += interval
        elif kind == 'stop':
            event(at, 'disconnect', user, active.pop(device))
            action['shutdown_observed'] = action['shutdown']
        elif kind == 'command':
            event(at, 'publish_received', collector.CONTROLLER, active[collector.CONTROLLER])
            event(at, 'publish_received', 'smart_plug', active['smart_plug'])
            action.update(observed_state=action['value'], state_confirmed_utc=action['timestamp_utc'])
    for device, session in active.items():
        event(plan[-1]['at']+1, 'disconnect', collector.DEVICES.get(device,device), session)
    rows.sort(key=lambda r: float(r['timestamp']))
    return begin, end, actions, rows


class RecordingTests(unittest.TestCase):
    def verify(self, rows, begin, end, actions):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder)/'events.csv'
            with path.open('w', newline='', encoding='utf-8') as target:
                writer = csv.DictWriter(target, fieldnames=FIELDS)
                writer.writeheader()
                writer.writerows(rows)
            collector.verify_recording(path, begin, end, actions)

    def test_valid_phases_allow_offline_periods_and_motion_quiet(self):
        begin, end, actions, rows = recording()
        self.verify(rows, begin, end, actions)

    def test_steady_controller_does_not_need_to_publish_without_commands(self):
        begin, end, actions, rows = recording('steady')
        self.assertFalse(any(a['action']=='command' for a in actions))
        self.verify(rows, begin, end, actions)

    def test_one_publish_per_account_no_longer_passes(self):
        begin, end, actions, rows = recording()
        seen = set()
        sparse = []
        for row in rows:
            if row['event_type'] == 'publish_received':
                if row['username'] in seen:
                    continue
                seen.add(row['username'])
            sparse.append(row)
        with self.assertRaisesRegex(RuntimeError, 'publishing gap|publish promptly'):
            self.verify(sparse, begin, end, actions)

    def test_middle_stall_is_not_hidden_by_publishes_at_both_ends(self):
        begin, end, actions, rows = recording()
        for user in ('test_sensor','humidity_sensor','motion_sensor','smart_plug'):
            with self.subTest(user=user):
                retained = [r for r in rows if r['event_type'] != 'publish_received' or r['username'] != user
                            or float(r['timestamp']) <= begin.timestamp()+15
                            or float(r['timestamp']) >= begin.timestamp()+160]
                with self.assertRaisesRegex(RuntimeError, 'publishing gap|publish promptly'):
                    self.verify(retained, begin, end, actions)

    def test_ignoring_a_slow_reporting_interval_is_rejected(self):
        begin, end, actions, rows = recording()
        last = [a for a in actions if a['device']=='temp_sensor' and a['action']=='start'][-1]
        last['value'] = 100
        with self.assertRaisesRegex(RuntimeError, 'faster than its planned interval'):
            self.verify(rows, begin, end, actions)

    def test_command_without_confirmation_cannot_be_marked_normal(self):
        begin, end, actions, rows = recording()
        command = next(a for a in actions if a['action']=='command')
        command.pop('state_confirmed_utc')
        with self.assertRaisesRegex(RuntimeError, 'observed matching state'):
            self.verify(rows, begin, end, actions)

    def test_forced_cleanup_cannot_be_marked_normal(self):
        begin, end, actions, rows = recording()
        actions.append(dict(action='cleanup', device='temp_sensor', shutdown='graceful', shutdown_observed='forced'))
        with self.assertRaisesRegex(RuntimeError, 'planned shutdown'):
            self.verify(rows, begin, end, actions)

    def test_missing_shutdown_audit_is_rejected(self):
        begin, end, actions, rows = recording()
        next(a for a in actions if a['action']=='stop').pop('shutdown_observed')
        with self.assertRaisesRegex(RuntimeError, 'planned shutdown'):
            self.verify(rows, begin, end, actions)


class SessionTests(unittest.TestCase):
    def test_steady_has_no_restarts_and_varied_sessions_have_different_event_mixes(self):
        mixes = set()
        for seed in range(20):
            steady = collector.plan_session(random.Random(seed), 'steady', 600)
            self.assertFalse(any(a['action']=='stop' for a in steady))
            self.assertEqual(steady[-1]['at'], 600)
            varied = collector.plan_session(random.Random(seed))
            stops = [a for a in varied if a['action']=='stop']
            self.assertTrue(1 <= len(stops) <= 3)
            mixes.add(tuple(a['device'] for a in stops))
            commands = [a['at'] for a in varied if a['action']=='command']
            self.assertTrue(all(b-a >= 5 for a,b in zip(commands,commands[1:])))
            self.assertTrue(all(a['shutdown'] in {'graceful','abrupt'} for a in stops))
        self.assertGreater(len(mixes), 5)

    def test_graceful_stop_closes_stdin_and_waits_without_terminate(self):
        process = MagicMock()
        process.poll.return_value = None
        process.wait.return_value = 0
        self.assertEqual(collector.stop(process, graceful=True), 'graceful')
        process.stdin.close.assert_called_once()
        process.terminate.assert_not_called()

    def test_timeout_is_forced_cleanup_not_successful_graceful_shutdown(self):
        process = MagicMock()
        process.poll.return_value = None
        process.wait.side_effect = [subprocess.TimeoutExpired('device',3), 0]
        self.assertEqual(collector.stop(process, graceful=True), 'forced')
        process.terminate.assert_called_once()

    def test_cooperative_shutdown_event_works_in_a_real_child(self):
        code = ("import argparse,sys; sys.path.insert(0,sys.argv.pop(1)); "
                "from shutdown import shutdown_event; "
                "args,event=shutdown_event(argparse.ArgumentParser()); "
                "assert event.wait(3); print('clean exit')")
        process = subprocess.Popen([sys.executable,'-c',code,str(collector.ROOT/'devices'),
                                    '--stop-on-stdin-close'], stdin=subprocess.PIPE,
                                   stdout=subprocess.PIPE,stderr=subprocess.PIPE)
        stdout, stderr = process.communicate(timeout=5)
        self.assertEqual(process.returncode, 0, stderr.decode())
        self.assertIn(b'clean exit',stdout)


class CommandTests(unittest.TestCase):
    def command(self, *, ack=True, reason=0, state=None, stale=False):
        acks, states = queue.Queue(), queue.Queue()
        if stale:
            states.put((0, 'old', 'ON'))

        class Client:
            def publish(self, topic, value, qos):
                self.sent = (topic, value, qos)
                if ack:
                    acks.put((3, reason))
                if state:
                    states.put((collector.time.monotonic(), 'new', state))
                return SimpleNamespace(mid=3, rc=0)

        return collector.confirm_command(Client(), 'ON', acks, states, timeout=0.01)

    def test_puback_without_state_response_fails(self):
        with self.assertRaisesRegex(RuntimeError, 'No fresh smart plug state'):
            self.command()

    def test_stale_and_wrong_state_responses_do_not_confirm_command(self):
        for options in (dict(stale=True), dict(state='OFF')):
            with self.subTest(options=options), self.assertRaisesRegex(RuntimeError, 'No fresh smart plug state'):
                self.command(**options)

    def test_fresh_matching_response_can_arrive_before_ack_is_consumed(self):
        self.assertEqual(self.command(state='ON', stale=True),
                         dict(observed_state='ON', state_confirmed_utc='new'))

    def test_missing_or_rejected_ack_fails_even_if_state_arrives(self):
        with self.assertRaisesRegex(RuntimeError, 'No acknowledgement'):
            self.command(ack=False, state='ON')
        with self.assertRaisesRegex(RuntimeError, 'not accepted with a subscriber'):
            self.command(reason=16, state='ON')

    def test_controller_is_given_only_the_required_state_read_permissions(self):
        admin = SimpleNamespace(request=lambda *a, **kw: calls.append((a, kw)), close=lambda: None)
        calls = []
        with patch.object(collector, 'AdminAPI', return_value=admin):
            collector.provision(1885, 'test-placeholder', [(collector.CONTROLLER,collector.CONTROLLER_ID,[collector.PLUG_COMMAND])])
        acls = {(kw['acltype'],kw['topic']) for args,kw in calls if args[0]=='addRoleACL'}
        self.assertEqual(acls, {('publishClientSend',collector.PLUG_COMMAND),
            ('subscribeLiteral',collector.PLUG_STATE),('publishClientReceive',collector.PLUG_STATE)})


if __name__ == '__main__':
    unittest.main()
