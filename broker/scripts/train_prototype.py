"""Compare offline feature-limit rules, Isolation Forest, LOF and One-Class SVM."""
import argparse
from importlib.metadata import version
import json
import math
from pathlib import Path
import pickle
import platform
import time
import warnings

from sklearn.ensemble import IsolationForest
from sklearn.neighbors import LocalOutlierFactor
from sklearn.pipeline import make_pipeline
from sklearn.preprocessing import StandardScaler
from sklearn.svm import OneClassSVM

from assign_splits import feature_fields, load_split, text_hash
from build_feature import FIELDS, write_outputs
from isolation_forest import PARAMETERS as FOREST_PARAMETERS
from prepared_training import load_prepared_split
from package_experiment import stamp
from rule_baseline import calibrate, rate, summarize


FEATURES = FIELDS[7:16]+['publish_peak_1s', 'unexpected_topic_count', 'connection_rejected_count']
PREPARED_DEVICE_FEATURES = ['publish_rate', 'connect_count', 'disconnect_count',
                            'publish_denied_count', 'unexpected_topic_count']
DEFAULT_FEATURES = {'device': ['publish_rate', 'connect_count'],
                    'broker': ['publish_rate', 'publish_peak_1s', 'connect_count', 'disconnect_count',
                               'publish_denied_count', 'connection_rejected_count'],
                    'selected_broker': ['publish_rate', 'connect_count']}
DEVICE_FEATURES = {user: PREPARED_DEVICE_FEATURES+['payload_size_mean']
                   for user in ('motion_sensor', 'smart_plug')}
DETECTORS = ('upper_rule', 'isolation_forest', 'local_outlier_factor', 'one_class_svm')
LOF_PARAMETERS = dict(n_neighbors=20, novelty=True, contamination='auto', n_jobs=1)
SVM_PARAMETERS = dict(kernel='rbf', gamma='scale', nu=0.01, max_iter=100000)


def profile_features(features, user):
    return features[user] if isinstance(features, dict) else features


def default_device_features(training):
    return {user: list(DEVICE_FEATURES.get(user, PREPARED_DEVICE_FEATURES))
            for user in sorted({row['username'] for row in training})}


def feature_values(rows, features):
    if not features or len(set(features)) != len(features) or set(features)-set(FEATURES):
        raise ValueError(f'Choose distinct measurement columns from: {", ".join(FEATURES)}')
    values = [[float(row[name]) for name in features] for row in rows]
    for vector in values:
        for name, value in zip(features, vector):
            if not math.isfinite(value) or value < 0:
                raise ValueError(f'Expected a finite nonnegative measurement: {name}')
            if (name.endswith('_count') or name in {'payload_bytes_total', 'publish_peak_1s'}) and not value.is_integer():
                raise ValueError(f'Expected an integer measurement: {name}')
    return values


def account_rows(rows, scope):
    if scope not in DEFAULT_FEATURES:
        raise ValueError('Unknown training scope')
    # Reuse account-based validation/metrics internally; exports retain the original schema.
    return rows if scope == 'device' else [dict(row, username=scope) for row in rows]


def anomaly_scores(model, values):
    scores = (-model.score_samples(values)).tolist()
    if len(scores) != len(values) or not all(math.isfinite(score) for score in scores):
        raise ValueError('Detector returned an invalid anomaly score')
    return scores


def score_cutoff(scores, allowed_false_positive_fraction=0.0):
    if (not scores or not math.isfinite(allowed_false_positive_fraction)
            or not 0 <= allowed_false_positive_fraction < 1
            or any(not math.isfinite(s) for s in scores)):
        raise ValueError('Expected finite scores and a false-positive fraction in [0, 1)')
    allowed = math.floor(len(scores)*allowed_false_positive_fraction)
    # Strict score > cutoff keeps ties together and never exceeds the allowance.
    return sorted(scores)[len(scores)-allowed-1]


