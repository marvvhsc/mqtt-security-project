"""Broker-free checks for saved detector decisions -> enforcement alerts."""
import importlib.util
from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

SCRIPT = Path(__file__).resolve().parents[1]/'broker/scripts/detector_handoff.py'
spec = importlib.util.spec_from_file_location('detector_handoff', SCRIPT)
handoff = importlib.util.module_from_spec(spec)
spec.loader.exec_module(handoff)


def window(rate=2, **extra):
    return dict(run_id='example', username='test_sensor', capture_status='complete',
                window_start_utc='2026-11-16T10:00:00+00:00',
                window_end_utc='2026-11-16T10:00:05+00:00',
                publish_rate=str(rate), **extra)


PROFILE = {'test_sensor': dict(features=['publish_rate'],
    rule_upper_limits={'publish_rate': 0.2},
    models={'one_class_svm': {'threshold_score': 0.5}})}


class HandoffTests(unittest.TestCase):
    def score(self, rows):
        return handoff.score_rows(rows, PROFILE, 'upper_rule', {'test_sensor'})

    def test_threshold_equality_is_normal(self):
        self.assertEqual(self.score([window(.2)])[0]['prediction'], 'normal')

    def test_ground_truth_label_does_not_control_decision(self):
        self.assertEqual(self.score([window(2, label='normal')])[0]['prediction'], 'abnormal')
        self.assertEqual(self.score([window(.2, label='abnormal')])[0]['prediction'], 'normal')

    def test_ml_uses_negative_score_and_saved_cutoff(self):
        class FakeModel:
            def score_samples(self, values):
                self.values = values
                return [-.6]
        model = FakeModel()
        rows = handoff.score_rows([window()], PROFILE, 'one_class_svm', {'test_sensor'},
                                 {'test_sensor': {'one_class_svm': model}})
        self.assertEqual(model.values, [[2.]])
        self.assertEqual(rows[0]['prediction'], 'abnormal')
        self.assertEqual(rows[0]['threshold'], .5)

    def test_repeated_windows_become_one_account_alert(self):
        second = window(3)
        second.update(window_start_utc='2026-11-16T10:00:05+00:00',
                      window_end_utc='2026-11-16T10:00:10+00:00')
        alerts = handoff.make_alerts(self.score([window(), second]))
        self.assertEqual(len(alerts), 1)
        self.assertEqual(alerts[0]['username'], 'test_sensor')
        self.assertEqual(alerts[0]['abnormal_windows'], 2)
        self.assertEqual(alerts[0]['window_end_utc'], second['window_end_utc'])

    def test_invalid_identity_capture_numeric_duplicate(self):
        for field, value in [('username', 'broker'), ('username', 'admin'),
                             ('capture_status', 'missing'), ('publish_rate', 'nan')]:
            row = window(); row[field] = value
            with self.subTest(field=field, value=value), self.assertRaises(ValueError):
                self.score([row])
        with self.assertRaises(ValueError):
            self.score([window(), window()])

    def test_stale_and_future_alerts_cannot_apply(self):
        alerts = handoff.make_alerts(self.score([window()]))
        end = handoff.timestamp(alerts[0]['window_end_utc'])
        handoff.validate_fresh(alerts, 30, now=end+timedelta(seconds=10))
        for now in [end+timedelta(seconds=31), end-timedelta(seconds=1)]:
            with self.assertRaises(ValueError):
                handoff.validate_fresh(alerts, 30, now=now)

    def test_alert_is_accepted_by_existing_controller_preview(self):
        alert = handoff.make_alerts(self.score([window()]))[0]
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder)/'alert.json'
            path.write_text(json.dumps(alert), encoding='utf-8')
            result = subprocess.run([sys.executable, '-B', str(SCRIPT.with_name('enforce.py')),
                '--alert', str(path), '--dry-run'], capture_output=True, text=True, timeout=10)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertIn('no change made', result.stdout)

    def test_normal_windows_create_no_alert(self):
        self.assertEqual(handoff.make_alerts(self.score([window(.1)])), [])


if __name__ == '__main__':
    unittest.main()
