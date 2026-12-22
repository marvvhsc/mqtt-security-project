import sys
from pathlib import Path
_ROOT = Path(__file__).resolve().parents[1]
for _p in (str(_ROOT / 'broker' / 'scripts'), str(Path(__file__).resolve().parent)):
    if _p not in sys.path:
        sys.path.insert(0, _p)
from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import tempfile
import unittest

from build_feature import DEVICE_ACCOUNT_FIELDS, FULL_BROKER_FIELDS
from collect_events import FIELDS
from prepare_training_split import prepare, write_csv
from prepared_training import load_prepared_split
from train_prototype import run


def recording(root, name, offset, topic='known', attack=False):
    folder = root / name
    begin = datetime(2026, 11, 1, tzinfo=timezone.utc) + timedelta(seconds=offset)
    end = begin + timedelta(seconds=125)
    devices, broker, events = [], [], []
    for index in range(25):
        common = dict(run_id=name, window_seconds='5',
            window_start_utc=(begin+timedelta(seconds=5*index)).isoformat(),
            window_end_utc=(begin+timedelta(seconds=5*(index+1))).isoformat(),
            label='abnormal' if attack and index==12 else 'normal',
            scenario_type='elevated_rate' if attack else 'normal_onboarding', split='unassigned',
            capture_status='complete', publish_count=str(index%3), publish_rate=str(index%3/5))
        broker.append({**dict.fromkeys(FULL_BROKER_FIELDS+['capture_status'], '0'), **common})
        for user in ('temperature', 'humidity'):
            devices.append({**dict.fromkeys(DEVICE_ACCOUNT_FIELDS+['capture_status'], '0'), **common,
                            'username': user, 'client_id': user, 'session_ids': '["s1"]'})
            events.append({**dict.fromkeys(FIELDS, ''), 'timestamp': str(begin.timestamp()+5*index),
                           'event_type': 'publish_received', 'username': user, 'client_id': user,
                           'session_id': 's1', 'topic': topic})
    write_csv(folder/'window-features/features.csv', devices)
    write_csv(folder/'window-features/broker-features.csv', broker)
    write_csv(folder/'events.csv', events)
    (folder/'metadata.json').write_text(json.dumps(dict(recording_id=name, condition='normal',
        start_utc=begin.isoformat(), end_utc=end.isoformat(), devices=['temperature','humidity'])))
    if attack:
        truth = [dict(run_id=name, event='run_start', timestamp_utc=begin.isoformat(), scenario_type='elevated_rate')]
        for phase, first, last, label in [('before',0,60,'normal'), ('elevated',60,65,'abnormal'), ('after',65,125,'normal')]:
            truth.extend(dict(run_id=name, event=event, phase=phase, intended_label=label,
                              timestamp_utc=(begin+timedelta(seconds=at)).isoformat())
                         for event, at in [('phase_start',first),('phase_end',last)])
        truth.append(dict(run_id=name, event='run_end', timestamp_utc=end.isoformat(), status='completed'))
        (folder/'ground-truth.jsonl').write_text('\n'.join(json.dumps(r) for r in truth))
    return folder


