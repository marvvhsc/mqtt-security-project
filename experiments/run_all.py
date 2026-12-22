import os, subprocess, sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
REPO_ROOT = HERE.parent
OUT_ROOT = Path(os.environ.get('EXPERIMENTS_OUT_DIR', REPO_ROOT / '.local' / 'experiments-run')).resolve()

if any((OUT_ROOT / d).exists() for d in ['availability', 'boundary', 'rep2', 'rep3', 'rep4', 'rep5']):
    raise SystemExit(f'Use a fresh output directory (remove {OUT_ROOT} or set EXPERIMENTS_OUT_DIR).')

def run(script, *args):
    subprocess.run([sys.executable, '-B', str(HERE / script), *args], check=True)

run('study.py', 'boundary')
for folder in ['.', 'rep2', 'rep3', 'rep4', 'rep5']:
    run('study.py', 'availability', folder)
run('summary.py')
run('verify_repeats.py')
