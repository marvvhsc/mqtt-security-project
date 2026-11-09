"""Validation checks that never contact a broker or change an account.

Run: python -m unittest discover -s tests -p test_enforce_validation.py -v
"""
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

SCRIPT = Path(__file__).resolve().parents[1] / 'broker/scripts/enforce.py'


class ValidationTests(unittest.TestCase):
    def run_alert(self, text, *extra):
        with tempfile.TemporaryDirectory() as directory:
            folder = Path(directory)
            alert = folder / 'alert.json'
            audit = folder / 'audit.jsonl'
            alert.write_text(text, encoding='utf-8')
            result = subprocess.run(
                [sys.executable, str(SCRIPT), '--alert', str(alert),
                 '--audit', str(audit), '--dry-run', *extra],
                capture_output=True, text=True, timeout=10)
            self.assertFalse(audit.exists(), 'Validation must not create an audit or execute an action')
            self.assertNotIn('Traceback', result.stderr)
            return result

    def test_malformed_json(self):
        self.assertEqual(self.run_alert('{bad').returncode, 1)

    def test_non_object_alert(self):
        self.assertEqual(self.run_alert('[]').returncode, 1)

    def test_invalid_action_types(self):
        for value in [[], {}, None, 5, 'delete']:
            with self.subTest(action=value):
                result = self.run_alert(json.dumps(dict(action=value, username='test_sensor')))
                self.assertEqual(result.returncode, 1)
                self.assertIn('Action must be disable or enable', result.stderr)

    def test_unknown_account(self):
        result = self.run_alert(json.dumps(dict(action='disable', username='unknown_sensor')))
        self.assertEqual(result.returncode, 1)
        self.assertIn('not in --allow-user', result.stderr)

    def test_admin_protected_even_if_allowlisted(self):
        result = self.run_alert(json.dumps(dict(action='disable', username='admin')),
                                '--allow-user', 'admin')
        self.assertEqual(result.returncode, 1)
        self.assertIn('Refusing to modify the administrator', result.stderr)

    def test_valid_alert_preview(self):
        for action in ['disable', 'enable']:
            with self.subTest(action=action):
                result = self.run_alert(json.dumps(dict(action=action, username='test_sensor', reason='test')))
                self.assertEqual(result.returncode, 0)
                self.assertIn('no change made', result.stdout)


if __name__ == '__main__':
    unittest.main()
