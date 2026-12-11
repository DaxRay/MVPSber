"""Start the portable demo. A real Docker installation is not needed for this mode."""
import argparse
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from banklab.common import request, verify_upstream


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--bank-port', type=int, default=18000)
    parser.add_argument('--ui-port', type=int, default=18080)
    args = parser.parse_args()
    if not verify_upstream()['ok']:
        raise SystemExit('Upstream integrity check failed')
    # Never attach the runner to an unrelated service already using these ports.
    import socket
    for port in (args.bank_port, args.ui_port):
        with socket.socket() as sock:
            sock.bind(('127.0.0.1', port))
    flags = subprocess.CREATE_NO_WINDOW if sys.platform == 'win32' else 0
    processes = []
    data = ROOT / 'data/runtime'
    data.mkdir(parents=True, exist_ok=True)
    try:
        with (data / 'supervisor.log').open('a', encoding='utf-8') as log:
            processes.append(subprocess.Popen([sys.executable, '-m', 'banklab.supervisor', '--port', str(args.bank_port)],
                             cwd=ROOT, stdout=log, stderr=log, creationflags=flags))
        processes.append(subprocess.Popen([sys.executable, '-m', 'banklab.controller', '--port', str(args.ui_port),
                         '--bank-url', f'http://127.0.0.1:{args.bank_port}'], cwd=ROOT, creationflags=flags))
        print(f'Open http://127.0.0.1:{args.ui_port} — Ctrl+C to stop.', flush=True)
        while all(child.poll() is None for child in processes):
            time.sleep(.2)
    except KeyboardInterrupt:
        pass
    finally:
        (data / 'supervisor.stop').touch()
        # Controller receives termination only after requests have stopped; bank is a child of supervisor.
        for child in reversed(processes):
            if child.poll() is None:
                try:
                    child.wait(timeout=2)
                except subprocess.TimeoutExpired:
                    child.terminate()
                    child.wait(timeout=5)


if __name__ == '__main__':
    main()
