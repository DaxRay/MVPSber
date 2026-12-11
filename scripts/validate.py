"""One-process-tree integration test, usable on Windows and Linux."""
import argparse
import json
import os
import socket
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from banklab.campaign import Campaign
from banklab.common import request, verify_upstream


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--count', type=int, default=40)
    parser.add_argument('--output', default='data/validation')
    parser.add_argument('--mode', choices=['fast', 'research'], default='fast')
    args = parser.parse_args()
    output = (ROOT / args.output).resolve()
    output.mkdir(parents=True, exist_ok=True)
    runtime = output / 'runtime'
    runtime.mkdir(exist_ok=True)
    with socket.socket() as sock:
        sock.bind(('127.0.0.1', 0))
        port = sock.getsockname()[1]
    bank_url = f'http://127.0.0.1:{port}'
    flags = subprocess.CREATE_NO_WINDOW if os.name == 'nt' else 0
    with (runtime / 'supervisor.log').open('w', encoding='utf-8') as log:
        supervisor = subprocess.Popen([sys.executable, '-m', 'banklab.supervisor', '--port', str(port),
            '--data', str(runtime)], cwd=ROOT, stdout=log, stderr=log, creationflags=flags)
    campaign = Campaign(bank_url, output / 'runs')
    try:
        ready = campaign.wait_ready(timeout=15)
        payload = {'source': 'client-01', 'target': 'client-02', 'amount_cents': 123, 'idempotency_key': 'integration-persist'}
        assert request(bank_url + '/api/transfer', payload)[1]['replayed'] is False
        assert request(bank_url + '/api/transfer', payload)[1]['replayed'] is True
        campaign.start(args.count, 20261211, args.mode)
        while campaign.thread.is_alive():
            campaign.thread.join(timeout=10)
            print(json.dumps({k: campaign.state[k] for k in ('status', 'completed', 'total', 'crashes', 'restarts')}) , flush=True)
        assert campaign.state['status'] == 'finished', campaign.state
        assert campaign.state['completed'] == args.count
        assert campaign.state['unexpected'] == 0
        assert campaign.state['crashes'] == (args.count // 20) * 4 + max(0, args.count % 20 - 16)
        assert campaign.state['crashes'] == campaign.state['restarts']
        assert campaign.state['ledger_audit']['ok']
        assert request(bank_url + '/api/transfer', payload)[1]['replayed'] is True
        assert verify_upstream()['ok']
        with (runtime / 'supervisor-events.jsonl').open(encoding='utf-8') as stream:
            exits = [json.loads(line) for line in stream]
        assert len(exits) == campaign.state['crashes']
        assert all(e['exit_code'] == 70 for e in exits)
        report = {'ok': True, 'count': args.count, 'actual_process_exits': len(exits),
                  'restarts': campaign.state['restarts'], 'ledger_audit': campaign.state['ledger_audit'],
                  'idempotency_survived_restart': True, 'research': verify_upstream(),
                  'run_dir': campaign.run_dir.relative_to(ROOT).as_posix(), 'docker_tested': False}
        (output / 'verification.json').write_text(json.dumps(report, ensure_ascii=False, indent=2), 'utf-8')
        print(json.dumps(report, ensure_ascii=False), flush=True)
    finally:
        campaign.stop_event.set()
        if campaign.thread:
            campaign.thread.join(timeout=5)
        (runtime / 'supervisor.stop').touch()
        try:
            supervisor.wait(timeout=10)
        except subprocess.TimeoutExpired:
            supervisor.terminate()
            supervisor.wait(timeout=5)


if __name__ == '__main__':
    main()
