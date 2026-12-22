import sys
from pathlib import Path
_ROOT = Path(__file__).resolve().parents[1]
for _p in (str(_ROOT / 'broker' / 'scripts'), str(Path(__file__).resolve().parent)):
    if _p not in sys.path:
        sys.path.insert(0, _p)
import csv
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch

import numpy as np

from assign_splits import feature_fields, text_hash
from test_rule_baseline import row
from train_prototype import (DETECTORS, anomaly_scores, feature_values, fit_profiles,
                             load_split, metrics, predict, run, score_cutoff)


class PrototypeTests(unittest.TestCase):
    def test_cutoff_respects_false_positive_allowance_without_splitting_ties(self):
        scores=list(range(1000))
        self.assertEqual(score_cutoff(scores),999)
        cutoff=score_cutoff(scores,0.001)
        self.assertEqual(sum(s>cutoff for s in scores),1)
        self.assertEqual(score_cutoff([0,1,1,1],0.25),1)
        for values,budget in [([],0),([float('nan')],0),([1],-0.1),([1],1),([1],float('nan'))]:
            with self.subTest(values=values,budget=budget),self.assertRaises(ValueError):
                score_cutoff(values,budget)

    def test_svm_uses_training_scaling_and_the_same_validation_cutoff_policy(self):
        train=[dict(row(i%3),connect_count=str(i%2)) for i in range(30)]
        valid=[dict(row(split='validation'),connect_count='3')]
        models,profiles=fit_profiles(train,valid,['publish_rate','connect_count'],'device')
        model=models['temperature']['one_class_svm']
        np.testing.assert_allclose(model.named_steps['standardscaler'].mean_,[0.2,0.5])
        self.assertEqual(model.named_steps['oneclasssvm'].fit_status_,0)
        expected=-model.score_samples([[0.2,3]])[0]
        self.assertEqual(profiles['temperature']['models']['one_class_svm']['threshold_score'],expected)
        result=predict(valid,models,profiles,['publish_rate','connect_count'],'device')[0]
        self.assertEqual(result['one_class_svm_score'],expected)
        self.assertEqual(result['one_class_svm_prediction'],'normal')
        models['temperature'].pop('one_class_svm')
        profiles['temperature']['models'].pop('one_class_svm')
        old=predict(valid,models,profiles,['publish_rate','connect_count'],'device')[0]
        self.assertEqual(old['one_class_svm_prediction'],'unsupported')

    def test_svm_nonconvergence_is_not_accepted_as_a_successful_fit(self):
        train=[dict(row(i%3),connect_count=str(i%2)) for i in range(30)]
        with patch('train_prototype.SVM_PARAMETERS',dict(kernel='rbf',nu=0.5,max_iter=1)):
            with self.assertRaisesRegex(ValueError,'did not converge'):
                fit_profiles(train,[row(split='validation')],['publish_rate','connect_count'],'device')

    def test_features_exclude_metadata_duplicates_and_invalid_measurements(self):
        for features in ([], ['label'], ['username'], ['split'], ['publish_rate', 'publish_rate']):
            with self.subTest(features=features), self.assertRaises(ValueError):
                feature_values([row()], features)
        for changes in (dict(connect_count='nan'), dict(connect_count='-1'), dict(connect_count='0.5')):
            with self.subTest(changes=changes), self.assertRaises(ValueError):
                feature_values([dict(row(), **changes)], ['publish_rate', 'connect_count'])
        with self.assertRaises(ValueError):
            feature_values([dict(row(), publish_peak_1s='0.5')], ['publish_peak_1s'])
        self.assertEqual(feature_values([dict(row(), unexpected_topic_count='0')],
                                       ['publish_denied_count','unexpected_topic_count']), [[0.0,0.0]])
        for value in ('-1','nan','0.5'):
            with self.subTest(unexpected_topic_count=value), self.assertRaises(ValueError):
                feature_values([dict(row(),unexpected_topic_count=value)],['unexpected_topic_count'])
            with self.subTest(connection_rejected_count=value), self.assertRaises(ValueError):
                feature_values([dict(row(),connection_rejected_count=value)],['connection_rejected_count'])

    def test_fit_uses_only_normal_training_and_validation_with_matching_profiles(self):
        for train, valid in (([row(label='abnormal')]*21, [row(split='validation')]),
                             ([row()]*21, [row(split='test')]),
                             ([row()]*21, [row(user='unknown', split='validation')]),
                             ([row()]*20, [row(split='validation')])):
            with self.subTest(train=train[0], valid=valid), self.assertRaises(ValueError):
                fit_profiles(train, valid, ['publish_rate'], 'device')

    def test_scaling_is_training_only_and_accounts_have_separate_models(self):
        train = [dict(row(), connect_count=str(i % 2)) for i in range(21)]
        train += [row(2, user='humidity')]*21
        valid = [dict(row(split='validation'), connect_count='100'),
                 row(2, user='humidity', split='validation')]
        models, profiles = fit_profiles(train, valid, ['publish_rate', 'connect_count'], 'device')
        scaler = models['temperature']['local_outlier_factor'].named_steps['standardscaler']
        np.testing.assert_allclose(scaler.mean_, [0.2, 10/21])
        self.assertEqual(profiles['temperature']['rule_upper_limits']['connect_count'], 100)
        self.assertEqual(profiles['humidity']['rule_upper_limits']['publish_rate'], 0.4)
        self.assertIsNot(models['temperature']['isolation_forest'], models['humidity']['isolation_forest'])
        self.assertTrue(models['temperature']['local_outlier_factor'].named_steps['localoutlierfactor'].novelty)

    def test_strict_cutoffs_unknown_profiles_and_labels_do_not_affect_detection(self):
        model = Mock()
        model.score_samples.return_value = np.array([-0.5, -0.6, -0.6, -0.6])
        rows = [row(1, label='normal'), row(2, label='abnormal'), row(2, label='boundary'),
                row(2, label='unlabeled'), row(user='unknown')]
        profiles = {'temperature': dict(rule_upper_limits=dict(publish_rate=0.2),
                    models={name: dict(threshold_score=0.5) for name in DETECTORS[1:]})}
        models = {'temperature': {name: model for name in DETECTORS[1:]}}
        result = predict(rows, models, profiles, ['publish_rate'], 'device')
        for detector in DETECTORS:
            self.assertEqual([r[f'{detector}_prediction'] for r in result],
                             ['normal', 'abnormal', 'abnormal', 'abnormal', 'unsupported'])
        self.assertEqual(model.score_samples.call_args.args[0], [[0.2], [0.4], [0.4], [0.4]])
        self.assertTrue(all('profile_id' not in r for r in rows))
        report = metrics(result)['upper_rule']
        self.assertEqual(report['eligible_windows'], 2)
        self.assertEqual(report['excluded_label_counts'], dict(boundary=1, unlabeled=1))
        self.assertEqual(report['unsupported_windows'], 1)

    def test_invalid_scores_and_profile_mismatch_fail(self):
        model = Mock()
        for scores in ([float('nan')], []):
            model.score_samples.return_value = np.array(scores)
            with self.assertRaises(ValueError):
                anomaly_scores(model, [[0.2]])
        with self.assertRaisesRegex(ValueError, 'same profiles'):
            predict([row()], {'temperature': {}}, {}, ['publish_rate'], 'device')

    def test_different_profile_feature_dimensions_are_fitted_and_preserved(self):
        training=[row(i%2) for i in range(21)]+[
            dict(row(user='motion_sensor'),payload_size_mean=str(5+i%2)) for i in range(21)]
        validation=[row(split='validation'),dict(row(user='motion_sensor',split='validation'),payload_size_mean='5')]
        features={'temperature':['publish_rate'],'motion_sensor':['publish_rate','payload_size_mean']}
        models,profiles=fit_profiles(training,validation,features,'device')
        self.assertEqual(models['temperature']['isolation_forest'].n_features_in_,1)
        self.assertEqual(models['motion_sensor']['isolation_forest'].n_features_in_,2)
        predictions=predict(validation,models,profiles,features,'device')
        self.assertEqual({p['upper_rule_prediction'] for p in predictions}, {'normal'})
        with self.assertRaisesRegex(ValueError,'feature order'):
            predict(validation,models,profiles,dict(features,motion_sensor=['payload_size_mean','publish_rate']),'device')
        with self.assertRaisesRegex(ValueError,'exactly the training profiles'):
            fit_profiles(training,validation,{'temperature':['publish_rate']},'device')

    def test_complete_run_for_both_schemas_freezes_before_development_and_never_reads_test(self):
        for scope in ('device', 'selected_broker'):
            with self.subTest(scope=scope), tempfile.TemporaryDirectory() as directory:
                root = Path(directory)
                dataset, output = root/'data', root/'results'
                dataset.mkdir()
                fields = feature_fields(scope)
                manifest = dict(scope=scope, window_seconds=5, outputs={})
                for split, rows in {
                    'train': [row(count) for count in ([1]*20+[2])],
                    'validation': [row(split='validation')],
                    'development': [row(10, label=label, split='development')
                                    for label in ('normal', 'abnormal', 'boundary', 'unlabeled')],
                }.items():
                    path = dataset/f'{split}.csv'
                    with path.open('w', encoding='utf-8', newline='') as target:
                        writer = csv.DictWriter(target, fieldnames=fields)
                        writer.writeheader()
                        writer.writerows({k: v for k, v in r.items() if k in fields} for r in rows)
                    manifest['outputs'][path.name] = dict(rows=len(rows),
                        sha256_lf=text_hash(path.read_text(encoding='utf-8-sig')))
                (dataset/'test.csv').write_text('Deliberately invalid: must never be read', encoding='utf-8')
                (dataset/'split-manifest.json').write_text(json.dumps(manifest), encoding='utf-8')
                originals = {p.name: p.read_bytes() for p in dataset.iterdir()}

                def checked_load(dataset_path, split, metadata, schema):
                    self.assertNotEqual(split, 'test')
                    if split == 'development':
                        self.assertTrue((output/'settings.json').is_file())
                        self.assertTrue((output/'models.pkl').is_file())
                    return load_split(dataset_path, split, metadata, schema)

                with patch('train_prototype.load_split', side_effect=checked_load):
                    settings, report = run(dataset, output, ['publish_rate', 'connect_count'])
                group = 'temperature' if scope == 'device' else 'selected_broker'
                self.assertEqual(settings['profiles'][group]['rule_upper_limits']['publish_rate'], 0.4)
                self.assertTrue(report['reload_predictions_identical'])
                self.assertTrue(report['inputs_unchanged'])
                self.assertEqual(report['splits']['development']['upper_rule']['confusion'],
                    dict(true_positive=1, false_negative=0, false_positive=1, true_negative=0))
                self.assertFalse((output/'INCOMPLETE.txt').exists())
                self.assertEqual(originals, {p.name: p.read_bytes() for p in dataset.iterdir()})
                with (output/'development-predictions.csv').open(encoding='utf-8', newline='') as source:
                    self.assertEqual('username' in csv.DictReader(source).fieldnames, scope == 'device')
                with self.assertRaises(FileExistsError):
                    run(dataset, output, ['publish_rate'])
                (dataset/'development.csv').write_text('changed', encoding='utf-8')
                with self.assertRaisesRegex(ValueError, 'Split changed'):
                    run(dataset, root/'changed-run', ['publish_rate'])
                self.assertTrue((root/'changed-run'/'INCOMPLETE.txt').is_file())


if __name__ == '__main__':
    unittest.main()
