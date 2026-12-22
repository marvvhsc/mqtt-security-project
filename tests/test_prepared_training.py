import sys
from pathlib import Path
_ROOT = Path(__file__).resolve().parents[1]
for _p in (str(_ROOT / 'broker' / 'scripts'), str(Path(__file__).resolve().parent)):
    if _p not in sys.path:
        sys.path.insert(0, _p)
import csv
from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from build_feature import DEVICE_ACCOUNT_FIELDS, FULL_BROKER_FIELDS
from prepared_training import load_prepared_split
from train_prototype import DEFAULT_FEATURES, PREPARED_DEVICE_FEATURES, default_device_features, predict, run


def fixture(dataset, scope, capture=False):
    begin = datetime(2026, 11, 2, tzinfo=timezone.utc)
    reference = dict(normal_run_id='normal', evaluation_run_id='attack', window_seconds=5,
        normal_capture_status_available=capture, normal_partitions={})
    for name, offset, count in (('train', 0, 22), ('validation', 110, 2), ('test', 120, 1)):
        reference['normal_partitions'][name] = dict(window_count=count,
            first_window_utc=(begin+timedelta(seconds=offset)).isoformat(),
            end_utc=(begin+timedelta(seconds=offset+count*5)).isoformat())
    base = DEVICE_ACCOUNT_FIELDS if scope == 'device' else FULL_BROKER_FIELDS
    fields = base+(['capture_status'] if capture else [])+[
        'new_topic_count' if scope == 'device' else 'new_client_count']
    for split, offset, count in (('train', 0, 22), ('validation', 110, 2), ('test-attack', 200, 3)):
        accounts = ('temperature', 'humidity') if scope == 'device' else ('broker',)
        for user in accounts:
            rows = []
            for i in range(count):
                attack = split == 'test-attack'
                n = 10 if attack and i == 1 else (0 if split=='validation' and i==0 else 1)
                row = dict.fromkeys(fields, '0')
                row.update(run_id='attack' if attack else 'normal', window_seconds='5',
                    window_start_utc=(begin+timedelta(seconds=offset+i*5)).isoformat(),
                    window_end_utc=(begin+timedelta(seconds=offset+(i+1)*5)).isoformat(),
                    publish_count=str(n), publish_rate=str(n/5), publish_peak_1s='2' if n==10 else str(n),
                    label=('normal', 'abnormal', 'boundary')[i] if attack else 'normal',
                    scenario_type='flood' if attack else 'normal_onboarding', split='test' if attack else split)
                if scope == 'device':
                    row.update(username=user, client_id=user, session_ids='["s1"]')
                if capture:
                    row['capture_status']='missing' if split=='train' and i==21 else 'complete'
                    if row['capture_status']=='missing':
                        row.update(publish_rate='', publish_count='', publish_peak_1s='', connect_count='')
                rows.append(row)
            path = dataset/split/('per-device/'+user+'.csv' if scope=='device' else 'broker-features.csv')
            path.parent.mkdir(parents=True, exist_ok=True)
            with path.open('w', encoding='utf-8', newline='') as f:
                writer=csv.DictWriter(f, fieldnames=fields)
                writer.writeheader(); writer.writerows(rows)
    (dataset/'novelty-reference.json').write_text(json.dumps(reference), encoding='utf-8')
    (dataset/'test-normal').mkdir()
    (dataset/'test-normal'/'broker-features.csv').write_text('INVALID; MUST NOT BE READ', encoding='utf-8')
    return reference


