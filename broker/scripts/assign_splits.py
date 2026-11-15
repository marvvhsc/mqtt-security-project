"""Assign declared time splits to existing feature rows without changing inputs."""
import argparse
from collections import Counter
import csv
import hashlib
import io
import json
from pathlib import Path

from build_feature import BROKER_FIELDS, FIELDS, write_outputs
from package_experiment import stamp

SPLITS = ('train', 'validation', 'test', 'development')


def text_hash(text):
    # Ignore checkout line endings and UTF-8 BOMs when identifying source files.
    return hashlib.sha256(text.encode('utf-8')).hexdigest()


def feature_fields(scope):
    if scope not in {'device', 'selected_broker'}:
        raise ValueError('Scope must be device or selected_broker')
    return FIELDS if scope == 'device' else BROKER_FIELDS


def load_split(dataset, split, manifest, fields):
    filename = f'{split}.csv'
    text = (dataset/filename).read_text(encoding='utf-8-sig')
    expected = manifest['outputs'][filename]
    if text_hash(text) != expected['sha256_lf']:
        raise ValueError(f'Split changed; regenerate or review its manifest: {filename}')
    reader = csv.DictReader(io.StringIO(text))
    if reader.fieldnames != fields:
        raise ValueError(f'Unexpected feature schema: {filename}')
    rows = list(reader)
    if len(rows) != expected['rows'] or not rows:
        raise ValueError(f'Unexpected row count: {filename}')
    for row in rows:
        if row['split'] != split or float(row['window_seconds']) != manifest['window_seconds']:
            raise ValueError(f'Unexpected split or window size: {filename}')
    return rows


def parse_ranges(ranges):
    parsed = sorted((stamp(r['start_utc']), stamp(r['end_utc']), r['split']) for r in ranges)
    if not parsed or any(begin >= end or split not in SPLITS for begin, end, split in parsed):
        raise ValueError('Supply positive time ranges with supported split names')
    if any(left[1] > right[0] for left, right in zip(parsed, parsed[1:])):
        raise ValueError('Split time ranges overlap')
    return parsed


def assign_splits(rows, ranges, window_seconds, scope='device'):
    feature_fields(scope)
    identity_fields = ('run_id', 'session_id', 'client_id', 'username') if scope == 'device' else ('run_id',)
    assigned, sessions, seen = [], {}, set()
    for row in rows:
        if any(not row[key] for key in identity_fields):
            raise ValueError(f'Feature rows need identities: {", ".join(identity_fields)}')
        begin, end = stamp(row['window_start_utc']), stamp(row['window_end_utc'])
        if window_seconds <= 0 or (end-begin).total_seconds() != window_seconds \
                or float(row['window_seconds']) != window_seconds:
            raise ValueError('Feature window duration differs from the split plan')
        matches = [split for first, last, split in ranges if first <= begin and end <= last]
        if len(matches) != 1:
            raise ValueError(f'Window is outside a split or crosses a boundary: {begin.isoformat()}')
        split = matches[0]
        if row['split'] != 'unassigned':
            raise ValueError('Source rows must have split=unassigned')
        if split == 'train' and row['label'] != 'normal':
            raise ValueError('Training rows must be labeled normal')
        session = tuple(row[key] for key in identity_fields)
        if scope == 'device' and sessions.setdefault(session, split) != split:
            raise ValueError('A connection session crosses split boundaries')
        identity = (session, begin)
        if identity in seen:
            raise ValueError('Duplicate feature window')
        seen.add(identity)
        assigned.append(dict(row, split=split))
    if not assigned:
        raise ValueError('Source has no feature rows')
    return assigned


def materialize(plan_path, output, root):
    plan = json.loads(plan_path.read_text(encoding='utf-8-sig'))
    scope = plan.get('scope', 'device')
    fields = feature_fields(scope)
    ranges = [r for source in plan['sources'] for r in source['ranges']]
    parse_ranges(ranges)  # Keep all sources' time partitions disjoint.
    partitions = {split: [] for split in SPLITS}
    inputs = [plan_path.resolve()]
    for spec in plan['sources']:
        source = (root/spec['path']).resolve()
        if not source.is_relative_to(root.resolve()) or source in inputs:
            raise ValueError('Source paths must be distinct files inside the repository')
        text = source.read_text(encoding='utf-8-sig')
        if text_hash(text) != spec['sha256_lf']:
            raise ValueError(f'Source changed; review the split plan: {source}')
        reader = csv.DictReader(io.StringIO(text))
        if reader.fieldnames != fields:
            raise ValueError(f'Unexpected feature schema: {source}')
        rows = list(reader)
        if any(row['run_id'] != spec['run_id'] for row in rows):
            raise ValueError(f'Unexpected recording ID: {source}')
        assigned = assign_splits(rows, parse_ranges(spec['ranges']), plan['window_seconds'], scope)
        for row in assigned:
            partitions[row['split']].append(row)
        inputs.append(source)
    if any(not rows for rows in partitions.values()):
        raise ValueError('The plan must populate all four splits')

    output.mkdir(parents=True, exist_ok=False)
    incomplete = output/'INCOMPLETE.txt'
    incomplete.write_text('Split export did not finish. Do not use this directory.\n', encoding='utf-8')
    write_outputs([(output/f'{split}.csv', fields, rows) for split, rows in partitions.items()], inputs)
    manifest = dict(plan, outputs={
        f'{split}.csv': {
            'rows': len(rows),
            'labels': dict(Counter(row['label'] for row in rows)),
            **({'devices': dict(Counter(row['client_id'] for row in rows))} if scope == 'device' else {}),
            'sha256_lf': text_hash((output/f'{split}.csv').read_text(encoding='utf-8-sig')),
        } for split, rows in partitions.items()
    })
    (output/'split-manifest.json').write_text(json.dumps(manifest, indent=2)+'\n', encoding='utf-8')
    incomplete.unlink()
    return manifest


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--plan', required=True, type=Path)
    parser.add_argument('--output', required=True, type=Path, help='New directory; existing outputs are preserved')
    args = parser.parse_args()
    try:
        root = Path(__file__).resolve().parents[2]
        manifest = materialize(args.plan, args.output, root)
    except (OSError, ValueError, KeyError, TypeError) as exc:
        parser.exit(1, f'Error: {exc}\n')
    for filename, summary in manifest['outputs'].items():
        print(f"{filename}: {summary['rows']} rows")
    print(f'Manifest: {args.output / "split-manifest.json"}')
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
