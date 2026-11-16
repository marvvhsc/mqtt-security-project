"""Score saved device windows with frozen detector settings and export alerts.

Default: export only. --apply explicitly invokes enforce.py for fresh abnormal
windows. This is a batch handoff, not a continuous log/feature monitoring service.
Labels are never used to decide whether to alert. No model is trained here.
"""
import argparse
import csv
from datetime import datetime, timezone
import getpass
import hashlib
import json
import math
import os
from pathlib import Path
import pickle
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[2]
DETECTORS = ('upper_rule', 'isolation_forest', 'local_outlier_factor', 'one_class_svm')


def timestamp(value):
    result = datetime.fromisoformat(value.replace('Z', '+00:00'))
    if result.tzinfo is None:
        raise ValueError('Window timestamps must include a timezone')
    return result.astimezone(timezone.utc)


def score_rows(rows, profiles, detector, allowed, models=None):
    """Match train_prototype.py score direction and strict > cutoff."""
    predictions = []
    seen = set()
    for row in rows:
        user = row.get('username')
        if user not in allowed or user == 'admin':
            raise ValueError(f'Unsupported device account: {user!r}; broker-wide rows cannot target an account')
        if row.get('capture_status') != 'complete':
            raise ValueError('Only explicitly complete capture windows can be scored')
        profile = profiles.get(user)
        if not profile:
            raise ValueError(f'No frozen profile for {user}')
        begin, end = timestamp(row['window_start_utc']), timestamp(row['window_end_utc'])
        if end <= begin:
            raise ValueError('Window end must follow start')
        key = (row['run_id'], user, begin, end)
        if key in seen:
            raise ValueError('Duplicate account window in feature input')
        seen.add(key)
        features = profile['features']
        values = [float(row[name]) for name in features]
        if not features or any(not math.isfinite(v) or v < 0 for v in values):
            raise ValueError('Features must be finite, nonnegative measurements')
        if detector == 'upper_rule':
            limits = [float(profile['rule_upper_limits'][name]) for name in features]
            if any(not math.isfinite(v) or v < 0 for v in limits):
                raise ValueError('Invalid frozen rule limits')
            exceeded = [name for name, value, limit in zip(features, values, limits) if value > limit]
            score = threshold = None
            abnormal = bool(exceeded)
            reason = 'Rule limits exceeded: ' + ', '.join(exceeded) if abnormal else 'Within frozen rule limits'
        else:
            if models is None:
                raise ValueError('ML detector requires saved models')
            score = float(-models[user][detector].score_samples([values])[0])
            threshold = float(profile['models'][detector]['threshold_score'])
            if not math.isfinite(score) or not math.isfinite(threshold):
                raise ValueError('Non-finite model score or cutoff')
            abnormal = score > threshold
            reason = f'{detector} score {score:.8g}; cutoff {threshold:.8g}'
        predictions.append(dict(run_id=row['run_id'], username=user,
                                window_start_utc=begin.isoformat(), window_end_utc=end.isoformat(),
                                detector=detector, prediction='abnormal' if abnormal else 'normal',
                                score=score, threshold=threshold, reason=reason))
    return predictions


def make_alerts(predictions):
    # One account restriction per invocation, using its latest flagged window.
    latest = {}
    for row in predictions:
        if row['prediction'] == 'abnormal':
            old = latest.get(row['username'])
            if old is None or timestamp(row['window_end_utc']) > timestamp(old['window_end_utc']):
                latest[row['username']] = row
    return [dict(action='disable', username=user, reason=row['reason'],
                 detector=row['detector'], run_id=row['run_id'],
                 window_end_utc=row['window_end_utc'],
                 abnormal_windows=sum(p['prediction'] == 'abnormal' and p['username'] == user
                                      for p in predictions))
            for user, row in sorted(latest.items())]


