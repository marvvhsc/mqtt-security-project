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

from assign_splits import text_hash
from build_feature import FIELDS
from rule_baseline import calibrate, predict, rate, read_split, run, summarize


def row(count=1, *, user='temperature', label='normal', split='train'):
    return dict(dict.fromkeys(FIELDS, '0'), username=user, publish_count=str(count),
                publish_rate=str(count/5), window_seconds='5', label=label, split=split)


class RuleBaselineTests(unittest.TestCase):
    def test_invalid_rates_and_counts_fail(self):
        for changes in [dict(publish_rate='nan'), dict(publish_rate='inf'),
                        dict(publish_rate='-1'), dict(window_seconds='0'),
                        dict(username=''), dict(publish_count='-1'), dict(publish_rate='0.5')]:
            with self.subTest(changes=changes), self.assertRaises(ValueError):
                rate(dict(row(), **changes))

    def test_calibration_covers_normal_training_and_validation_maxima(self):
        profiles = calibrate([row(), row(user='humidity')],
                             [row(2, split='validation'), row(user='humidity', split='validation')])
        self.assertEqual(profiles['temperature'], dict(training_max_rate=0.2,
                         validation_max_rate=0.4, threshold_rate=0.4))
        self.assertEqual(profiles['humidity']['threshold_rate'], 0.2)

    def test_attack_or_wrong_split_cannot_calibrate(self):
        for invalid in [row(label='abnormal'), row(split='development')]:
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                calibrate([invalid], [row(split='validation')])
        with self.assertRaises(ValueError):
            calibrate([row()], [row(user='unknown', split='validation')])

    def test_threshold_equality_and_unknown_account(self):
        profiles = {'temperature': {'threshold_rate': 0.4}}
        rows = [row(2), row(3), row(3, user='unknown')]
        predictions = predict(rows, profiles)
        self.assertEqual([r['prediction'] for r in predictions], ['normal', 'abnormal', 'unsupported'])
        self.assertEqual(predictions[-1]['threshold_rate'], '')
        self.assertEqual(profiles, {'temperature': {'threshold_rate': 0.4}})
        self.assertTrue(all('prediction' not in r for r in rows))

    def test_prediction_does_not_use_ground_truth_labels(self):
        rows = [row(3, label=label) for label in ['normal', 'abnormal', 'boundary', 'unlabeled']]
        self.assertEqual({r['prediction'] for r in predict(rows, {'temperature': {'threshold_rate': 0.4}})},
                         {'abnormal'})

    def test_metrics_exclude_boundary_unlabeled_and_unsupported(self):
        rows = [row(2, label='abnormal'), row(label='abnormal'), row(2), row(),
                row(2, label='boundary'), row(label='unlabeled'), row(user='unknown')]
        metrics = summarize(predict(rows, {'temperature': {'threshold_rate': 0.2}}))
        self.assertEqual(metrics['eligible_windows'], 4)
        self.assertEqual(set(metrics['confusion'].values()), {1})
        self.assertEqual(metrics['precision'], 0.5)
        self.assertEqual(metrics['recall'], 0.5)
        self.assertEqual(metrics['f1'], 0.5)
        self.assertEqual(metrics['excluded_label_counts'], {'boundary': 1, 'unlabeled': 1})
        self.assertEqual(metrics['unsupported_windows'], 1)

    def test_normal_only_metrics_have_no_attack_recall(self):
        metrics = summarize(predict([row()], {'temperature': {'threshold_rate': 0.2}}))
        self.assertIsNone(metrics['precision'])
        self.assertIsNone(metrics['recall'])
        self.assertIsNone(metrics['f1'])
        self.assertEqual(metrics['confusion']['true_negative'], 1)

    def test_complete_run_uses_no_test_or_attack_data_for_calibration(self):
        with tempfile.TemporaryDirectory() as directory:
            dataset = Path(directory)/'data'
            dataset.mkdir()
            manifest = dict(window_seconds=5, outputs={})
            for split, rows in {
                'train': [row()], 'validation': [row(split='validation')],
                'test': [row(3, split='test')],
                'development': [row(10, label='abnormal', split='development')],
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
            self.assertEqual(settings['profiles']['temperature']['threshold_rate'], 0.2)
            self.assertEqual(metrics['splits']['test']['confusion']['false_positive'], 1)
            self.assertEqual(metrics['splits']['development']['confusion']['true_positive'], 1)
            self.assertEqual(settings, json.loads((output/'settings.json').read_text()))
            self.assertFalse((output/'INCOMPLETE.txt').exists())
            self.assertEqual(originals, {p.name: p.read_bytes() for p in dataset.iterdir()})
            with self.assertRaises(FileExistsError):
                run(dataset, output)
            (dataset/'test.csv').write_text('changed', encoding='utf-8')
            with self.assertRaisesRegex(ValueError, 'Split changed'):
                read_split(dataset, 'test', manifest)


if __name__ == '__main__':
    unittest.main()
