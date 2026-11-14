"""Calibrate a normal-rate envelope, then evaluate it without broker enforcement."""
import argparse
from collections import Counter
import json
import math
from pathlib import Path
import platform
import time

from assign_splits import load_split, text_hash
from build_feature import FIELDS, write_outputs


def rate(row):
    value = float(row['publish_rate'])
    seconds = float(row['window_seconds'])
    count = str(row['publish_count'])
    if not row['username'] or not math.isfinite(value) or value < 0 \
            or not math.isfinite(seconds) or seconds <= 0 or not count.isdecimal() \
            or not math.isclose(value, int(count)/seconds, rel_tol=1e-9, abs_tol=1e-12):
        raise ValueError('Expected an account and a finite publishing rate consistent with count/duration')
    return value


def read_split(dataset, split, manifest):
    rows = load_split(dataset, split, manifest, FIELDS)
    for row in rows:
        rate(row)
    return rows


def calibrate(training, validation):
    maxima = []
    for split, rows in (('train', training), ('validation', validation)):
        current = {}
        if not rows:
            raise ValueError('Training and validation must both contain normal data')
        for row in rows:
            if row['label'] != 'normal' or row['split'] != split:
                raise ValueError('Calibration needs normal data from the train and validation splits')
            user = row['username']
            current[user] = max(current.get(user, 0.0), rate(row))
        maxima.append(current)
    training_max, validation_max = maxima
    if training_max.keys() != validation_max.keys():
        raise ValueError('Every account needs both training and normal validation data')
    return {
        user: dict(training_max_rate=training_max[user], validation_max_rate=validation_max[user],
                   threshold_rate=max(training_max[user], validation_max[user]))
        for user in sorted(training_max)
    }


def predict(rows, profiles):
    predictions = []
    for row in rows:
        value = rate(row)
        profile = profiles.get(row['username'])
        threshold = profile['threshold_rate'] if profile is not None else ''
        prediction = 'unsupported' if profile is None else (
            'abnormal' if value > threshold else 'normal')
        predictions.append(dict(row, threshold_rate=threshold, prediction=prediction))
    return predictions


def summarize(predictions):
    eligible = [r for r in predictions if r['label'] in {'normal', 'abnormal'}
                and r['prediction'] != 'unsupported']
    confusion = Counter((r['label'], r['prediction']) for r in eligible)
    tp, fn = confusion['abnormal', 'abnormal'], confusion['abnormal', 'normal']
    fp, tn = confusion['normal', 'abnormal'], confusion['normal', 'normal']

    def ratio(numerator, denominator):
        return numerator/denominator if denominator else None

    accounts = {}
    for user in sorted({r['username'] for r in predictions}):
        rows = [r for r in predictions if r['username'] == user]
        normal = [r for r in rows if r['label'] == 'normal' and r['prediction'] != 'unsupported']
        false_alerts = sum(r['prediction'] == 'abnormal' for r in normal)
        hours = sum(float(r['window_seconds']) for r in normal)/3600
        accounts[user] = dict(
            windows=len(rows), flagged_windows=sum(r['prediction'] == 'abnormal' for r in rows),
            unsupported_windows=sum(r['prediction'] == 'unsupported' for r in rows),
            labels=dict(Counter(r['label'] for r in rows)), normal_observed_hours=hours,
            false_positive_windows=false_alerts,
            false_positive_fraction=ratio(false_alerts, len(normal)),
            false_positive_windows_per_observed_hour=ratio(false_alerts, hours))
    return dict(
        windows=len(predictions), eligible_windows=len(eligible),
        excluded_label_counts=dict(Counter(r['label'] for r in predictions
                                           if r['label'] not in {'normal', 'abnormal'})),
        unsupported_windows=sum(r['prediction'] == 'unsupported' for r in predictions),
        confusion=dict(true_positive=tp, false_negative=fn, false_positive=fp, true_negative=tn),
        precision=ratio(tp, tp+fp), recall=ratio(tp, tp+fn), f1=ratio(2*tp, 2*tp+fp+fn),
        accuracy=ratio(tp+tn, len(eligible)), accounts=accounts)


def run(dataset, output):
    started = time.perf_counter()
    if (dataset/'INCOMPLETE.txt').exists():
        raise ValueError('Dataset export is incomplete')
    manifest_path = dataset/'split-manifest.json'
    manifest_text = manifest_path.read_text(encoding='utf-8-sig')
    manifest = json.loads(manifest_text)
    training = read_split(dataset, 'train', manifest)
    validation = read_split(dataset, 'validation', manifest)
    profiles = calibrate(training, validation)
    settings = dict(
        detector='rate_rule', feature='publish_rate', comparison='>', units='messages/second',
        calibration_policy='Maximum normal rate per account across training and validation; '
                           'zero calibration false-positive windows by construction.',
        window_seconds=manifest['window_seconds'], profiles=profiles,
        calibration_inputs={name: manifest['outputs'][f'{name}.csv']['sha256_lf']
                            for name in ('train', 'validation')},
        split_manifest_sha256_lf=text_hash(manifest_text),
        script_sha256_lf=text_hash(Path(__file__).read_text(encoding='utf-8-sig')),
        python_version=platform.python_version())
    output.mkdir(parents=True, exist_ok=False)
    incomplete = output/'INCOMPLETE.txt'
    incomplete.write_text('Baseline run did not finish. Do not use these results.\n', encoding='utf-8')
    # Freeze settings before reading test or development data.
    (output/'settings.json').write_text(json.dumps(settings, indent=2)+'\n', encoding='utf-8')
    reports, exports = {}, []
    for split in ('validation', 'test', 'development'):
        rows = validation if split == 'validation' else read_split(dataset, split, manifest)
        predictions = predict(rows, profiles)
        reports[split] = summarize(predictions)
        exports.append((output/f'{split}-predictions.csv',
                        FIELDS+['threshold_rate', 'prediction'], predictions))
    inputs = [manifest_path, *(dataset/f'{split}.csv' for split in ('train', 'validation', 'test', 'development'))]
    write_outputs(exports, inputs)
    report = dict(detector='rate_rule', splits=reports,
                  elapsed_seconds=time.perf_counter()-started,
                  limits=[
                      'Validation false positives are zero by calibration, not independent evidence.',
                      'Test data contains only normal windows; attack recall is undefined there.',
                      'Development contains one inspected attack episode, not a final independent test.',
                      'Boundary and unlabeled windows are scored but excluded from classification metrics.',
                      'Per-hour figures count flagged windows, not alert episodes.',
                      'Offline evaluation performs no enforcement or live latency measurement.'])
    (output/'metrics.json').write_text(json.dumps(report, indent=2, allow_nan=False)+'\n', encoding='utf-8')
    incomplete.unlink()
    return settings, report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--dataset', required=True, type=Path)
    parser.add_argument('--output', required=True, type=Path, help='New results directory')
    args = parser.parse_args()
    try:
        settings, report = run(args.dataset, args.output)
    except (OSError, ValueError, KeyError, TypeError) as exc:
        parser.exit(1, f'Error: {exc}\n')
    print(json.dumps(dict(profiles=settings['profiles'], results=report), indent=2, allow_nan=False))
    print(f'Results: {args.output}')
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