class PreparedTrainingTests(unittest.TestCase):
    def test_explicit_normal_test_loading_checks_reference_and_keeps_quiet_windows(self):
        for scope in ('device','broker'):
            with self.subTest(scope=scope),tempfile.TemporaryDirectory() as directory:
                dataset=Path(directory)/'data'; reference=fixture(dataset,scope,capture=True)
                sources=list((dataset/'validation').rglob('*.csv'))
                for source in sources:
                    with source.open(encoding='utf-8',newline='') as f:
                        reader=csv.DictReader(f); fields=reader.fieldnames; row=next(reader)
                    row.update(window_start_utc=reference['normal_partitions']['test']['first_window_utc'],
                               window_end_utc=reference['normal_partitions']['test']['end_utc'],split='test')
                    path=dataset/'test-normal'/source.relative_to(dataset/'validation')
                    path.parent.mkdir(parents=True,exist_ok=True)
                    with path.open('w',encoding='utf-8',newline='') as f:
                        writer=csv.DictWriter(f,fieldnames=fields);writer.writeheader();writer.writerow(row)
                rows,_,hashes,missing=load_prepared_split(dataset,'test',scope,reference)
                self.assertEqual(len(rows),2 if scope=='device' else 1)
                self.assertEqual({r['publish_count'] for r in rows},{'0'})
                self.assertEqual(missing,0)
                self.assertTrue(all(p.startswith('test-normal/') for p in hashes))
                row['label']='abnormal'
                with path.open('w',encoding='utf-8',newline='') as f:
                    writer=csv.DictWriter(f,fieldnames=fields);writer.writeheader();writer.writerow(row)
                with self.assertRaises(ValueError):load_prepared_split(dataset,'test',scope,reference)

    def test_scoped_defaults_complete_run_and_freeze_before_development(self):
        for scope in ('device', 'broker'):
            with self.subTest(scope=scope), tempfile.TemporaryDirectory() as directory:
                dataset, output = Path(directory)/'data', Path(directory)/'results'
                fixture(dataset, scope, capture=True)
                before={p.relative_to(dataset):p.read_bytes() for p in dataset.rglob('*') if p.is_file()}

                def checked_read(root, split, selected_scope, reference):
                    self.assertIn(split, ('train', 'validation', 'development'))
                    if split=='development':
                        self.assertTrue((output/'settings.json').is_file())
                        self.assertTrue((output/'models.pkl').is_file())
                    return load_prepared_split(root, split, selected_scope, reference)

                with patch('train_prototype.load_prepared_split', side_effect=checked_read):
                    settings, report=run(dataset, output, scope=scope)
                expected = {'humidity': PREPARED_DEVICE_FEATURES, 'temperature': PREPARED_DEVICE_FEATURES} \
                    if scope == 'device' else DEFAULT_FEATURES[scope]
                self.assertEqual(settings['features'], expected)
                self.assertEqual(set(settings['profiles']), {'temperature','humidity'} if scope=='device' else {'broker'})
                self.assertTrue(all(p['training_windows']==21 for p in settings['profiles'].values()))
                self.assertTrue(all(p['validation_windows']==2 for p in settings['profiles'].values()))
                self.assertEqual(report['excluded_missing_windows']['train'], 2 if scope=='device' else 1)
                self.assertTrue(report['reload_predictions_identical'])
                self.assertTrue(report['inputs_unchanged'])
                self.assertEqual(before,{p.relative_to(dataset):p.read_bytes() for p in dataset.rglob('*') if p.is_file()})
                with (output/'development-predictions.csv').open(encoding='utf-8',newline='') as f:
                    reader=csv.DictReader(f); predictions=list(reader)
                    self.assertNotIn('session_id',reader.fieldnames)
                    self.assertEqual('session_ids' in reader.fieldnames,scope=='device')
                    self.assertEqual({r['split'] for r in predictions},{'test'})
                self.assertNotIn('test-normal',json.dumps(report['input_hashes_sha256_lf']))
                with self.assertRaises(FileExistsError):run(dataset,output,scope=scope)
                rate_settings,_=run(dataset,Path(directory)/'rate-only',['publish_rate'],scope)
                self.assertEqual(rate_settings['features'],['publish_rate'])

    def test_bad_headers_identity_partition_and_sessions_fail(self):
        for change in ('header','identity','duration','duplicate','session','capture','run','split'):
            with self.subTest(change=change), tempfile.TemporaryDirectory() as directory:
                dataset=Path(directory)/'data'; reference=fixture(dataset,'device',capture=True)
                path=dataset/'train/per-device/temperature.csv'
                with path.open(encoding='utf-8',newline='') as f:
                    reader=csv.DictReader(f); fields=reader.fieldnames; rows=list(reader)
                if change=='header':fields=fields+['label_as_feature']
                if change=='identity':rows[0]['username']='another'
                if change=='duration':rows[0]['window_seconds']='10'
                if change=='duplicate':rows[1]['window_start_utc']=rows[0]['window_start_utc']
                if change=='session':rows[0]['session_ids']='{}'
                if change=='capture':rows[0]['capture_status']='unknown'
                if change=='run':rows[0]['run_id']='other'
                if change=='split':rows[0]['split']='test'
                with path.open('w',encoding='utf-8',newline='') as f:
                    writer=csv.DictWriter(f,fieldnames=fields);writer.writeheader();writer.writerows(rows)
                with self.assertRaises(ValueError):load_prepared_split(dataset,'train','device',reference)

    def test_changed_inputs_during_run_leave_incomplete_output(self):
        with tempfile.TemporaryDirectory() as directory:
            dataset,output=Path(directory)/'data',Path(directory)/'results'
            fixture(dataset,'broker')

            def changed_read(root,split,scope,reference):
                result=load_prepared_split(root,split,scope,reference)
                if split=='development':
                    with (root/'train/broker-features.csv').open('a',encoding='utf-8') as f:f.write('\n')
                return result

            with patch('train_prototype.load_prepared_split',side_effect=changed_read):
                with self.assertRaisesRegex(ValueError,'changed during training'):
                    run(dataset,output,scope='broker')
            self.assertTrue((output/'INCOMPLETE.txt').exists())

    def test_overlapping_reference_partitions_fail_before_fitting(self):
        with tempfile.TemporaryDirectory() as directory:
            dataset,output=Path(directory)/'data',Path(directory)/'results'
            reference=fixture(dataset,'broker')
            reference['normal_partitions']['validation']['first_window_utc']=reference['normal_partitions']['train']['first_window_utc']
            (dataset/'novelty-reference.json').write_text(json.dumps(reference),encoding='utf-8')
            with self.assertRaisesRegex(ValueError,'reference overlaps'):
                run(dataset,output,scope='broker')
            self.assertFalse(output.exists())

    def test_device_defaults_keep_zero_counters_and_use_account_roles(self):
        training=[]
        for user in ('test_sensor','humidity_sensor','motion_sensor','smart_plug'):
            for size in ('2','3'):
                training.append(dict(username=user,publish_rate='0.2',connect_count='0',payload_size_mean=size))
        self.assertEqual(default_device_features(training), {
            'test_sensor':PREPARED_DEVICE_FEATURES, 'humidity_sensor':PREPARED_DEVICE_FEATURES,
            'motion_sensor':PREPARED_DEVICE_FEATURES+['payload_size_mean'],
            'smart_plug':PREPARED_DEVICE_FEATURES+['payload_size_mean']})

    def test_zero_normal_security_counters_remain_in_models_and_rules(self):
        import pickle
        for scope, counter in [('device','publish_denied_count'), ('device','unexpected_topic_count'),
                               ('broker','connection_rejected_count')]:
            with self.subTest(scope=scope,counter=counter), tempfile.TemporaryDirectory() as directory:
                dataset, output = Path(directory)/'data', Path(directory)/'results'
                reference = fixture(dataset, scope)
                settings,_ = run(dataset,output,scope=scope)
                models = pickle.loads((output/'models.pkl').read_bytes())
                rows,_,_,_ = load_prepared_split(dataset,'validation',scope,reference)
                changed = dict(rows[0], **{counter:'1'})
                result = predict([changed],models,settings['profiles'],settings['features'],scope)[0]
                self.assertEqual(result['upper_rule_prediction'],'abnormal')
                self.assertIn(counter,result['exceeded_rule_features'].split('|'))
                for user,profile in settings['profiles'].items():
                    self.assertEqual(profile['training_feature_ranges'][counter],[0,0])
                    self.assertEqual(profile['rule_upper_limits'][counter],0)
                    self.assertEqual(models[user]['isolation_forest'].n_features_in_,len(profile['features']))

    def test_multiple_independent_runs_can_share_timestamps_but_not_duplicate_windows(self):
        for invalid in (None,'duplicate','missing_run','scenario'):
            with self.subTest(invalid=invalid), tempfile.TemporaryDirectory() as directory:
                dataset=Path(directory)/'data';reference=fixture(dataset,'broker',capture=True)
                path=dataset/'test-attack/broker-features.csv'
                with path.open(encoding='utf-8',newline='') as f:
                    reader=csv.DictReader(f);fields=reader.fieldnames;rows=list(reader)
                second=[dict(r,run_id='second',scenario_type='forbidden_topic') for r in rows]
                rows=sorted(rows+second,key=lambda r:r['window_start_utc'])
                reference.pop('evaluation_run_id')
                reference['evaluation_runs']=[dict(run_id='attack',scenario_type='flood',window_count=3),
                    dict(run_id='second',scenario_type='forbidden_topic',window_count=3)]
                if invalid=='duplicate':rows[-1]=dict(rows[1])
                if invalid=='missing_run':rows=[r for r in rows if r['run_id']=='attack']
                if invalid=='scenario':rows[1]['scenario_type']='wrong'
                with path.open('w',encoding='utf-8',newline='') as f:
                    writer=csv.DictWriter(f,fieldnames=fields);writer.writeheader();writer.writerows(rows)
                if invalid:
                    with self.assertRaises(ValueError):load_prepared_split(dataset,'development','broker',reference)
                else:
                    (dataset/'novelty-reference.json').write_text(json.dumps(reference),encoding='utf-8')
                    settings,report=run(dataset,Path(directory)/'results',scope='broker')
                    self.assertEqual(set(report['development_by_run']),{'attack','second'})
                    self.assertTrue(report['reload_predictions_identical'])


if __name__=='__main__':
    unittest.main()
