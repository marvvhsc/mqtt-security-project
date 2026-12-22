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
from unittest.mock import patch

import compare_feature_sets as experiment
from prepare_training_split import prepare
from prepared_training import load_prepared_split
from test_prepare_training_split import recording
from train_prototype import DETECTORS


class ComparisonTests(unittest.TestCase):
    def test_policy_check_is_separate_and_does_not_change_original_predictions(self):
        row=dict(publish_denied_count='1',unexpected_topic_count='0',upper_rule_prediction='normal',
                 **{f'{name}_prediction':'normal' for name in DETECTORS[1:]})
        combined=experiment.add_policy([row],'device')[0]
        self.assertTrue(combined['policy_triggered'])
        for name in DETECTORS[1:]:
            self.assertEqual(row[f'{name}_prediction'],'normal')
            self.assertEqual(combined[f'{name}_prediction'],'abnormal')
        self.assertEqual(combined['upper_rule_prediction'],'normal')
        with self.assertRaises(ValueError):
            experiment.add_policy([dict(row,publish_denied_count='nan')],'device')

    def test_fixed_cases_freeze_before_evaluation_and_preserve_rules_and_sources(self):
        with tempfile.TemporaryDirectory() as directory:
            root=Path(directory)
            normal=[recording(root,f'normal-{i}',i*300) for i in range(3)]
            attack=recording(root,'attack',1500,attack=True)
            for filename in ('features.csv','broker-features.csv'):
                path=attack/'window-features'/filename
                with path.open(newline='') as f:
                    reader=csv.DictReader(f); fields=reader.fieldnames; rows=list(reader)
                for row in rows:
                    if row['label']=='abnormal':row['publish_denied_count']='1'
                with path.open('w',newline='') as f:
                    writer=csv.DictWriter(f,fieldnames=fields);writer.writeheader();writer.writerows(rows)
            dataset,output=root/'dataset',root/'output'
            prepare(normal,attack,dataset)
            before={p.relative_to(dataset):p.read_bytes() for p in dataset.rglob('*') if p.is_file()}

            def checked_read(folder,split,scope,reference):
                if split in ('development','test'):
                    self.assertTrue((output/'plan.json').is_file())
                    for role in ('device','broker'):
                        for features in ('full','traffic'):
                            self.assertTrue((output/role/features/'calibration.json').is_file())
                return load_prepared_split(folder,split,scope,reference)

            with patch.object(experiment,'load_prepared_split',side_effect=checked_read):
                report=experiment.compare(dataset,output)
            self.assertTrue(report['inputs_unchanged'])
            self.assertTrue(report['reload_predictions_identical'])
            self.assertFalse((output/'INCOMPLETE.txt').exists())
            self.assertEqual(before,{p.relative_to(dataset):p.read_bytes() for p in dataset.rglob('*') if p.is_file()})
            for scope,cases in report['scopes'].items():
                self.assertEqual(set(cases),{'full-zero','full-small','traffic-zero','traffic-small'})
                baseline=cases['full-zero']['development']['model_only']['upper_rule']['confusion']
                self.assertGreater(baseline['true_positive'],0)
                for case in cases.values():
                    self.assertEqual(case['development']['model_only']['upper_rule']['confusion'],baseline)
                with (output/scope/'traffic/calibration.json').open() as f: profiles=json.load(f)
                for policy in profiles.values():
                    for profile in policy.values():
                        self.assertNotIn('connect_count',profile['features'])
                        for model in profile['models'].values():
                            self.assertEqual(model['observed_validation_false_positive_windows'],0)
            with self.assertRaises(FileExistsError):experiment.compare(dataset,output)


if __name__=='__main__':
    unittest.main()
