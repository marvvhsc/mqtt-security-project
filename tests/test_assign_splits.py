import sys
from pathlib import Path
_ROOT = Path(__file__).resolve().parents[1]
for _p in (str(_ROOT / 'broker' / 'scripts'), str(Path(__file__).resolve().parent)):
    if _p not in sys.path:
        sys.path.insert(0, _p)
import csv
from datetime import timedelta
import json
from pathlib import Path
import tempfile
import unittest

from assign_splits import assign_splits, materialize, parse_ranges, text_hash
from build_feature import BROKER_FIELDS, FIELDS
from package_experiment import stamp


def row(second, session='s1', label='normal', client='temp'):
    begin = stamp('2026-11-02T00:00:00Z') + timedelta(seconds=second)
    return dict(dict.fromkeys(FIELDS, '0'), run_id='recording', session_id=session,
                client_id=client, username=client, window_start_utc=begin.isoformat(),
                window_end_utc=(begin+timedelta(seconds=5)).isoformat(),
                window_seconds='5', split='unassigned', label=label)


def interval(split, begin, end):
    return dict(split=split, start_utc=row(begin)['window_start_utc'],
                end_utc=row(end)['window_start_utc'])


class AssignSplitsTests(unittest.TestCase):
    def setUp(self):
        self.ranges = parse_ranges([interval('train', 0, 5), interval('validation', 5, 10)])

    def test_boundaries_and_simultaneous_devices(self):
        rows = [row(0), row(0, client='humidity'), row(5, session='s2')]
        assigned = assign_splits(rows, self.ranges, 5)
        self.assertEqual([r['split'] for r in assigned], ['train', 'train', 'validation'])
        self.assertTrue(all(r['split'] == 'unassigned' for r in rows))
        for before, after in zip(rows, assigned):
            self.assertEqual({k: v for k, v in before.items() if k != 'split'},
                             {k: v for k, v in after.items() if k != 'split'})

    def test_session_cannot_cross_splits(self):
        with self.assertRaisesRegex(ValueError, 'session crosses'):
            assign_splits([row(0), row(5)], self.ranges, 5)

    def test_aggregate_uses_recording_and_time_without_device_sessions(self):
        rows = [{key: value for key, value in row(second).items() if key in BROKER_FIELDS}
                for second in (0, 5)]
        assigned = assign_splits(rows, self.ranges, 5, 'selected_broker')
        self.assertEqual([r['split'] for r in assigned], ['train', 'validation'])
        self.assertNotIn('username', assigned[0])
        with self.assertRaisesRegex(ValueError, 'Duplicate'):
            assign_splits([rows[0], rows[0]], self.ranges, 5, 'selected_broker')
        with self.assertRaisesRegex(ValueError, 'Scope'):
            assign_splits(rows, self.ranges, 5, 'unknown')

    def test_crossing_and_uncovered_windows_fail(self):
        for second in [3, 10]:
            with self.subTest(second=second), self.assertRaisesRegex(ValueError, 'outside a split'):
                assign_splits([row(second)], self.ranges, 5)

    def test_overlapping_ranges_fail(self):
        with self.assertRaisesRegex(ValueError, 'overlap'):
            parse_ranges([interval('train', 0, 10), interval('test', 5, 15)])

    def test_duplicate_or_abnormal_training_rows_fail(self):
        for rows in [[row(0), row(0)], [row(0, label='abnormal')]]:
            with self.subTest(rows=rows), self.assertRaises(ValueError):
                assign_splits(rows, self.ranges, 5)

    def test_development_preserves_unknown_and_boundary_labels(self):
        rows = [row(0, label='unlabeled'), row(5, label='boundary')]
        assigned = assign_splits(rows, parse_ranges([interval('development', 0, 10)]), 5)
        self.assertEqual([r['label'] for r in assigned], ['unlabeled', 'boundary'])

    def test_invalid_identity_or_duration_fails(self):
        for changes in [dict(username=''), dict(window_seconds='nan')]:
            with self.subTest(changes=changes), self.assertRaises(ValueError):
                assign_splits([dict(row(0), **changes)], self.ranges, 5)

    def test_materialize_preserves_sources_and_refuses_overwrite_or_changed_input(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            normal = [row(0), row(5, session='s2'), row(10, session='s3')]
            attack = [row(15, label='abnormal')]
            sources = []
            for name, rows, ranges in [
                ('normal', normal, [interval('train', 0, 5), interval('validation', 5, 10),
                                    interval('test', 10, 15)]),
                ('attack', attack, [interval('development', 15, 20)]),
            ]:
                source = root/f'{name}.csv'
                with source.open('w', encoding='utf-8', newline='') as target:
                    writer = csv.DictWriter(target, fieldnames=FIELDS)
                    writer.writeheader()
                    writer.writerows(rows)
                sources.append(dict(path=source.name, run_id='recording', ranges=ranges,
                                    sha256_lf=text_hash(source.read_text(encoding='utf-8-sig'))))
            plan_path = root/'plan.json'
            plan_path.write_text(json.dumps(dict(window_seconds=5, sources=sources)), encoding='utf-8')
            before = {source['path']: (root/source['path']).read_bytes() for source in sources}
            output = root/'assigned'
            manifest = materialize(plan_path, output, root)
            self.assertEqual({v['rows'] for v in manifest['outputs'].values()}, {1})
            self.assertFalse((output/'INCOMPLETE.txt').exists())
            self.assertEqual(before, {name: (root/name).read_bytes() for name in before})
            with self.assertRaises(FileExistsError):
                materialize(plan_path, output, root)
            self.assertEqual(manifest, json.loads((output/'split-manifest.json').read_text()))
            (root/'normal.csv').write_text('changed', encoding='utf-8')
            with self.assertRaisesRegex(ValueError, 'Source changed'):
                materialize(plan_path, root/'another-output', root)
            self.assertFalse((root/'another-output').exists())


if __name__ == '__main__':
    unittest.main()
