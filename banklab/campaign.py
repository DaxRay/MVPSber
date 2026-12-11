import argparse
import collections
import csv
import json
import threading
import time
from pathlib import Path

from banklab.chains import generate, write
from banklab.common import append_json, request, utc, verify_upstream

FIELDS = ['timestamp', 'epoch', 'chain_id', 'boot_id', 'up', 'queue_depth', 'rps', 'processing_time',
          'cpu_usage', 'memory_bytes', 'error_ratio', 'requests_total', 'errors_total', 'duration_sum',
          'duration_count', 'process_cpu_seconds', 'is_anomaly', 'pressure']


class Campaign:
    def __init__(self, bank_url, output, docker=False):
        self.bank_url = bank_url.rstrip('/')
        self.output = Path(output)
        self.output.mkdir(parents=True, exist_ok=True)
        self.docker = docker
        self.lock = threading.RLock()
        self.stop_event = threading.Event()
        self.pause_event = threading.Event()
        self.thread = None
        self.history = collections.deque(maxlen=240)
        self.latest = {}
        self.recent = collections.deque(maxlen=30)
        self.state = {'status': 'idle', 'completed': 0, 'total': 0, 'crashes': 0, 'restarts': 0,
                      'healthy': 0, 'degraded': 0, 'unexpected': 0}
        self.run_dir = None

    def view(self):
        with self.lock:
            return {**self.state, 'metrics': dict(self.latest), 'history': list(self.history),
                    'recent': list(self.recent), 'docker': self.docker,
                    'run_id': self.run_dir.name if self.run_dir else None}

    def start(self, count=3000, seed=20261211, mode='fast'):
        with self.lock:
            if self.thread and self.thread.is_alive():
                raise ValueError('A campaign is already running')
            if not 1 <= count <= 10000 or mode not in {'fast', 'research'}:
                raise ValueError('count must be 1..10000; mode must be fast or research')
            if not verify_upstream()['ok']:
                raise ValueError('Research files changed; restore/inspect them before running')
            self.stop_event.clear()
            self.pause_event.clear()
            self.run_dir = self.output / (time.strftime('%Y%m%d-%H%M%S', time.gmtime()) + '-' + str(time.time_ns())[-6:])
            self.run_dir.mkdir()
            self.history.clear()
            self.recent.clear()
            self.state = {'status': 'running', 'completed': 0, 'total': count, 'crashes': 0, 'restarts': 0,
                          'healthy': 0, 'degraded': 0, 'unexpected': 0, 'seed': seed, 'mode': mode,
                          'started': utc(), 'started_epoch': time.time(), 'current_chain': '', 'current_step': 0}
            write(self.run_dir / 'chains.jsonl', count, seed)
            self.thread = threading.Thread(target=self.run, args=(count, seed, mode), daemon=True)
            self.thread.start()

    def event(self, kind, **fields):
        record = {'timestamp': utc(), 'epoch': time.time(), 'type': kind, **fields}
        append_json(self.run_dir / 'events.jsonl', record)
        return record

    def sample(self, sampler_stop, interval):
        previous = None
        with (self.run_dir / 'metrics.csv').open('w', newline='', encoding='utf-8') as stream:
            writer = csv.DictWriter(stream, fieldnames=FIELDS)
            writer.writeheader()
            while not sampler_stop.is_set():
                now = time.time()
                row = dict.fromkeys(FIELDS, '')
                row.update(timestamp=utc(), epoch=now, up=0, chain_id=self.state.get('current_chain', ''))
                try:
                    status, raw = request(self.bank_url + '/lab/telemetry', timeout=.5)
                    if status != 200:
                        raise OSError('Telemetry unavailable')
                    # The observation becomes available after the HTTP response, not at request start.
                    now = time.time()
                    row.update(timestamp=utc(), epoch=now)
                    row.update({name: raw[name] for name in FIELDS if name in raw})
                    row.update(up=1, is_anomaly=int(bool(raw['anomaly'])))
                    if previous and raw['boot_id'] == previous[1]['boot_id']:
                        dt = max(.001, now - previous[0])
                        dn = raw['requests_total'] - previous[1]['requests_total']
                        de = raw['errors_total'] - previous[1]['errors_total']
                        durations = raw['duration_sum'] - previous[1]['duration_sum']
                        row.update(rps=dn / dt, processing_time=durations / dn if dn else 0.,
                                   error_ratio=de / dn if dn else 0.,
                                   cpu_usage=max(0., raw['process_cpu_seconds'] - previous[1]['process_cpu_seconds']) / dt)
                    # The first sample of every process has unknown rates. Never fill from the future.
                    previous = (now, raw)
                except Exception:
                    row.update(timestamp=utc(), epoch=time.time())
                    previous = None
                writer.writerow(row)
                stream.flush()
                with self.lock:
                    self.latest = row
                    self.history.append(row)
                sampler_stop.wait(interval)

    def health(self):
        try:
            status, health = request(self.bank_url + '/healthz', timeout=.5)
            return health if status == 200 else None
        except Exception:
            return None

    def wait_ready(self, different_from=None, timeout=90):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline and not self.stop_event.is_set():
            health = self.health()
            if health and (different_from is None or health['boot_id'] != different_from):
                return health
            self.stop_event.wait(.04 if not self.docker else .2)
        if self.stop_event.is_set():
            return None
        raise TimeoutError('The bank did not start/restart. Check bank.log or docker compose logs bank.')

    def checkpoint(self):
        while self.pause_event.is_set() and not self.stop_event.is_set():
            with self.lock:
                self.state['status'] = 'paused'
            self.stop_event.wait(.1)
        if not self.stop_event.is_set():
            with self.lock:
                self.state['status'] = 'running'
        return not self.stop_event.is_set()

    def run(self, count, seed, mode):
        sampler_stop = threading.Event()
        sampler = threading.Thread(target=self.sample, args=(sampler_stop, .08 if mode == 'fast' else 1.), daemon=True)
        sampler.start()
        failure = None
        observed_boot = None
        try:
            self.event('campaign_started', count=count, seed=seed, mode=mode)
            self.wait_ready()
            _, initial_audit = request(self.bank_url + '/lab/audit')
            if not initial_audit['ok']:
                raise RuntimeError('Initial ledger audit failed')
            if mode == 'research':
                request(self.bank_url + '/lab/profile', {'profile': 'healthy', 'chain_id': 'warmup'})
                self.event('warmup_started', seconds=35)
                for _ in range(35):
                    if self.stop_event.is_set():
                        break
                    request(self.bank_url + '/api/accounts')
                    self.stop_event.wait(1.)
                self.event('warmup_finished')
            for chain in generate(count, seed):
                if not self.checkpoint():
                    break
                health = self.wait_ready()
                if not health:
                    break
                boot = health['boot_id']
                if observed_boot and observed_boot != boot:
                    self.event('unexpected_restart', old_boot=observed_boot, new_boot=boot)
                    with self.lock:
                        self.state['restarts'] += 1
                        self.state['unexpected'] += 1
                observed_boot = boot
                # Docker increases restart delay after repeated exits within ten seconds.
                # Give each new process sufficient stable lifetime before arming another crash.
                if self.docker and chain['expected'] == 'crash':
                    self.stop_event.wait(max(0., 11. - health['uptime_seconds']))
                    if self.stop_event.is_set():
                        break
                started = time.time()
                with self.lock:
                    self.state.update(current_chain=chain['id'], current_profile=chain['profile'], current_step=0,
                                      steps=len(chain['actions']))
                code, _ = request(self.bank_url + '/lab/profile', {
                    'profile': chain['profile'], 'chain_id': chain['id'],
                    'crash_grace_seconds': .05 if mode == 'fast' else 6.})
                if code != 200:
                    raise RuntimeError('Cannot configure scenario')
                self.event('chain_started', chain_id=chain['id'], boot_id=boot, profile=chain['profile'])
                statuses, connection_failed = [], False
                for step, action in enumerate(chain['actions'], 1):
                    if self.stop_event.is_set():
                        break
                    with self.lock:
                        self.state['current_step'] = step
                    before = time.perf_counter()
                    try:
                        status, response = request(self.bank_url + action['path'],
                                                   action.get('body') if action['method'] == 'POST' else None, timeout=3)
                        statuses.append(status)
                        error = response.get('error', '')
                    except Exception as exc:
                        status, error, connection_failed = 0, type(exc).__name__, True
                    append_json(self.run_dir / 'actions.jsonl', {'timestamp': utc(), 'epoch': time.time(),
                        'chain_id': chain['id'], 'step': step, 'path': action['path'], 'status': status,
                        'duration_seconds': time.perf_counter() - before, 'error': error})
                    if connection_failed:
                        break
                    if mode == 'research':
                        self.stop_event.wait(.75)
                crashed = False
                new_boot = boot
                if chain['expected'] == 'crash' and not self.stop_event.is_set():
                    # Observing a new process is mandatory; the scenario name is not a crash label.
                    health = self.wait_ready(different_from=boot, timeout=90 if self.docker else 12)
                    if health:
                        new_boot, crashed = health['boot_id'], True
                elif not self.stop_event.is_set():
                    health = self.wait_ready()
                    if health:
                        new_boot = health['boot_id']
                        crashed = new_boot != boot
                if self.stop_event.is_set():
                    self.event('chain_cancelled', chain_id=chain['id'])
                    break
                ended = time.time()
                errors = sum(status >= 500 for status in statuses)
                _, final_snapshot = request(self.bank_url + '/lab/telemetry')
                # Direct observations distinguish actual degradation from an armed fault flag.
                degraded = errors > 0 or final_snapshot.get('queue_depth', 0) >= 3
                degraded = degraded or (chain['profile'] == 'slow' and ended - started > .015)
                category = 'crash' if crashed else 'degraded' if degraded else 'healthy'
                unexpected = crashed != (chain['expected'] == 'crash') or (chain['expected'] == 'healthy' and (errors or connection_failed))
                if crashed:
                    self.event('restart_observed', chain_id=chain['id'], old_boot=boot, new_boot=new_boot,
                               failure_observed_epoch=ended, last_healthy_epoch=started)
                result = {'id': chain['id'], 'profile': chain['profile'], 'expected': chain['expected'],
                          'observed': category, 'crashed': crashed, 'unexpected': unexpected,
                          'requests': len(statuses), 'errors_5xx': errors, 'connection_failed': connection_failed,
                          'seconds': round(ended - started, 4), 'old_boot': boot, 'new_boot': new_boot}
                append_json(self.run_dir / 'results.jsonl', result)
                with self.lock:
                    self.state['completed'] += 1
                    self.state['crashes'] += int(crashed)
                    self.state['restarts'] += int(crashed)
                    self.state['unexpected'] += int(unexpected)
                    if category in {'healthy', 'degraded'}:
                        self.state[category] += 1
                    self.recent.appendleft(result)
                observed_boot = new_boot
                self.event('chain_finished', **result)
        except Exception as exc:
            failure = f'{type(exc).__name__}: {exc}'
            self.event('campaign_error', error=failure)
        finally:
            sampler_stop.set()
            sampler.join(timeout=3)
            try:
                _, audit = request(self.bank_url + '/lab/audit', timeout=10)
            except Exception as exc:
                audit = {'ok': False, 'error': type(exc).__name__}
            with self.lock:
                self.state.update(status='failed' if failure else 'stopped' if self.stop_event.is_set() else 'finished',
                                  finished=utc(), ended_epoch=time.time(), error=failure,
                                  ledger_audit=audit, research=verify_upstream())
            self.make_exports()
            (self.run_dir / 'summary.json').write_text(json.dumps(self.state, ensure_ascii=False, indent=2), 'utf-8')
            self.event('campaign_finished', status=self.state['status'])

    def make_exports(self):
        # Six-column compatibility export. Rates use only current and past observations.
        with (self.run_dir / 'metrics.csv').open(encoding='utf-8') as stream:
            rows = list(csv.DictReader(stream))
        compatible = ['timestamp', 'queue_depth', 'rps', 'processing_time', 'cpu_usage', 'is_anomaly']
        with (self.run_dir / 'causal-dataset.csv').open('w', newline='', encoding='utf-8') as stream:
            writer = csv.DictWriter(stream, fieldnames=compatible)
            writer.writeheader()
            writer.writerows({key: row[key] for key in compatible} for row in rows)
        service_events = self.output.parent / 'runtime/service-events.jsonl'
        incidents = []
        if service_events.exists():
            with service_events.open(encoding='utf-8') as stream:
                for line in stream:
                    event = json.loads(line)
                    if event.get('type') == 'crash' and self.state['started_epoch'] <= event['epoch'] <= self.state['ended_epoch']:
                        incidents.append(event)
        label_counts = {'positive': 0, 'negative': 0, 'censored': 0}
        with (self.run_dir / 'future-crash-labels.csv').open('w', newline='', encoding='utf-8') as stream:
            writer = csv.DictWriter(stream, fieldnames=['epoch', 'boot_id', 'chain_id', 'horizon_seconds',
                                                      'crash_within_horizon', 'incident_id', 'censored'])
            writer.writeheader()
            for row in rows:
                epoch = float(row['epoch'])
                future = next((e for e in incidents if e['boot_id'] == row['boot_id'] and 0 < e['epoch'] - epoch <= 10), None)
                censored = row['up'] != '1' or (not future and epoch + 10 > self.state['ended_epoch'])
                label_counts['censored' if censored else 'positive' if future else 'negative'] += 1
                writer.writerow({'epoch': epoch, 'boot_id': row['boot_id'], 'chain_id': row['chain_id'],
                    'horizon_seconds': 10, 'crash_within_horizon': '' if censored else int(bool(future)),
                    'incident_id': future['chain_id'] if future else '', 'censored': int(censored)})
        report = {'samples': len(rows), 'offline_fill': False, 'label': 'current injection flag, not a future incident',
                  'up_samples': sum(row['up'] == '1' for row in rows),
                  'down_samples': sum(row['up'] == '0' for row in rows),
                  'rate_missing_samples': sum(row['rps'] == '' for row in rows),
                  'prediction_model_present_in_upstream': False,
                  'original_collector_executed': (self.run_dir / 'research-export-report.json').exists(),
                  'observed_process_crash_events': len(incidents),
                  'future_label_counts': label_counts,
                  'has_both_future_label_classes': label_counts['positive'] > 0 and label_counts['negative'] > 0,
                  'future_labels': 'Separate 10-second labels from actual process crash events; tail/down samples censored',
                  'note': 'Research export is a separate explicit command. No prediction accuracy is claimed.'}
        (self.run_dir / 'data-quality.json').write_text(json.dumps(report, indent=2), 'utf-8')


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--bank-url', default='http://127.0.0.1:18000')
    parser.add_argument('--output', default='data/runs')
    parser.add_argument('--count', type=int, default=3000)
    parser.add_argument('--seed', type=int, default=20261211)
    parser.add_argument('--mode', choices=['fast', 'research'], default='fast')
    parser.add_argument('--docker', action='store_true')
    args = parser.parse_args()
    campaign = Campaign(args.bank_url, args.output, args.docker)
    campaign.start(args.count, args.seed, args.mode)
    try:
        while campaign.thread.is_alive():
            print(json.dumps({key: value for key, value in campaign.view().items()
                              if key in {'status', 'completed', 'total', 'crashes', 'restarts'}}, ensure_ascii=False), flush=True)
            campaign.thread.join(timeout=10)
    except KeyboardInterrupt:
        campaign.stop_event.set()
        campaign.thread.join(timeout=15)
    print(campaign.run_dir)
    raise SystemExit(0 if campaign.state['status'] == 'finished' and campaign.state['ledger_audit']['ok']
                     and campaign.state['unexpected'] == 0 else 1)


if __name__ == '__main__':
    main()
