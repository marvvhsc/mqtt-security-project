from pathlib import Path
import os, sys, time, threading, json, subprocess, csv, uuid
from concurrent.futures import ThreadPoolExecutor, as_completed
from contextlib import ExitStack

REPO_ROOT = Path(__file__).resolve().parents[1]
OUT_ROOT = Path(os.environ.get('EXPERIMENTS_OUT_DIR', REPO_ROOT / '.local' / 'experiments-run')).resolve()
OUT_ROOT.mkdir(parents=True, exist_ok=True)

sys.path.insert(0, str(REPO_ROOT / 'broker/scripts'))
import compare_restrictions as labtools
from setup_broker import COMMAND_TOPIC as CMD, STATE_TOPIC as STATE
from verify_permissions import Probe
from compare_restrictions import require, wait_payload, drain, response, blocked_attempt
from time import perf_counter as now

INSTALL = Path(os.environ['MOSQUITTO_DIR'])
labtools.tempfile.tempdir = str(OUT_ROOT)

def run(case):
    group, period, delay, repeat, strategy = case
    folder = OUT_ROOT / (sys.argv[2] if len(sys.argv) > 2 else '.') / group / f'{period}-{delay}-{repeat}-{strategy}'
    folder.mkdir(parents=True)
    events = []
    start = now()
    def mark(name, detail=''):
        t = now()
        events.append((t, name, detail))
        return t
    def observe(client, label):
        def received(c, u, msg):
            mark(label, msg.payload.decode())
            client.messages.put((msg.topic, msg.payload))
        client.client.on_message = received
    try:
        with labtools.isolated_broker(INSTALL, folder) as lab, ExitStack() as stack:
            def client(user='home_controller'):
                p = Probe(user, lab.admin_password if user == 'admin' else lab.passwords[user], lab.port)
                stack.callback(p.close)
                return p
            def listener(label, topic, user='admin'):
                p = client(user)
                observe(p, label)
                p.subscribe(topic, allowed=True)
                return p
            witness = listener('reference', STATE)
            commands = listener('command', CMD)
            original = listener('original', STATE, 'home_controller')
            lost = threading.Event()
            def disconnected(*args):
                mark('disconnected')
                lost.set()
            original.client.on_disconnect = disconnected
            plug = subprocess.Popen([sys.executable, '-B', str(REPO_ROOT / 'devices/smart_plug.py'),
                '--port', str(lab.port), '--password=' + lab.passwords['smart_plug'],
                '--client_id', 'report-' + uuid.uuid4().hex[:10], '--heartbeat', str(period)],
                stdout=lab.plug_log, stderr=subprocess.STDOUT)
            def stop():
                plug.terminate()
                plug.wait(timeout=8)
            stack.callback(stop)
            wait_payload(original, STATE, 'OFF')
            wait_payload(witness, STATE, 'OFF')
            original.publish(CMD, 'ON', allowed=True)
            wait_payload(commands, CMD, 'ON')
            wait_payload(original, STATE, 'ON')
            wait_payload(witness, STATE, 'ON')
            if group == 'boundary':
                original.publish(CMD, 'OFF', allowed=True)
                wait_payload(commands, CMD, 'OFF')
                wait_payload(original, STATE, 'OFF')
                original.publish(CMD, 'ON', allowed=True)
                wait_payload(commands, CMD, 'ON')
                wait_payload(original, STATE, 'ON')
            phase = [0, .5, .94][repeat - 1] if group == 'availability' else 0
            time.sleep(phase * period)
            start = mark('requested')
            response(lab, strategy)
            admin = mark('admin_done')
            require(lost.wait(5), 'missing disconnect')
            disconnect = next(t for t, n, v in events if n == 'disconnected')
            sub = connected = first = None
            if strategy == 'command_only':
                time.sleep(max(0, disconnect + delay - now()))
                mark('reconnect_start')
                active = client()
                connected = mark('connected')
                observe(active, 'restored_read')
                active.subscribe(STATE, allowed=True)
                sub = mark('suback')
                wait_payload(active, STATE, 'ON', timeout=period + 6)
                first = next(t for t, n, v in events if n == 'restored_read')
                active.publish(CMD, 'OFF', allowed=False)
                mark('OFF_denied', 'PUBACK 135')
                if group == 'boundary':
                    active.publish(CMD, 'ON', allowed=False)
                    mark('ON_denied', 'PUBACK 135')
            else:
                blocked_attempt(lab, strategy)
                mark('OFF_denied', 'CONNACK 135')
                if group == 'boundary':
                    result = subprocess.run([str(INSTALL / 'mosquitto_pub.exe'), '-h', '127.0.0.1', '-p', str(lab.port),
                        '-V', 'mqttv5', '-u', 'home_controller', '-P', lab.passwords['home_controller'],
                        '-t', CMD, '-m', 'ON', '-q', '1', '-d'], capture_output=True, text=True, timeout=10)
                    require('CONNACK (135)' in result.stdout + result.stderr, 'expected denied connection')
                    mark('ON_denied', 'CONNACK 135')
            if group == 'boundary':
                # A separate client using the same account attempts state access.
                if strategy == 'command_only':
                    extra = listener('second_reader', STATE, 'home_controller')
                    wait_payload(extra, STATE, 'ON')
                    mark('read_permitted')
                else:
                    result = subprocess.run([str(INSTALL / 'mosquitto_sub.exe'), '-h', '127.0.0.1', '-p', str(lab.port),
                        '-V', 'mqttv5', '-u', 'home_controller', '-P', lab.passwords['home_controller'],
                        '-t', STATE, '-q', '1', '-C', '1', '-W', '2', '-d'], capture_output=True, text=True, timeout=6)
                    require('CONNACK (135)' in result.stdout + result.stderr, 'expected read login rejection')
                    mark('read_denied', 'CONNACK 135')
            if group == 'availability' and strategy == 'whole_account':
                drain(witness.messages)
                wait_payload(witness, STATE, 'ON', timeout=period + 6)
            time.sleep(.15 if group == 'availability' else .5)
            end = mark('end_restriction')
            require(plug.poll() is None and not drain(commands.messages), 'unexpected command or plug exited')
            require(all(v == 'ON' for t, n, v in events if start < t < end and n == 'reference'), 'state changed')
            last = max(t for t, n, v in events if n == 'original' and t < disconnect)
            refs = [t for t, n, v in events if n == 'reference' and disconnect < t < end]
            require(refs, 'missing witness')
            if first is not None:
                nearest = min(refs, key=lambda t: abs(t - first))
                require(abs(nearest - first) < period / 2, 'ambiguous heartbeat')
                missed = sum(t < nearest for t in refs)
            else:
                missed = None
            response(lab, strategy, restore=True)
            recovery = listener('recovery', STATE, 'home_controller')
            recovery.publish(CMD, 'OFF', allowed=True)
            wait_payload(commands, CMD, 'OFF')
            wait_payload(recovery, STATE, 'OFF')
            mark('recovery_pass')
            def elapsed(t, base=start):
                return round(t - base, 6) if t is not None else None
            row = dict(group=group, heartbeat_s=period, delay_s=delay, trial=repeat, strategy=strategy,
                phase=phase, admin_s=elapsed(admin), disconnect_s=elapsed(disconnect),
                connected_s=elapsed(connected), suback_s=elapsed(sub), first_state_s=elapsed(first),
                state_gap_s=elapsed(first, last), missed_before_first=missed,
                witness_count=len(refs), observed_s=elapsed(end), denied_off=True,
                denied_on=group == 'boundary', second_reader_received=any(n == 'second_reader' for t, n, v in events),
                recovery_verified=True)
        (folder / 'result.json').write_text(json.dumps(row, indent=2))
        return row
    finally:
        with (folder / 'timeline.csv').open('w', newline='') as f:
            writer = csv.writer(f)
            writer.writerow(['relative_s', 'event', 'value'])
            writer.writerows((round(t - start, 6), n, v) for t, n, v in sorted(events))

if __name__ == '__main__':
    group = sys.argv[1]
    cases = []
    if group == 'boundary':
        cases = [(group, .2, 0, i, strategy) for i in range(1, 11) for strategy in ('command_only', 'whole_account')]
    else:
        for p in (45, 5, 1, .2):
            for i in (1, 2, 3):
                cases.extend((group, p, d, i, 'command_only') for d in (0, 1, 5))
                cases.append((group, p, 0, i, 'whole_account'))
    with ThreadPoolExecutor(max_workers=12 if group == 'availability' else 2) as pool:
        jobs = {}
        for case in cases:
            future = pool.submit(run, case)
            jobs[future] = case
            time.sleep(.33)
        failed = 0
        for future in as_completed(jobs):
            try:
                row = future.result()
                print('PASS', jobs[future], row['first_state_s'], flush=True)
            except Exception as e:
                print('FAIL', jobs[future], type(e).__name__, str(e)[:160], flush=True)
                failed += 1
        sys.exit(bool(failed))
