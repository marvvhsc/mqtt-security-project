"""Verify and summarize availability only. Run with Python 3, without -O."""
import csv, json, os, re, sys
from pathlib import Path
from statistics import mean, median, stdev

REPO_ROOT = Path(__file__).resolve().parents[1]
base = Path(os.environ.get('EXPERIMENTS_OUT_DIR', REPO_ROOT / '.local' / 'experiments-run')).resolve()
periods = (.2, 1, 5, 45)
phases = (0, .5, .94)
settings = [('command_only', d) for d in (0, 1, 5)] + [('whole_account', 0)]

def verify(folder, rep, p, phase_id, strategy, delay):
    r = json.loads((folder / 'result.json').read_text())
    assert (r['group'], r['heartbeat_s'], r['trial'], r['phase'], r['strategy'], r['delay_s']) == (
        'availability', p, phase_id, phases[phase_id - 1], strategy, delay)
    with (folder / 'timeline.csv').open() as f:
        events = [(float(t), n, v) for t, n, v in list(csv.reader(f))[1:]]
    def times(name):
        return [t for t, n, v in events if n == name]
    dc, = times('disconnected')
    stop, = times('end_restriction')
    denied, = times('OFF_denied')
    assert times('requested') == [0] and 0 < dc < denied < stop < times('recovery_pass')[0]
    assert r['denied_off'] and r['recovery_verified'] and max(times('original')) < dc
    assert [v for t, n, v in events if n == 'command'] == ['ON', 'OFF']
    assert times('command')[0] < 0 and times('command')[1] > stop
    assert all(v == 'ON' for t, n, v in events if n == 'reference' and 0 < t < stop)
    assert re.findall(r"COMMAND RECEIVED.*Instruction: '(.*?)'", (folder / 'plug.log').read_text()) == ['ON', 'OFF']
    log = (folder / 'broker.log').read_text()
    selective = strategy == 'command_only'
    assert len(re.findall("Denied PUBLISH from .*'home/livingroom/plug/set'", log)) == int(selective)
    assert len(re.findall(r'Sending CONNACK .*\(0, 135\)', log)) == int(not selective)
    refs = times('reference')
    assert any(dc < t < stop for t in refs)
    if selective:
        first = times('restored_read')[0]
        last = max(times('original'))
        assert dc + delay <= times('reconnect_start')[0] + .000002
        assert first == r['first_state_s'] and first < denied and abs(first - last - r['state_gap_s']) < .000003
        # Match the two deliveries to the same publications on the reference client.
        # Include a publication racing the disconnect callback if the original missed it.
        a, z = [min(range(len(refs)), key=lambda i: abs(refs[i] - t)) for t in (last, first)]
        assert z > a and max(abs(refs[a] - last), abs(refs[z] - first)) < p / 2
        if z - a - 1 != r['missed_before_first']:
            print('Reference adjustment', folder, r['missed_before_first'], z - a - 1)
        r['missed_before_first'] = z - a - 1
    else:
        assert not times('restored_read') and r['first_state_s'] is None and r['state_gap_s'] is None
        r['delay_s'] = None
    del r['denied_on'], r['second_reader_received']
    return dict(repetition=rep, **r, evidence=str(folder.relative_to(base)))

def save(name, records):
    with (base / name).open('w', newline='') as f:
        w = csv.DictWriter(f, fieldnames=records[0].keys())
        w.writeheader()
        w.writerows(records)

def stats(cell):
    gaps = [r['state_gap_s'] for r in cell]
    misses = [r['missed_before_first'] for r in cell]
    return dict(n=len(cell), trials_with_loss=sum(m > 0 for m in misses), total_missed=sum(misses),
                mean_gap_s=round(mean(gaps), 6), median_gap_s=round(median(gaps), 6),
                sample_sd_gap_s=round(stdev(gaps), 6), min_gap_s=min(gaps), max_gap_s=max(gaps))

assert __debug__
rows = []
for rep in range(1, 6):
    root = (base if rep == 1 else base / f'rep{rep}') / 'availability'
    for p in periods:
        for i in (1, 2, 3):
            for s, d in settings:
                folder = root / f'{p}-{d}-{i}-{s}'
                retry = root.parent / 'retry' / 'availability' / folder.name
                if (retry / 'result.json').exists():
                    assert not (folder / 'result.json').exists()
                    assert not any('requested' in line for line in (folder / 'timeline.csv').read_text().splitlines())
                    folder = retry
                if 'partial' in sys.argv and not (folder / 'result.json').exists():
                    continue
                try:
                    rows.append(verify(folder, rep, p, i, s, d))
                except Exception:
                    print('Check', folder)
                    raise
print(len(rows), 'verified')
if 'partial' in sys.argv:
    sys.exit()
assert len(rows) == 240
save('availability-240.csv', rows)
sel = [r for r in rows if r['strategy'] == 'command_only']
out, by_phase = [], []
for p in periods:
    for d in (0, 1, 5):
        cell = [r for r in sel if r['heartbeat_s'] == p and r['delay_s'] == d]
        out.append(dict(heartbeat_s=p, delay_s=d, **stats(cell)))
        for phase in phases:
            group = [r for r in cell if r['phase'] == phase]
            by_phase.append(dict(heartbeat_s=p, delay_s=d, phase=phase, **stats(group)))
        print(p, d, out[-1]['trials_with_loss'], out[-1]['total_missed'], out[-1]['median_gap_s'])
save('by-delay.csv', out)
save('by-phase.csv', by_phase)
for rep in range(1, 6):
    group = [r for r in sel if r['repetition'] == rep]
    print('Rep', rep, sum(r['missed_before_first'] > 0 for r in group), sum(r['missed_before_first'] for r in group))
