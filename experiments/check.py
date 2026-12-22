import csv,statistics
from pathlib import Path
base=Path(__file__).resolve().parent/'observations'
def read(n):
    with (base/n).open() as f:return list(csv.DictReader(f))
av,bd=read('availability.csv'),read('boundary.csv')
assert __debug__ and len(av)==240 and len(bd)==20
for r in av+bd:
    events=read(r['trace'])
    def times(n):return [float(e['relative_s']) for e in events if e['event']==n]
    end=times('end_restriction')[0]
    assert 0<times('disconnected')[0]<times('OFF_denied')[0]<end<times('recovery_pass')[0]
    assert not any(0<t<end for t in times('command'))
    if r['group']=='boundary':
        assert 0<times('ON_denied')[0]<end
        assert bool([t for t in times('second_reader') if 0<t<end])==(r['strategy']=='command_only')
    if r['strategy']=='command_only':
        last,first=max(times('original')),min(times('restored_read'))
        assert first<end and abs(first-last-float(r['state_gap_s']))<.000003
        refs=times('reference')
        a,z=[min(range(len(refs)),key=lambda i:abs(refs[i]-t)) for t in (last,first)]
        assert z-a-1==int(r['missed_before_first'])
    else: assert not times('restored_read')
sel=[r for r in av if r['strategy']=='command_only']
assert len(sel)==180
for table in ['by-delay.csv','by-phase.csv']:
    for cell in read(table):
        rows=[r for r in sel if all(r[k]==cell[k] for k in ('heartbeat_s','delay_s','phase') if k in cell)]
        g=[float(r['state_gap_s']) for r in rows]
        assert len(rows)==int(cell['n'])
        assert sum(int(r['missed_before_first'])>0 for r in rows)==int(cell['trials_with_loss'])
        assert sum(int(r['missed_before_first']) for r in rows)==int(cell['total_missed'])
        for k,f in [('mean_gap_s',statistics.mean),('median_gap_s',statistics.median),('sample_sd_gap_s',statistics.stdev)]:
            assert abs(f(g)-float(cell[k]))<.000001
print('Verified 260 traces. Trials with loss:',sum(int(r['missed_before_first'])>0 for r in sel),'Missing updates:',sum(int(r['missed_before_first']) for r in sel))
