import argparse
import json
import mimetypes
import os
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlsplit

from banklab.campaign import Campaign
from banklab.common import ROOT, request, verify_upstream


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *_):
        pass

    def do_GET(self):
        self.dispatch()

    def do_POST(self):
        self.dispatch()

    def dispatch(self):
        campaign = self.server.campaign
        path = urlsplit(self.path).path
        try:
            if self.command == 'GET' and path == '/api/state':
                value = campaign.view()
                if value['status'] in {'idle', 'finished', 'failed', 'stopped'}:
                    try:
                        code, raw = request(campaign.bank_url + '/lab/telemetry', timeout=.5)
                        value['live_bank'] = raw if code == 200 else None
                    except Exception:
                        value['live_bank'] = None
                return self.json(200, value)
            if self.command == 'GET' and path == '/api/research':
                return self.json(200, verify_upstream())
            if self.command == 'POST' and path.startswith('/api/campaign/'):
                # Prevent a random website from submitting commands to localhost.
                if self.headers.get('X-Bank-Lab') != '1':
                    return self.json(403, {'error': 'Missing local UI header'})
                origin = self.headers.get('Origin')
                if origin and urlsplit(origin).netloc != self.headers.get('Host'):
                    return self.json(403, {'error': 'Cross-origin commands are disabled'})
                length = int(self.headers.get('Content-Length', 0))
                if not 0 <= length <= 2048:
                    return self.json(413, {'error': 'Request too large'})
                body = json.loads(self.rfile.read(length)) if length else {}
                command = path.rsplit('/', 1)[-1]
                if command == 'start':
                    campaign.start(count=int(body.get('count', 3000)), seed=int(body.get('seed', 20261211)), mode=body.get('mode', 'fast'))
                elif command == 'pause':
                    campaign.pause_event.set()
                elif command == 'resume':
                    campaign.pause_event.clear()
                elif command == 'stop':
                    campaign.stop_event.set()
                else:
                    return self.json(404, {'error': 'Unknown command'})
                return self.json(200, {'ok': True})
            if self.command == 'GET' and path == '/metrics':
                state = campaign.view()
                lines = [f'lab_{name} {state[name]}' for name in ('completed', 'total', 'crashes', 'restarts', 'unexpected')]
                return self.send(200, ('\n'.join(lines) + '\n').encode(), 'text/plain; version=0.0.4')
            if self.command == 'GET' and path.startswith('/downloads/'):
                name = path.rsplit('/', 1)[-1]
                allowed = {'summary.json', 'metrics.csv', 'causal-dataset.csv', 'future-crash-labels.csv',
                           'chains.jsonl', 'results.jsonl', 'events.jsonl', 'actions.jsonl', 'data-quality.json',
                           'research-dataset.csv', 'research-export-report.json'}
                if name not in allowed or not campaign.run_dir or not (campaign.run_dir / name).is_file():
                    return self.json(404, {'error': 'No such export yet'})
                return self.send(200, (campaign.run_dir / name).read_bytes(), 'application/octet-stream', name)
            if self.command == 'GET' and path in {'/', '/index.html', '/style.css', '/app.js'}:
                name = 'index.html' if path == '/' else path[1:]
                media = {'index.html': 'text/html; charset=utf-8', 'style.css': 'text/css; charset=utf-8',
                         'app.js': 'text/javascript; charset=utf-8'}[name]
                return self.send(200, (ROOT / 'web' / name).read_bytes(), media)
            return self.json(404, {'error': 'Not found'})
        except (ValueError, TypeError) as error:
            return self.json(400, {'error': str(error)})
        except Exception as error:
            return self.json(500, {'error': type(error).__name__})

    def json(self, status, value):
        return self.send(status, json.dumps(value, ensure_ascii=False).encode(), 'application/json; charset=utf-8')

    def send(self, status, raw, media, filename=None):
        try:
            self.send_response(status)
            self.send_header('Content-Type', media)
            self.send_header('Content-Length', str(len(raw)))
            self.send_header('Cache-Control', 'no-store')
            self.send_header('X-Content-Type-Options', 'nosniff')
            self.send_header('Content-Security-Policy', "default-src 'self'; script-src 'self'; style-src 'self'; connect-src 'self'")
            if filename:
                self.send_header('Content-Disposition', f'attachment; filename="{filename}"')
            self.end_headers()
            self.wfile.write(raw)
        except OSError:
            pass


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--host', default='127.0.0.1')
    parser.add_argument('--port', type=int, default=18080)
    parser.add_argument('--bank-url', default=os.environ.get('BANK_URL', 'http://127.0.0.1:18000'))
    parser.add_argument('--output', default='data/runs')
    parser.add_argument('--docker', action='store_true')
    args = parser.parse_args()
    server = ThreadingHTTPServer((args.host, args.port), Handler)
    server.daemon_threads = True
    server.campaign = Campaign(args.bank_url, args.output, args.docker)
    print(f'Incident Lab: http://{args.host}:{args.port}', flush=True)
    try:
        server.serve_forever(poll_interval=.1)
    except KeyboardInterrupt:
        pass
    finally:
        server.campaign.stop_event.set()
        if server.campaign.thread:
            server.campaign.thread.join(timeout=15)
        server.server_close()


if __name__ == '__main__':
    main()
