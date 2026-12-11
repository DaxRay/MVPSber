"""Small banking HTTP service. Fault injection is intentionally confined to a lab."""
import argparse
import collections
import json
import os
import threading
import time
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlsplit

from banklab.common import append_json, utc
from banklab.ledger import Ledger, Rejected
from banklab.metrics import Metrics

PROFILES = {'healthy', 'slow', 'errors', 'queue', 'crash_queue', 'crash_memory', 'crash_errors', 'crash_latency'}


class Bank:
    def __init__(self, data):
        self.data = Path(data)
        self.ledger = Ledger(self.data / 'bank.sqlite3')
        self.metrics = Metrics()
        self.boot_id = uuid.uuid4().hex
        self.lock = threading.RLock()
        self.jobs = collections.deque()
        self.buffers = []
        self.profile = 'healthy'
        self.chain_id = None
        self.pressure = 0
        self.crashing = False
        self.grace = .05
        self.worker = threading.Thread(target=self.work, daemon=True)
        self.worker.start()
        self.event('boot', pid=os.getpid())

    def event(self, kind, **fields):
        append_json(self.data / 'service-events.jsonl', {'timestamp': utc(), 'epoch': time.time(), 'type': kind,
                    'boot_id': self.boot_id, 'chain_id': self.chain_id, **fields})

    def snapshot(self):
        with self.lock:
            kind = ('queue' if 'queue' in self.profile else 'memory' if 'memory' in self.profile else
                    'errors' if 'errors' in self.profile else 'latency' if self.profile != 'healthy' else '')
            return {**self.metrics.snapshot(), 'boot_id': self.boot_id, 'chain_id': self.chain_id,
                    'profile': self.profile, 'queue_depth': len(self.jobs), 'pressure': self.pressure,
                    'anomaly': kind, 'crashing': self.crashing, 'retained_bytes': sum(map(len, self.buffers))}

    def configure(self, body):
        profile = body.get('profile', 'healthy')
        if profile not in PROFILES:
            raise Rejected('Unknown experimental profile')
        chain = body.get('chain_id')
        if not isinstance(chain, str) or len(chain) > 160:
            raise Rejected('chain_id is required')
        with self.lock:
            if self.crashing:
                raise Rejected('Process is terminating; wait for restart', 503)
            self.profile, self.chain_id = profile, chain
            self.pressure = 0
            self.jobs.clear()
            self.buffers.clear()
            self.grace = min(10., max(.02, float(body.get('crash_grace_seconds', .05))))
            self.event('chain_started', profile=profile)
        return {'configured': True, 'boot_id': self.boot_id}

    def work(self):
        while True:
            job = None
            with self.lock:
                if self.jobs and self.profile not in {'queue', 'crash_queue'}:
                    job = self.jobs.popleft()
            if job:
                # Actual asynchronous report work; this queue does not contain money transfers.
                self.ledger.accounts()
                time.sleep(.003)
            else:
                time.sleep(.005)

    def schedule_crash(self, reason):
        if self.crashing:
            return
        self.crashing = True
        self.event('crash_scheduled', reason=reason, snapshot=self.snapshot())
        def terminate():
            time.sleep(self.grace)
            self.event('crash', reason=reason, exit_code=70, snapshot=self.snapshot())
            # A real process failure, observed and restarted outside this process.
            os._exit(70)
        threading.Thread(target=terminate, daemon=True).start()

    def business(self, method, route, body):
        with self.lock:
            self.pressure += 1
            p, profile = self.pressure, self.profile
            if profile == 'crash_memory':
                # Touch the allocated pages; a bounded 5 MiB leak, never host OOM.
                self.buffers.append(bytearray(b'x' * (256 * 1024)))
            if route == '/api/reports' and method == 'POST':
                if len(self.jobs) >= 10000:
                    raise Rejected('Report queue full', 503)
                self.jobs.append({'id': uuid.uuid4().hex})
            if profile.startswith('crash_') and p >= 20:
                self.schedule_crash({'crash_queue': 'report_backlog_threshold',
                                     'crash_memory': 'retained_cache_threshold',
                                     'crash_errors': 'consecutive_error_threshold',
                                     'crash_latency': 'deadline_budget_exhausted'}[profile])
        if profile in {'slow', 'crash_latency'}:
            time.sleep(min(.03, p * .0015))
        if profile in {'errors', 'crash_errors'} and p >= 3:
            raise Rejected('Injected dependency failure', 503)
        if method == 'GET' and route in {'/api/accounts', '/api/v1/orders'}:
            return 200, {'accounts': self.ledger.accounts()}
        if method == 'POST' and route == '/api/reports':
            return 202, {'queued': True, 'queue_depth': self.snapshot()['queue_depth']}
        if method == 'POST' and route in {'/api/transfer', '/api/payment', '/api/deposit', '/api/withdraw', '/api/v1/payment'}:
            source, target = body.get('source'), body.get('target')
            if route == '/api/deposit':
                source = 'treasury'
            elif route == '/api/withdraw':
                target = 'treasury'
            elif route in {'/api/payment', '/api/v1/payment'}:
                target = 'merchant'
            return 200, self.ledger.transfer(source, target, body.get('amount_cents'), body.get('idempotency_key'))
        raise Rejected('Route not found', 404)


