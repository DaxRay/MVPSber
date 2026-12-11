"""Portable development fallback for Docker's restart: unless-stopped."""
import argparse
import json
import subprocess
import sys
import time
from pathlib import Path

from banklab.common import ROOT, append_json, utc


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--port', type=int, default=18000)
    parser.add_argument('--data', default='data/runtime')
    args = parser.parse_args()
    data = Path(args.data).resolve()
    data.mkdir(parents=True, exist_ok=True)
    child = None
    stop_file = data / 'supervisor.stop'
    stop_file.unlink(missing_ok=True)
    (data / 'supervisor.json').write_text(json.dumps({'port': args.port, 'python': sys.executable}), 'utf-8')
    try:
        while not stop_file.exists():
            with (data / 'bank.log').open('a', encoding='utf-8') as log:
                child = subprocess.Popen([sys.executable, '-m', 'banklab.bank', '--port', str(args.port),
                                          '--data', str(data)], cwd=ROOT, stdout=log, stderr=log)
                while child.poll() is None and not stop_file.exists():
                    time.sleep(.02)
                if stop_file.exists():
                    break
                append_json(data / 'supervisor-events.jsonl', {'timestamp': utc(), 'type': 'process_exit',
                            'exit_code': child.returncode, 'pid': child.pid})
                if child.returncode != 70:
                    # Unexpected persistent failures must not turn into a hot restart loop.
                    time.sleep(1)
                time.sleep(.03)
    except KeyboardInterrupt:
        pass
    finally:
        if child and child.poll() is None:
            child.terminate()
            try:
                child.wait(timeout=5)
            except subprocess.TimeoutExpired:
                child.kill()
                child.wait()
        (data / 'supervisor.json').unlink(missing_ok=True)


if __name__ == '__main__':
    main()
