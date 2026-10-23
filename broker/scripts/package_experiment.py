"""Package one completed P2 scenario without modifying its producer or sources.

Stop broker, scenario, collector and enforcement writers before packaging.
Raw snapshots retain historical context; events.csv is a conservative time slice.
Whole-second broker timestamps cannot resolve fractional phase boundaries.
"""
import argparse
import csv
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import re
import shutil


def stamp(value):
    parsed = datetime.fromisoformat(value.replace('Z', '+00:00'))
    if parsed.tzinfo is None:
        raise ValueError('Timestamps must include a timezone')
    return parsed.astimezone(timezone.utc)


def digest(path):
    result = hashlib.sha256()
    with path.open('rb') as source:
        for block in iter(lambda: source.read(1024 * 1024), b''):
            result.update(block)
    return result.hexdigest()


def inspect(ground_truth, events):
    records = [json.loads(line) for line in ground_truth.read_text(encoding='utf-8-sig').splitlines()
               if line.strip()]
    starts = [r for r in records if r.get('event') == 'run_start']
    ends = [r for r in records if r.get('event') == 'run_end']
    if len(starts) != 1 or len(ends) != 1 or ends[0].get('status') != 'completed':
        raise ValueError('Expected exactly one completed scenario run; incomplete/aborted runs are not packaged')
    start, end = starts[0], ends[0]
    run_id = start.get('run_id', '')
    if not re.fullmatch(r'[A-Za-z0-9_-]+', run_id):
        raise ValueError('Invalid/missing run_id')
    if any(r.get('run_id') != run_id for r in records):
        raise ValueError('Ground-truth file contains mixed/missing run IDs')
    begin, finish = stamp(start['timestamp_utc']), stamp(end['timestamp_utc'])
    if finish < begin:
        raise ValueError('Run end precedes start')
    # Include the entire first and last second because broker timestamps truncate.
    lower, upper = begin.replace(microsecond=0), finish.replace(microsecond=0)
    with events.open(encoding='utf-8-sig', newline='') as source:
        reader = csv.DictReader(source)
        fields = reader.fieldnames
        required = {'timestamp_utc', 'client_id', 'username', 'topic', 'event_type'}
        if not fields or not required.issubset(fields):
            raise ValueError('Input CSV is not the collector event schema')
        selected = [row for row in reader if lower <= stamp(row['timestamp_utc']) <= upper]
    matches = [row for row in selected if row['event_type'] == 'publish_received'
               and row['client_id'] == start['client_id'] and row['username'] == start['username']
               and row['topic'] == start['topic']]
    if not matches:
        raise ValueError('No matching scenario publishes found; check CSV/log/run selection')
    return records, start, end, fields, selected, len(matches)


def package(args):
    records, start, end, fields, selected, matched = inspect(args.ground_truth, args.events)
    sources = {'ground-truth.jsonl': args.ground_truth,
               'events-context.csv': args.events, 'broker.log': args.broker_log}
    if args.enforcement:
        sources['enforcement-context.jsonl'] = args.enforcement
    fingerprints = {}
    for name, path in sources.items():
        if not path.is_file():
            raise ValueError(f'Source missing: {path}')
        fingerprints[name] = digest(path)
    destination = args.output_root.resolve() / start['run_id']
    if destination.exists():
        raise ValueError(f'Output already exists; will not overwrite: {destination}')
    for source in sources.values():
        if destination == source.resolve() or destination in source.resolve().parents:
            raise ValueError('Output must not contain any source file')
    print(f"Run: {start['run_id']}; matching scenario publishes: {matched}")
    print(f'Output: {destination}')
    if args.dry_run:
        print('DRY RUN: input checked; no files changed.')
        return
    destination.mkdir(parents=True, exist_ok=False)
    marker = destination / 'INCOMPLETE.txt'
    marker.write_text('Packaging did not finish. Do not use as a complete experiment.\n', encoding='utf-8')
    # Inputs are copied, never moved. On failure keep a clearly marked partial folder.
    for name, source in sources.items():
        shutil.copyfile(source, destination / name)
        if digest(destination/name) != fingerprints[name] or digest(source) != fingerprints[name]:
            raise ValueError(f'Source changed while packaging: {source}. Stop writers and use a fresh output root.')
    with (destination/'events.csv').open('w', encoding='utf-8', newline='') as target:
        writer = csv.DictWriter(target, fieldnames=fields)
        writer.writeheader()
        writer.writerows(selected)
    manifest = dict(
        run_id=start['run_id'], packaged_at_utc=datetime.now(timezone.utc).isoformat(),
        scenario_settings=start, run_result=end,
        phases=[r for r in records if r.get('event') in {'phase_start', 'phase_end'}],
        context_sha256=fingerprints, event_rows_in_time_slice=len(selected),
        matching_scenario_publishes=matched,
        enforcement_source_supplied=args.enforcement is not None,
        notes=[
            'broker.log and *-context files are full input snapshots and may include other runs.',
            'events.csv includes all clients within the start/end seconds, including boundary ambiguity.',
            'Not a per-message or exact per-phase join; repeated client IDs may include unrelated traffic.',
            'Ground-truth accepted count is broker acceptance, not subscriber delivery.',
            'No enforcement file supplied means not supplied, not proof that no actions occurred.',
            'Compare raw evidence and document exclusions before using this package for evaluation.'])
    (destination/'settings.json').write_text(json.dumps(manifest, indent=2), encoding='utf-8')
    (destination/'README.txt').write_text(
        'Experiment evidence package\n\n'
        'events.csv: approximate run time slice, all clients.\n'
        'events-context.csv and broker.log: full historical source snapshots.\n'
        'ground-truth.jsonl: original P2 scenario labels and acknowledgements.\n'
        'enforcement-context.jsonl: optional full controller audit, not time-filtered.\n'
        'settings.json: settings, summary, input hashes and interpretation limits.\n'
        'Fractional phase labels cannot be matched exactly to whole-second broker timestamps.\n',
        encoding='utf-8')
    marker.unlink()
    print('Packaged successfully; original files unchanged.')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--ground-truth', required=True, type=Path)
    parser.add_argument('--events', required=True, type=Path)
    parser.add_argument('--broker-log', type=Path, default=Path('broker/logs/dynsec.log'))
    parser.add_argument('--enforcement', type=Path, help='Optional full controller audit')
    parser.add_argument('--output-root', type=Path, default=Path('runs'))
    parser.add_argument('--dry-run', action='store_true')
    args = parser.parse_args()
    try:
        package(args)
        return 0
    except (OSError, ValueError, KeyError, TypeError) as exc:
        print(f'Error: {exc}')
        return 1


if __name__ == '__main__':
    raise SystemExit(main())
