"""Read the team's prepared windows without rewriting or repartitioning them."""
import csv
from collections import Counter
import io
import json
import math
from datetime import datetime, timezone

from assign_splits import text_hash
from build_feature import DEVICE_ACCOUNT_FIELDS, FULL_BROKER_FIELDS, device_filename
from package_experiment import stamp


def normal_partitions(reference):
    partitions = reference['normal_partitions']
    if reference.get('normal_split_method') != 'chronological_whole_recording':
        return partitions
    runs = reference['normal_runs']
    by_id = {r['run_id']: r for r in runs}
    if not runs or len(by_id) != len(runs):
        raise ValueError('Expected distinct normal recording IDs')
    normalized, assigned = {}, set()
    for split in ('train', 'validation', 'test'):
        part = partitions[split]
        ids = part['run_ids']
        if (not ids or len(set(ids)) != len(ids) or assigned.intersection(ids)
                or part['recording_count'] != len(ids) or set(ids)-by_id.keys()):
            raise ValueError('Whole normal recordings must belong to exactly one nonempty partition')
        selected = [by_id[run_id] for run_id in ids]
        if (any(r['split'] != split for r in selected) or
                Counter(r['session_kind'] for r in selected) != Counter(part['session_counts'])):
            raise ValueError('Normal recording assignments or session counts differ from their reference')
        specs = []
        for run in selected:
            first = math.ceil(stamp(run['start_utc']).timestamp()/5)*5
            end = math.floor(stamp(run['end_utc']).timestamp()/5)*5
            if run['window_count'] <= 0 or (end-first)/5 != run['window_count']:
                raise ValueError('Normal recording count does not span its complete five-second windows')
            specs.append(dict(run_id=run['run_id'], window_count=run['window_count'],
                first_window_utc=datetime.fromtimestamp(first,timezone.utc).isoformat(),
                end_utc=datetime.fromtimestamp(end,timezone.utc).isoformat()))
        normalized[split] = {**part, 'runs': specs}
        assigned.update(ids)
    if assigned != by_id.keys():
        raise ValueError('Every normal recording must be assigned to a partition')
    ordered = [r for split in ('train', 'validation', 'test') for r in normalized[split]['runs']]
    if any(stamp(a['end_utc']) > stamp(b['first_window_utc']) for a,b in zip(ordered,ordered[1:])):
        raise ValueError('Normal recording references overlap or are not chronological')
    return normalized