def validate_fresh(alerts, max_age, now=None):
    now = now or datetime.now(timezone.utc)
    for alert in alerts:
        age = (now - timestamp(alert['window_end_utc'])).total_seconds()
        if age < 0 or age > max_age:
            raise ValueError('Refusing to apply historical/future alerts. Export for review or generate fresh windows.')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--features', type=Path, required=True)
    parser.add_argument('--detector', choices=DETECTORS, required=True,
                        help='Explicit choice; no final team model is assumed')
    parser.add_argument('--calibration', type=Path, default=ROOT/'models/full/device/calibration.json')
    parser.add_argument('--models', type=Path, default=ROOT/'models/full/device/models.pkl')
    parser.add_argument('--calibration-profile', choices=('zero', 'small'), default='zero')
    parser.add_argument('--registry', type=Path, default=ROOT/'broker/config/device-registry.json')
    parser.add_argument('--output', type=Path, required=True, help='New directory; existing output is refused')
    parser.add_argument('--apply', action='store_true', help='Send fresh alerts to enforce.py on local broker')
    parser.add_argument('--port', type=int, default=1885)
    parser.add_argument('--max-age-seconds', type=float, default=30)
    args = parser.parse_args()
    try:
        if args.output.exists():
            raise ValueError('Output already exists; use a new directory')
        if not 1 <= args.port <= 65535 or not math.isfinite(args.max_age_seconds) or args.max_age_seconds <= 0:
            raise ValueError('Invalid port or maximum alert age')
        allowed = {d['username'] for d in json.loads(args.registry.read_text(encoding='utf-8-sig'))['devices']}
        calibration_bytes = args.calibration.read_bytes()
        profiles = json.loads(calibration_bytes.decode('utf-8-sig'))[args.calibration_profile]
        models = None
        if args.detector != 'upper_rule':
            # Repository model artifacts are trusted local inputs. Never use an
            # untrusted pickle. Use the project's pinned training environment.
            models = pickle.loads(args.models.read_bytes())
        with args.features.open(encoding='utf-8-sig', newline='') as source:
            rows = list(csv.DictReader(source))
        if not rows:
            raise ValueError('Feature input is empty')
        predictions = score_rows(rows, profiles, args.detector, allowed, models)
        alerts = make_alerts(predictions)
        if args.apply:
            validate_fresh(alerts, args.max_age_seconds)
        args.output.mkdir(parents=True, exist_ok=False)
        marker = args.output/'INCOMPLETE.txt'
        marker.write_text('Handoff did not complete; inspect before retrying.\n')
        with (args.output/'predictions.jsonl').open('w', encoding='utf-8') as target:
            for row in predictions:
                target.write(json.dumps(row, allow_nan=False)+'\n')
        alert_paths = []
        for i, alert in enumerate(alerts, 1):
            path = args.output/f'alert-{i:02d}.json'
            path.write_text(json.dumps(alert, indent=2, allow_nan=False)+'\n', encoding='utf-8')
            alert_paths.append(path)
        metadata = dict(detector=args.detector, calibration_profile=args.calibration_profile,
                        calibration_sha256=hashlib.sha256(calibration_bytes).hexdigest(),
                        feature_sha256=hashlib.sha256(args.features.read_bytes()).hexdigest(),
                        mode='apply' if args.apply else 'export_only', windows=len(predictions),
                        abnormal_windows=sum(p['prediction']=='abnormal' for p in predictions),
                        account_alerts=len(alerts), outcomes=[],
                        note='Batch scoring; labels not used; no attack-cause attribution or automatic recovery')
        if args.apply and alerts:
            environment = os.environ.copy()
            password = environment.get('MOSQUITTO_ADMIN_PASSWORD') or getpass.getpass('Admin password: ')
            if not password:
                raise ValueError('Admin password cannot be empty')
            environment['MOSQUITTO_ADMIN_PASSWORD'] = password
            for alert, path in zip(alerts, alert_paths):
                validate_fresh([alert], args.max_age_seconds)
                result = subprocess.run([sys.executable, str(Path(__file__).with_name('enforce.py')),
                    '--alert', str(path.resolve()), '--allow-user', alert['username'],
                    '--port', str(args.port), '--audit', str((args.output/'enforcement.jsonl').resolve())],
                    env=environment, capture_output=True, text=True, timeout=25)
                metadata['outcomes'].append(dict(username=alert['username'], returncode=result.returncode))
                if result.returncode:
                    (args.output/'summary.json').write_text(json.dumps(metadata, indent=2))
                    raise RuntimeError('Enforcement failed or outcome unknown; inspect audit and account state')
        (args.output/'summary.json').write_text(json.dumps(metadata, indent=2)+'\n', encoding='utf-8')
        marker.unlink()
        print(f"Scored {len(predictions)} windows; {metadata['abnormal_windows']} abnormal; {len(alerts)} account alerts")
        print('Export only; no broker changes.' if not args.apply else 'Commands completed; verify client effects and restore accounts explicitly.')
        print(f'Output: {args.output}')
        return 0
    except (OSError, ValueError, KeyError, TypeError, RuntimeError, ImportError, EOFError, subprocess.TimeoutExpired) as exc:
        print(f'Error: {exc}', file=sys.stderr)
        return 1


if __name__ == '__main__':
    raise SystemExit(main())