class Server(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True


class Handler(BaseHTTPRequestHandler):
    protocol_version = 'HTTP/1.0'

    def log_message(self, *_):
        pass

    def do_GET(self):
        self.handle_request()

    def do_POST(self):
        self.handle_request()

    def handle_request(self):
        route = urlsplit(self.path).path
        bank = self.server.bank
        started = time.perf_counter()
        measured = route.startswith('/api/')
        status, content = 500, {'error': 'Internal error'}
        content_type = 'application/json; charset=utf-8'
        try:
            length = int(self.headers.get('Content-Length', 0))
            if not 0 <= length <= 65536:
                raise Rejected('Request body too large', 413)
            body = json.loads(self.rfile.read(length)) if length else {}
            if not isinstance(body, dict):
                raise Rejected('JSON object required', 400)
            if self.command == 'GET' and route == '/healthz':
                status, content = 200, {'status': 'ok', 'boot_id': bank.boot_id,
                                        'uptime_seconds': time.monotonic() - bank.metrics.started}
            elif self.command == 'GET' and route == '/lab/telemetry':
                status, content = 200, bank.snapshot()
            elif self.command == 'GET' and route == '/lab/audit':
                status, content = 200, bank.ledger.audit()
            elif self.command == 'POST' and route == '/lab/profile':
                status, content = 200, bank.configure(body)
            elif self.command == 'GET' and route == '/metrics':
                status, content = 200, bank.metrics.prometheus(bank.snapshot())
                content_type = 'text/plain; version=0.0.4; charset=utf-8'
            else:
                status, content = bank.business(self.command, route, body)
        except Rejected as error:
            status, content = error.status, {'error': str(error)}
        except (ValueError, TypeError):
            status, content = 400, {'error': 'Invalid JSON or field type'}
        except Exception as error:
            bank.event('handler_error', error=type(error).__name__)
        if measured:
            # Fixed route allowlist prevents unbounded labels from incoming paths.
            label = route if route in {'/api/accounts', '/api/reports', '/api/transfer', '/api/payment',
                    '/api/deposit', '/api/withdraw', '/api/v1/orders', '/api/v1/payment'} else 'other'
            bank.metrics.observe(self.command, label, status, time.perf_counter() - started)
        raw = content.encode() if isinstance(content, str) else json.dumps(content, ensure_ascii=False).encode()
        try:
            self.send_response(status)
            self.send_header('Content-Type', content_type)
            self.send_header('Content-Length', str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)
        except (OSError, ConnectionError):
            pass


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--host', default='127.0.0.1')
    parser.add_argument('--port', type=int, default=18000)
    parser.add_argument('--data', default='data/runtime')
    args = parser.parse_args()
    server = Server((args.host, args.port), Handler)
    server.bank = Bank(args.data)
    print(f'Bank listening on {args.host}:{args.port}; boot={server.bank.boot_id}', flush=True)
    server.serve_forever(poll_interval=.1)


if __name__ == '__main__':
    main()