def fit_profiles(training, validation, features, scope):
    training, validation = account_rows(training, scope), account_rows(validation, scope)
    rate_profiles = calibrate(training, validation)
    if isinstance(features, dict) and features.keys() != rate_profiles.keys():
        raise ValueError('Feature lists must cover exactly the training profiles')
    models, profiles = {}, {}
    for user in rate_profiles:
        selected = profile_features(features, user)
        train = feature_values([row for row in training if row['username'] == user], selected)
        valid = feature_values([row for row in validation if row['username'] == user], selected)
        if len(train) <= LOF_PARAMETERS['n_neighbors']:
            raise ValueError('LOF needs at least 21 normal training windows per profile')
        thresholds = {name: max(vector[i] for vector in train+valid)
                      for i, name in enumerate(selected)}
        profile = dict(features=list(selected), training_windows=len(train), validation_windows=len(valid),
                       training_feature_ranges={name: [min(v[i] for v in train), max(v[i] for v in train)]
                                                for i, name in enumerate(selected)},
                       rule_upper_limits=thresholds, models={})
        models[user] = {}
        for name, model in (
            ('isolation_forest', IsolationForest(**FOREST_PARAMETERS)),
            ('local_outlier_factor', make_pipeline(StandardScaler(), LocalOutlierFactor(**LOF_PARAMETERS))),
            ('one_class_svm', make_pipeline(StandardScaler(), OneClassSVM(**SVM_PARAMETERS))),
        ):
            started = time.perf_counter()
            with warnings.catch_warnings(record=True) as caught:
                warnings.simplefilter('always')
                model.fit(train)
                if name == 'one_class_svm' and model.named_steps['oneclasssvm'].fit_status_ != 0:
                    raise ValueError(f'One-Class SVM did not converge for {user}')
                # LOF novelty scores apply to unseen windows, never its training rows.
                scores = anomaly_scores(model, valid)
            models[user][name] = model
            profile['models'][name] = dict(
                threshold_score=score_cutoff(scores), validation_score_range=[min(scores), max(scores)],
                fit_and_calibration_seconds=time.perf_counter()-started,
                warnings=list(dict.fromkeys(str(w.message) for w in caught)))
        profiles[user] = profile
    return models, profiles


def predict(rows, models, profiles, features, scope):
    normalized = account_rows(rows, scope)
    for row in normalized:
        rate(row)
    if models.keys() != profiles.keys():
        raise ValueError('Models and thresholds must cover the same profiles')
    predictions = []
    for original, row in zip(rows, normalized):
        result = dict(original, profile_id=row['username'], upper_rule_prediction='unsupported',
                      exceeded_rule_features='')
        for name in DETECTORS[1:]:
            result.update({f'{name}_score': '', f'{name}_threshold': '', f'{name}_prediction': 'unsupported'})
        predictions.append(result)
    for user, profile in profiles.items():
        indices = [i for i, row in enumerate(normalized) if row['username'] == user]
        if not indices:
            continue
        selected = profile_features(features, user)
        if 'features' in profile and profile['features'] != selected:
            raise ValueError('Prediction feature order differs from the fitted profile')
        values = feature_values([rows[i] for i in indices], selected)
        for i, vector in zip(indices, values):
            exceeded = [name for name, value in zip(selected, vector)
                        if value > profile['rule_upper_limits'][name]]
            predictions[i].update(upper_rule_prediction='abnormal' if exceeded else 'normal',
                                  exceeded_rule_features='|'.join(exceeded))
        for name in DETECTORS[1:]:
            if name not in models[user] and name not in profile['models']:
                continue  # Older saved profiles predate One-Class SVM.
            scores = anomaly_scores(models[user][name], values)
            threshold = profile['models'][name]['threshold_score']
            if not math.isfinite(threshold):
                raise ValueError('Expected a finite score threshold')
            for i, score in zip(indices, scores):
                predictions[i].update({f'{name}_score': score, f'{name}_threshold': threshold,
                    f'{name}_prediction': 'abnormal' if score > threshold else 'normal'})
    return predictions