class SessionSplitTests(unittest.TestCase):
    def test_team_whole_recording_manifest_and_invalid_assignments(self):
        import copy
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            normals = [recording(root,f'normal-{i}',i*300) for i in range(3)]
            output = root/'prepared'
            original = prepare(normals,recording(root,'attack',2000,attack=True),output)
            team = copy.deepcopy(original)
            team.pop('normal_split_unit')
            team['normal_split_method']='chronological_whole_recording'
            team['normal_runs']=[]
            for split,part in team['normal_partitions'].items():
                specs=part.pop('runs')
                part.update(run_ids=[r['run_id'] for r in specs],recording_count=len(specs),
                            session_counts={'steady':len(specs)})
                team['normal_runs'].extend(dict(run_id=r['run_id'],split=split,session_kind='steady',
                    start_utc=r['first_window_utc'],end_utc=r['end_utc'],window_count=r['window_count']) for r in specs)
            for scope in ('device','broker'):
                for split in ('train','validation','test','development'):
                    old=load_prepared_split(output,split,scope,original)
                    new=load_prepared_split(output,split,scope,team)
                    self.assertEqual(old,new)
                (output/'novelty-reference.json').write_text(json.dumps(team))
                settings,report=run(output,root/f'results-{scope}',scope=scope)
                self.assertIn('Normal partitions contain separate whole recordings.',report['limits'])
            for invalid in ('duplicate','missing','wrong_split','count','kinds','bounds','off_grid'):
                changed=copy.deepcopy(team)
                if invalid=='duplicate': changed['normal_runs'].append(changed['normal_runs'][0])
                if invalid=='missing': changed['normal_partitions']['test']['run_ids']=['absent']
                if invalid=='wrong_split': changed['normal_runs'][0]['split']='test'
                if invalid=='count': changed['normal_runs'][0]['window_count']+=1
                if invalid=='kinds': changed['normal_partitions']['train']['session_counts']={'varied':1}
                if invalid=='bounds': changed['normal_runs'][0]['end_utc']=changed['normal_runs'][0]['start_utc']
                path=output/'train/broker-features.csv'
                if invalid=='off_grid':
                    original_text=path.read_text()
                    path.write_text(original_text.replace('00:00:05+00:00','00:00:06+00:00'))
                with self.subTest(invalid=invalid),self.assertRaises((ValueError,KeyError)):
                    load_prepared_split(output,'train','broker',changed)
                if invalid=='off_grid': path.write_text(original_text)

    def test_whole_sessions_are_disjoint_and_novelty_is_frozen_before_validation(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            normals = [recording(root, f'normal-{i}', i*300, 'new' if i>=2 else 'known') for i in range(4)]
            evaluations = [recording(root, f'attack-{i}', 2000+i*300, attack=True) for i in range(2)]
            output = root/'prepared'
            reference = prepare(list(reversed(normals)), evaluations, output)
            self.assertEqual(reference['normal_split_unit'], 'recording')
            self.assertEqual(reference['known_topics'], {'humidity':['known'], 'temperature':['known']})
            expected = {'train':{'normal-0','normal-1'}, 'validation':{'normal-2'}, 'test':{'normal-3'}}
            for scope in ('device','broker'):
                for split, ids in expected.items():
                    rows,_,_,_ = load_prepared_split(output, split, scope, reference)
                    self.assertEqual({r['run_id'] for r in rows}, ids)
                    if scope=='device' and split!='train':
                        self.assertEqual({r['new_topic_count'] for r in rows}, {'1'})
                settings, report = run(output, root/f'results-{scope}', scope=scope)
                self.assertTrue(report['reload_predictions_identical'])
                self.assertTrue(report['inputs_unchanged'])
                self.assertIn('Normal partitions contain separate whole recordings.', report['limits'])
                self.assertEqual(set(report['development_by_run']), {'attack-0','attack-1'})
                self.assertTrue(all(p['training_windows']==50 for p in settings['profiles'].values()))
            with self.assertRaises(OSError):
                prepare(normals, evaluations, output)

    def test_two_recordings_duplicate_ids_and_overlapping_sessions_fail(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            normals = [recording(root, f'normal-{i}', i*300) for i in range(3)]
            evaluation = recording(root, 'attack', 2000, attack=True)
            for paths in (normals[:2], [normals[0],normals[0],normals[2]],
                          [normals[0],recording(root, 'overlap', 50),normals[2]]):
                with self.assertRaises(ValueError):
                    prepare(paths, evaluation, root/'rejected')
                self.assertFalse((root/'rejected').exists())

    def test_manifest_cannot_assign_one_recording_to_two_partitions(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            normals = [recording(root, f'normal-{i}', i*300) for i in range(3)]
            output = root/'prepared'
            reference = prepare(normals, recording(root, 'attack', 2000, attack=True), output)
            reference['normal_partitions']['test']['runs'][0]['run_id'] = 'normal-0'
            with self.assertRaisesRegex(ValueError, 'exactly one'):
                load_prepared_split(output,'train','broker',reference)

    def test_missing_device_window_is_rejected_instead_of_filling_it_with_zero(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            normals = [recording(root, f'normal-{i}', i*300) for i in range(3)]
            path = normals[0]/'window-features/features.csv'
            lines = path.read_text().splitlines(keepends=True)
            path.write_text(''.join(lines[:-1]))
            with self.assertRaisesRegex(ValueError, 'complete window'):
                prepare(normals, recording(root,'attack',2000,attack=True), root/'rejected')
            self.assertFalse((root/'rejected').exists())

    def test_legacy_single_recording_still_uses_time_ordered_windows(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            output = root/'prepared'
            reference = prepare(recording(root,'normal',0), recording(root,'attack',1000,attack=True),output)
            self.assertEqual(reference['normal_run_id'], 'normal')
            self.assertEqual(reference['normal_split_unit'], 'window')
            rows,_,_,_ = load_prepared_split(output,'test','broker',reference)
            self.assertEqual(len(rows),4)


if __name__ == '__main__':
    unittest.main()
