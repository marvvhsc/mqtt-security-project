"""Fit normal-only Isolation Forest profiles and compare them with the rate rule."""
import argparse
from collections import Counter
from importlib.metadata import version
import hashlib
import json
import math
from pathlib import Path
import pickle
import platform
import time

from sklearn.ensemble import IsolationForest

from assign_splits import text_hash
from build_feature import FIELDS, write_outputs
from rule_baseline import calibrate, predict as rule_predict, rate, read_split, summarize


PARAMETERS = dict(n_estimators=100, max_samples='auto', contamination='auto',
                  random_state=42, n_jobs=1)


def anomaly_scores(model, values):
    scores = (-model.score_samples([[value] for value in values])).tolist()
    if not all(math.isfinite(score) for score in scores):
        raise ValueError('Isolation Forest returned a non-finite score')
    return scores


def fit_profiles(training, validation):
    # Reuse the normal/split/account checks and calibrate the comparison rule.
    rules = calibrate(training, validation)
    models, profiles = {}, {}
    for user in rules:
        train = [rate(row) for row in training if row['username'] == user]
        valid = [rate(row) for row in validation if row['username'] == user]
        model = IsolationForest(**PARAMETERS).fit([[value] for value in train])
        train_scores, valid_scores = anomaly_scores(model, train), anomaly_scores(model, valid)
        models[user] = model
        profiles[user] = dict(
            training_windows=len(train), validation_windows=len(valid),
            training_rate_counts=[dict(publish_rate=value, windows=count)
                                  for value, count in sorted(Counter(train).items())],
            training_score_range=[min(train_scores), max(train_scores)],
            validation_score_range=[min(valid_scores), max(valid_scores)],
            threshold_score=max(valid_scores), default_threshold_score=float(-model.offset_))
    return models, profiles, rules


def predict(rows, models, profiles):
    values = [rate(row) for row in rows]
    predictions = [dict(row, anomaly_score='', threshold_score='', prediction='unsupported',
                        default_prediction='unsupported') for row in rows]
    if models.keys() != profiles.keys():
        raise ValueError('Models and thresholds must cover the same accounts')
    for user, model in models.items():
        indices = [i for i, row in enumerate(rows) if row['username'] == user]
        if not indices:
            continue
        threshold = profiles[user]['threshold_score']
        default = profiles[user]['default_threshold_score']
        if not math.isfinite(threshold) or not math.isfinite(default):
            raise ValueError('Expected finite score thresholds')
        scores = anomaly_scores(model, [values[i] for i in indices])
        for i, score in zip(indices, scores):
            predictions[i].update(
                anomaly_score=score, threshold_score=threshold,
                prediction='abnormal' if score > threshold else 'normal',
                default_prediction='abnormal' if score > default else 'normal')
    return predictions


def score_summary(predictions):
    summary = {}
    for user in sorted({row['username'] for row in predictions}):
        summary[user] = {}
        for label in sorted({row['label'] for row in predictions if row['username'] == user}):
            scores = [row['anomaly_score'] for row in predictions
                      if row['username'] == user and row['label'] == label
                      and row['prediction'] != 'unsupported']
            if scores:
                summary[user][label] = dict(windows=len(scores), minimum=min(scores),
                                           maximum=max(scores), unique_scores=sorted(set(scores)))
    return summary


def run(dataset, output):
    started = time.perf_counter()
    if (dataset/'INCOMPLETE.txt').exists():
        raise ValueError('Dataset export is incomplete')
    manifest_path = dataset/'split-manifest.json'
    manifest_text = manifest_path.read_text(encoding='utf-8-sig')
    manifest = json.loads(manifest_text)
    training = read_split(dataset, 'train', manifest)
    validation = read_split(dataset, 'validation', manifest)
    fitting_started = time.perf_counter()
    models, profiles, rules = fit_profiles(training, validation)
    fitting_seconds = time.perf_counter()-fitting_started
    settings = dict(
        detector='isolation_forest', features=['publish_rate'], preprocessing='none',
        score='-score_samples', comparison='>', parameters=PARAMETERS,
        calibration_policy='Maximum normal validation score per account; '
                           'zero validation false-positive windows by construction.',
        window_seconds=manifest['window_seconds'], profiles=profiles, rule_profiles=rules,
        calibration_inputs={name: manifest['outputs'][f'{name}.csv']['sha256_lf']
                            for name in ('train', 'validation')},
        split_manifest_sha256_lf=text_hash(manifest_text),
        script_sha256_lf=text_hash(Path(__file__).read_text(encoding='utf-8-sig')),
        python_version=platform.python_version(),
        packages={name: version(name) for name in
                  ('scikit-learn', 'numpy', 'scipy', 'joblib', 'threadpoolctl')})
    output.mkdir(parents=True, exist_ok=False)
    incomplete = output/'INCOMPLETE.txt'
    incomplete.write_text('Training run did not finish. Do not use these results.\n', encoding='utf-8')
    model_path = output/'models.pkl'
    model_path.write_bytes(pickle.dumps(models, protocol=pickle.HIGHEST_PROTOCOL))
    settings['models_sha256'] = hashlib.sha256(model_path.read_bytes()).hexdigest()
    # Freeze fitted models and thresholds before reading test/development data.
    (output/'settings.json').write_text(json.dumps(settings, indent=2, allow_nan=False)+'\n', encoding='utf-8')
    # Only reload the trusted model file this run just created.
    reloaded = pickle.loads(model_path.read_bytes())
    reports, exports = {}, []
    for split in ('validation', 'test', 'development'):
        rows = validation if split == 'validation' else read_split(dataset, split, manifest)
        predictions = predict(rows, models, profiles)
        if predictions != predict(rows, reloaded, profiles):
            raise ValueError('Reloaded models changed scores or predictions')
        baseline = rule_predict(rows, rules)
        defaults = [dict(row, prediction=row['default_prediction']) for row in predictions]
        reports[split] = dict(isolation_forest=summarize(predictions),
                              rule_baseline=summarize(baseline),
                              isolation_forest_default=summarize(defaults),
                              scores=score_summary(predictions))
        for row, rule in zip(predictions, baseline):
            row.update(rule_threshold_rate=rule['threshold_rate'], rule_prediction=rule['prediction'])
        exports.append((output/f'{split}-predictions.csv', FIELDS+[
            'anomaly_score', 'threshold_score', 'prediction', 'default_prediction',
            'rule_threshold_rate', 'rule_prediction'], predictions))
    inputs = [manifest_path, *(dataset/f'{split}.csv' for split in ('train', 'validation', 'test', 'development'))]
    write_outputs(exports, inputs)
    report = dict(detector='isolation_forest', splits=reports,
                  fit_and_calibration_seconds=fitting_seconds,
                  elapsed_seconds=time.perf_counter()-started, reload_predictions_identical=True,
                  limits=[
                      'Only publishing rate is a model input; each known account has its own profile.',
                      'Validation false positives are zero by calibration, not independent evidence.',
                      'Test contains only normal windows; development is one inspected attack episode.',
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
    print(json.dumps(dict(profiles=settings['profiles'], results={
        split: {detector: result[detector]['confusion'] for detector in
                ('isolation_forest', 'rule_baseline', 'isolation_forest_default')}
        for split, result in report['splits'].items()},
        elapsed_seconds=report['elapsed_seconds']), indent=2, allow_nan=False))
    print(f'Results: {args.output}')
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
