import sys
from pathlib import Path
_ROOT = Path(__file__).resolve().parents[1]
for _p in (str(_ROOT / 'broker' / 'scripts'), str(Path(__file__).resolve().parent)):
    if _p not in sys.path:
        sys.path.insert(0, _p)
import csv
import json
from pathlib import Path
import pickle
import tempfile
import unittest
from unittest.mock import Mock

import numpy as np

from assign_splits import text_hash
from build_feature import FIELDS
from isolation_forest import anomaly_scores, fit_profiles, predict, run
from test_rule_baseline import row


class IsolationForestTests(unittest.TestCase):
    def test_fitting_rejects_attack_labels_wrong_splits_and_missing_accounts(self):
        for training, validation in [
            ([row(label='abnormal')], [row(split='validation')]),
            ([row()], [row(split='test')]),
            ([row()], [row(user='unknown', split='validation')]),
        ]:
            with self.subTest(training=training, validation=validation), self.assertRaises(ValueError):
                fit_profiles(training, validation)

    def test_threshold_comes_from_validation_and_seed_is_reproducible(self):
        train = [row(count) for count in [0, 1, 1, 1, 2]]
        valid = [row(count, split='validation') for count in [0, 1]]
        models, profiles, _ = fit_profiles(train, valid)
        self.assertEqual(profiles['temperature']['threshold_score'],
                         max(anomaly_scores(models['temperature'], [0.0, 0.2])))
        second, second_profiles, _ = fit_profiles(train, valid)
        self.assertEqual(profiles, second_profiles)
        self.assertEqual(anomaly_scores(models['temperature'], [0.0, 0.2, 0.4, 2.0]),
                         anomaly_scores(second['temperature'], [0.0, 0.2, 0.4, 2.0]))

    def test_score_direction_equality_and_unknown_account(self):
        model = Mock()
        model.score_samples.return_value = np.array([-0.4, -0.5, -0.6])
        rows = [row(), row(), row(), row(user='unknown')]
        profiles = {'temperature': dict(threshold_score=0.5, default_threshold_score=0.5)}
        predicted = predict(rows, {'temperature': model}, profiles)
        self.assertEqual([r['prediction'] for r in predicted],
                         ['normal', 'normal', 'abnormal', 'unsupported'])
        self.assertEqual([r['anomaly_score'] for r in predicted], [0.4, 0.5, 0.6, ''])
        self.assertTrue(all('prediction' not in r for r in rows))

    def test_labels_do_not_change_scores_or_predictions(self):
        model = Mock()
        model.score_samples.return_value = np.array([-0.6]*4)
        rows = [row(10, label=label) for label in ['normal', 'abnormal', 'boundary', 'unlabeled']]
        profiles = {'temperature': dict(threshold_score=0.5, default_threshold_score=0.5)}
        predictions = predict(rows, {'temperature': model}, profiles)
        self.assertEqual({r['anomaly_score'] for r in predictions}, {0.6})
        self.assertEqual({r['prediction'] for r in predictions}, {'abnormal'})
        self.assertEqual(model.score_samples.call_args.args[0], [[2.0]]*4)

    def test_nonfinite_scores_and_mismatched_profiles_fail(self):
        model = Mock()
        model.score_samples.return_value = np.array([float('nan')])
        with self.assertRaisesRegex(ValueError, 'non-finite'):
            anomaly_scores(model, [0.2])
        with self.assertRaisesRegex(ValueError, 'same accounts'):
            predict([row()], {'temperature': model}, {})

    def test_complete_run_keeps_test_out_of_fit_and_preserves_inputs(self):
        with tempfile.TemporaryDirectory() as directory:
            dataset = Path(directory)/'data'
            dataset.mkdir()
            manifest = dict(window_seconds=5, outputs={})
            for split, rows in {
                'train': [row(0), row(), row()], 'validation': [row(split='validation')],
                'test': [row(20, split='test')],
                'development': [row(100, label='abnormal', split='development')],
            }.items():
                path = dataset/f'{split}.csv'
                with path.open('w', encoding='utf-8', newline='') as target:
                    writer = csv.DictWriter(target, fieldnames=FIELDS)
                    writer.writeheader()
                    writer.writerows(rows)
                manifest['outputs'][path.name] = dict(rows=len(rows),
                    sha256_lf=text_hash(path.read_text(encoding='utf-8-sig')))
            (dataset/'split-manifest.json').write_text(json.dumps(manifest), encoding='utf-8')
            originals = {p.name: p.read_bytes() for p in dataset.iterdir()}
            output = Path(directory)/'results'
            settings, metrics = run(dataset, output)
            self.assertEqual(settings['features'], ['publish_rate'])
            self.assertEqual(settings['profiles']['temperature']['training_rate_counts'],
                             [dict(publish_rate=0.0, windows=1), dict(publish_rate=0.2, windows=2)])
            models = pickle.loads((output/'models.pkl').read_bytes())
            expected, profiles, _ = fit_profiles([row(0), row(), row()], [row(split='validation')])
            self.assertEqual(settings['profiles'], profiles)
            self.assertEqual(anomaly_scores(models['temperature'], [0.0, 0.2, 4.0, 20.0]),
                             anomaly_scores(expected['temperature'], [0.0, 0.2, 4.0, 20.0]))
            self.assertTrue(metrics['reload_predictions_identical'])
            self.assertEqual(metrics['splits']['test']['rule_baseline']['confusion']['false_positive'], 1)
            self.assertFalse((output/'INCOMPLETE.txt').exists())
            self.assertEqual(originals, {p.name: p.read_bytes() for p in dataset.iterdir()})
            with self.assertRaises(FileExistsError):
                run(dataset, output)


if __name__ == '__main__':
    unittest.main()