def load_prepared_split(dataset, split, scope, reference):
    if scope not in {'device', 'broker'} or split not in {'train', 'validation', 'test', 'development'}:
        raise ValueError('Expected device/broker scope and train/validation/test/development split')
    if reference['window_seconds'] != 5:
        raise ValueError('Prepared training requires five-second windows')
    partitions = normal_partitions(reference)
    whole_sessions = reference.get('normal_split_unit') == 'recording' or \
        reference.get('normal_split_method') == 'chronological_whole_recording'
    if whole_sessions:
        declared = [run for name in ('train', 'validation', 'test') for run in partitions[name]['runs']]
        normal_ids = {r['run_id'] for r in declared}
        if len(normal_ids) != len(declared) or any(not partitions[name]['runs'] or
                sum(r['window_count'] for r in partitions[name]['runs']) != partitions[name]['window_count']
                for name in ('train', 'validation', 'test')):
            raise ValueError('Whole normal recordings must belong to exactly one nonempty partition')
    else:
        normal_ids = {reference['normal_run_id']}
    folder = dataset/{'development': 'test-attack', 'test': 'test-normal'}.get(split, split)
    paths = sorted((folder/'per-device').glob('*.csv')) if scope == 'device' else [folder/'broker-features.csv']
    if not paths:
        raise ValueError(f'No prepared device files in {folder}')
    base = DEVICE_ACCOUNT_FIELDS if scope == 'device' else FULL_BROKER_FIELDS
    novelty = 'new_topic_count' if scope == 'device' else 'new_client_count'
    evaluations = reference.get('evaluation_runs')
    if evaluations is not None:
        expected_runs = {r['run_id']: r for r in evaluations}
        if not evaluations or len(expected_runs) != len(evaluations) or normal_ids.intersection(expected_runs):
            raise ValueError('Expected distinct evaluation runs separate from normal training')
    else:
        expected_runs = {reference.get('evaluation_run_id'): {}}
    rows, fields, inputs, seen, groups = [], None, {}, set(), set()
    missing = 0
    for path in paths:
        if not path.resolve().is_relative_to(dataset.resolve()):
            raise ValueError('Prepared files must stay within the dataset directory')
        text = path.read_text(encoding='utf-8-sig')
        inputs[path.relative_to(dataset).as_posix()] = text_hash(text)
        reader = csv.DictReader(io.StringIO(text))
        current_fields = reader.fieldnames
        if current_fields not in (base+[novelty], base+['capture_status', novelty]):
            raise ValueError(f'Unexpected prepared schema: {path}')
        if fields is not None and fields != current_fields:
            raise ValueError('All device files in a partition must use the same schema')
        fields = current_fields
        current = list(reader)
        if not current:
            raise ValueError(f'Empty prepared file: {path}')
        if scope == 'device':
            identities = {(r['username'], r['client_id']) for r in current}
            if len(identities) != 1:
                raise ValueError('Each device file must contain one account/client pair')
            user, client = identities.pop()
            if not user or not client or user in groups or device_filename(client) != path.name:
                raise ValueError('Expected distinct accounts and matching device filenames')
            groups.add(user)
        if split != 'development':
            partition = partitions[split]
            if len(current) != partition['window_count'] or any(
                stamp(current[index][column]) != stamp(partition[key])
                for index, column, key in ((0, 'window_start_utc', 'first_window_utc'),
                                           (-1, 'window_end_utc', 'end_utc'))
            ):
                raise ValueError(f'Prepared partition differs from its reference: {path}')
            if whole_sessions:
                selected_runs = {r['run_id']: r for r in partition['runs']}
                if Counter(r['run_id'] for r in current) != Counter(
                        {run_id: spec['window_count'] for run_id, spec in selected_runs.items()}):
                    raise ValueError(f'Normal run counts differ from their reference: {path}')
                for run_id, spec in selected_runs.items():
                    run_rows = [r for r in current if r['run_id'] == run_id]
                    if any(stamp(run_rows[index][column]) != stamp(spec[key]) for index, column, key in
                           ((0, 'window_start_utc', 'first_window_utc'), (-1, 'window_end_utc', 'end_utc'))):
                        raise ValueError(f'Normal run bounds differ from their reference: {path}')
        elif evaluations is not None:
            if Counter(r['run_id'] for r in current) != Counter(
                    {run_id: spec['window_count'] for run_id, spec in expected_runs.items()}):
                raise ValueError(f'Evaluation run counts differ from their reference: {path}')
        previous_ends = {}
        for row in current:
            begin, end = stamp(row['window_start_utc']), stamp(row['window_end_utc'])
            allowed_runs = expected_runs if split == 'development' else (
                selected_runs if whole_sessions else normal_ids)
            expected_split = 'test' if split == 'development' else split
            run_id = row['run_id']
            identity = (run_id, row.get('username', 'broker'), begin)
            if (run_id not in allowed_runs or row['split'] != expected_split
                    or float(row['window_seconds']) != 5 or (end-begin).total_seconds() != 5 or begin.timestamp()%5 != 0
                    or (run_id in previous_ends and begin < previous_ends[run_id]) or identity in seen
                    or row['label'] not in {'normal', 'abnormal', 'unlabeled', 'boundary'}
                    or (split != 'development' and row['label'] != 'normal')):
                raise ValueError(f'Invalid, overlapping or duplicate prepared window: {path}')
            if split == 'development' and evaluations is not None \
                    and row['scenario_type'] != expected_runs[run_id]['scenario_type']:
                raise ValueError('Evaluation scenario differs from its reference')
            previous_ends[run_id] = end
            seen.add(identity)
            if scope == 'device':
                sessions = json.loads(row['session_ids'])
                if not isinstance(sessions, list) or any(not isinstance(s, str) or not s for s in sessions) \
                        or len(set(sessions)) != len(sessions):
                    raise ValueError('Expected a JSON list of distinct session IDs')
            status = row.get('capture_status', 'complete')
            if status not in {'complete', 'missing'}:
                raise ValueError('Unknown capture status')
            if status == 'missing':
                missing += 1
                continue
            rows.append(row)
    if not rows:
        raise ValueError('No usable prepared windows remain after capture filtering')
    return rows, fields, inputs, missing