def metrics(predictions):
    reports = {}
    for detector in DETECTORS:
        report = summarize([dict(row, username=row['profile_id'], prediction=row[f'{detector}_prediction'])
                            for row in predictions])
        report['profiles'] = report.pop('accounts')
        reports[detector] = report
    return reports


def run(dataset, output, features=None, scope=None):
    started = time.perf_counter()
    if output.exists():
        raise FileExistsError(f'Results directory already exists: {output}')
    if (dataset/'INCOMPLETE.txt').exists():
        raise ValueError('Dataset export is incomplete')
    prepared = (dataset/'novelty-reference.json').exists()
    manifest_name = 'novelty-reference.json' if prepared else 'split-manifest.json'
    manifest_text = (dataset/manifest_name).read_text(encoding='utf-8-sig')
    manifest = json.loads(manifest_text)
    if prepared:
        scope = scope or 'device'
        if scope not in {'device', 'broker'}:
            raise ValueError('Prepared datasets need device or broker scope')
        partitions = [manifest['normal_partitions'][s] for s in ('train', 'validation', 'test')]
        if any(stamp(a['end_utc']) > stamp(b['first_window_utc']) for a, b in zip(partitions, partitions[1:])):
            raise ValueError('Prepared partition reference overlaps')
    else:
        declared_scope = manifest.get('scope', 'device')
        if scope is not None and scope != declared_scope:
            raise ValueError('Scope differs from the legacy split manifest')
        scope = declared_scope
    input_hashes = {manifest_name: text_hash(manifest_text)}
    excluded_missing = {}

    def read(split):
        if prepared:
            rows, fields, hashes, missing = load_prepared_split(dataset, split, scope, manifest)
            input_hashes.update(hashes)
            excluded_missing[split] = missing
        else:
            fields = feature_fields(scope)
            rows = load_split(dataset, split, manifest, fields)
            input_hashes[f'{split}.csv'] = manifest['outputs'][f'{split}.csv']['sha256_lf']
            excluded_missing[split] = 0
        return rows, fields

    training, _ = read('train')
    validation, validation_fields = read('validation')
    if features is None:
        features = default_device_features(training) if prepared and scope == 'device' else list(DEFAULT_FEATURES[scope])
    elif not isinstance(features, dict):
        features = list(features)
    if prepared and max(stamp(r['window_end_utc']) for r in training) > min(
            stamp(r['window_start_utc']) for r in validation):
        raise ValueError('Training and validation windows overlap')
    models, profiles = fit_profiles(training, validation, features, scope)
    settings = dict(
        prototype=True, scope=scope, features=features, window_seconds=manifest['window_seconds'],
        dataset_layout='prepared' if prepared else 'legacy',
        coverage={'device': 'Accounts in the device CSV', 'broker': 'Recorded broker event totals',
                  'selected_broker': 'Selected-device aggregate only; not complete whole-broker coverage'}[scope],
        score='-score_samples', comparison='>',
        model_calibration='Maximum normal validation score per profile; zero validation false positives by construction',
        rule_calibration='Upper limit per feature/profile from normal training and validation; flag if any limit is exceeded',
        preprocessing=dict(isolation_forest='none', local_outlier_factor='StandardScaler fitted on training only',
                           one_class_svm='StandardScaler fitted on training only'),
        parameters=dict(isolation_forest=FOREST_PARAMETERS, local_outlier_factor=LOF_PARAMETERS,
                        one_class_svm=SVM_PARAMETERS),
        profiles=profiles, split_manifest_sha256_lf=text_hash(manifest_text),
        calibration_inputs=dict(input_hashes), excluded_missing_windows=dict(excluded_missing),
        source_sha256_lf={name: text_hash(Path(__file__).with_name(name).read_text(encoding='utf-8-sig'))
                          for name in ('train_prototype.py', 'prepared_training.py', 'assign_splits.py',
                                       'rule_baseline.py', 'isolation_forest.py')},
        python_version=platform.python_version(),
        packages={name: version(name) for name in ('scikit-learn', 'numpy', 'scipy')})
    output.mkdir(parents=True, exist_ok=False)
    incomplete = output/'INCOMPLETE.txt'
    incomplete.write_text('Prototype run did not finish. Do not use these results.\n', encoding='utf-8')
    model_path = output/'models.pkl'
    model_path.write_bytes(pickle.dumps(models, protocol=pickle.HIGHEST_PROTOCOL))
    # Freeze fitted models, scaling and thresholds before opening development data.
    (output/'settings.json').write_text(json.dumps(settings, indent=2, allow_nan=False)+'\n', encoding='utf-8')
    reloaded = pickle.loads(model_path.read_bytes())  # Only our own trusted output.
    reports, reports_by_run, exports = {}, {}, []
    extras = ['profile_id', 'upper_rule_prediction', 'exceeded_rule_features']+[
        f'{name}_{suffix}' for name in DETECTORS[1:] for suffix in ('score', 'threshold', 'prediction')]
    for split in ('validation', 'development'):
        rows, fields = (validation, validation_fields) if split == 'validation' else read(split)
        predictions = predict(rows, models, profiles, features, scope)
        if predictions != predict(rows, reloaded, profiles, features, scope):
            raise ValueError('Reloaded models changed scores or predictions')
        reports[split] = metrics(predictions)
        if split == 'development':
            reports_by_run = {run_id: dict(
                scenario_type=next(r['scenario_type'] for r in predictions if r['run_id'] == run_id),
                detectors=metrics([r for r in predictions if r['run_id'] == run_id]))
                for run_id in sorted({r['run_id'] for r in predictions})}
        exports.append((output/f'{split}-predictions.csv', fields+extras, predictions))
    inputs = [dataset/name for name in input_hashes]
    if any(text_hash((dataset/name).read_text(encoding='utf-8-sig')) != digest
           for name, digest in input_hashes.items()):
        raise ValueError('Input files changed during training')
    write_outputs(exports, inputs)
    report = dict(splits=reports, elapsed_seconds=time.perf_counter()-started,
                  development_by_run=reports_by_run,
                  input_hashes_sha256_lf=input_hashes, excluded_missing_windows=excluded_missing,
                  inputs_unchanged=True, reload_predictions_identical=True,
                  limits=[
                      'Prototype only. No live scoring, enforcement or attack-type attribution.',
                      'Validation false positives are zero by construction, not independent evidence.',
                      'Attack exports are evaluated as development data; normal test files are not read.',
                      'Boundary/unlabeled windows are scored but excluded from classification metrics.',
                      'False-positive rates count windows, not separate alert incidents.',
                      'Rules detect high values only; they do not diagnose idle connections or payload meaning.',
                      'Recorded broker totals do not establish complete observability of every attack.',
                      'Normal partitions contain separate whole recordings.'
                      if manifest.get('normal_split_unit') == 'recording' or
                      manifest.get('normal_split_method') == 'chronological_whole_recording' else
                      'Prepared normal partitions share an archived recording and can cross sessions.'])
    (output/'metrics.json').write_text(json.dumps(report, indent=2, allow_nan=False)+'\n', encoding='utf-8')
    incomplete.unlink()
    return settings, report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--dataset', required=True, type=Path, help='Prepared splits or legacy pilot directory')
    parser.add_argument('--output', required=True, type=Path, help='New results directory')
    parser.add_argument('--scope', choices=('device', 'broker'), help='Prepared input scope; defaults to device')
    parser.add_argument('--features', nargs='+', choices=FEATURES, help='Override scoped defaults, e.g. publish_rate')
    args = parser.parse_args()
    try:
        settings, report = run(args.dataset, args.output, args.features, args.scope)
    except (OSError, ValueError, KeyError, TypeError) as exc:
        parser.exit(1, f'Error: {exc}\n')
    print(json.dumps(dict(scope=settings['scope'], features=settings['features'],
        results={split: {name: data[name]['confusion'] for name in DETECTORS}
                 for split, data in report['splits'].items()},
        elapsed_seconds=report['elapsed_seconds']), indent=2, allow_nan=False))
    print(f'Results: {args.output}')
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
