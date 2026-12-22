import csv, json, os, re
from pathlib import Path
from statistics import median

REPO_ROOT = Path(__file__).resolve().parents[1]
root = Path(os.environ.get('EXPERIMENTS_OUT_DIR', REPO_ROOT / '.local' / 'experiments-run')).resolve()
periods = [.2, 1, 5, 45]
strategies = ['command_only', 'whole_account']
keys = {('availability', p, d, i, s) for p in periods for s in strategies for d in ([0, 1, 5] if s == strategies[0] else [0]) for i in range(1, 4)}
keys.update(('boundary', .2, 0, i, s) for s in strategies for i in range(1, 11))
rows = []
for group in ['availability', 'boundary']:
    for folder in sorted((root / group).iterdir()):
        r = json.loads((folder / 'result.json').read_text())
        keys.remove(tuple(r[k] for k in ['group', 'heartbeat_s', 'delay_s', 'trial', 'strategy']))
        b = group == 'boundary'
        selective = r['strategy'] == strategies[0]
        with (folder / 'timeline.csv').open() as f:
            events = [(float(t), n, v) for t, n, v in list(csv.reader(f))[1:]]
        def times(name):
            return [t for t, n, v in events if n == name]
        stop = times('end_restriction')[0]
        dc = times('disconnected')[0]
        assert times('requested') == [0] and 0 < dc < times('OFF_denied')[0] < stop < times('recovery_pass')[0]
        assert max(times('original')) < dc and r['recovery_verified'] and r['denied_off']
        assert all(n != 'command' and (n != 'reference' or v == 'ON') for t, n, v in events if 0 < t < stop)
        expected = ['ON', 'OFF'] * (1 + b)
        assert [v for t, n, v in events if n == 'command'] == expected
        assert re.findall(r"COMMAND RECEIVED.*Instruction: '(.*?)'", (folder / 'plug.log').read_text()) == expected
        log = (folder / 'broker.log').read_text()
        assert len(re.findall("Denied PUBLISH from .*'home/livingroom/plug/set'", log)) == (1 + b if selective else 0)
        assert len(re.findall(r'Sending CONNACK .*\(0, 135\)', log)) == (0 if selective else 1 + 2 * b)
        refs = times('reference')
        assert any(dc < t < stop for t in refs)
        if selective:
            first = times('restored_read')[0]
            last = max(times('original'))
            assert first == r['first_state_s'] and first < stop and abs(first - last - r['state_gap_s']) < .000003
            a, z = [min(range(len(refs)), key=lambda i: abs(refs[i] - t)) for t in (last, first)]
            assert abs(refs[a] - last) < r['heartbeat_s'] / 2 and abs(refs[z] - first) < r['heartbeat_s'] / 2
            if z - a - 1 != r['missed_before_first']:
                print('Callback timing correction', folder.name, group, r['missed_before_first'], z - a - 1)
            r['missed_before_first'] = z - a - 1
        else:
            assert not times('restored_read') and r['first_state_s'] is None
            r['delay_s'] = None
        if b:
            assert dc < times('ON_denied')[0] < stop and r['denied_on']
            assert bool([t for t in times('second_reader') if dc < t < stop]) == selective == r['second_reader_received']
            assert dc < times('read_permitted' if selective else 'read_denied')[0] < stop
        else:
            r['denied_on'] = r['second_reader_received'] = None
        rows.append(r)
assert not keys
def save(name, data):
    with (root / name).open('w', newline='') as f:
        w = csv.DictWriter(f, fieldnames=data[0].keys())
        w.writeheader()
        w.writerows(data)
save('trials.csv', rows)
out = []
for p in periods:
    for d in [0, 1, 5]:
        cell = sorted([r for r in rows if r['group'] == 'availability' and r['heartbeat_s'] == p and r['delay_s'] == d], key=lambda r: r['trial'])
        gaps = [r['state_gap_s'] for r in cell]
        waits = [r['first_state_s'] for r in cell]
        misses = [r['missed_before_first'] for r in cell]
        out.append(dict(period_s=p, reconnect_delay_s=d, n=len(cell), median_gap_s=median(gaps), min_wait_s=min(waits), max_wait_s=max(waits), total_missed=sum(misses), trials_with_loss=sum(m > 0 for m in misses)))
        print(p, d, round(median(gaps), 3), [round(t, 3) for t in waits], misses)
save('availability-summary.csv', out)
print(len(rows), 'verified')
