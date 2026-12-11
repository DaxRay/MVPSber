import datetime
import hashlib
import json
import urllib.error
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def utc():
    return datetime.datetime.now(datetime.timezone.utc).isoformat(timespec='milliseconds')


def request(url, data=None, timeout=5):
    raw = None if data is None else json.dumps(data).encode()
    req = urllib.request.Request(url, data=raw, headers={'Content-Type': 'application/json'})
    # Local services must not be sent through a user's HTTP proxy.
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    try:
        with opener.open(req, timeout=timeout) as response:
            return response.status, json.loads(response.read())
    except urllib.error.HTTPError as error:
        body = error.read()
        try:
            return error.code, json.loads(body)
        except ValueError:
            return error.code, {'error': body.decode(errors='replace')}


def verify_upstream():
    lock = json.loads((ROOT / 'research-lock.json').read_text('utf-8'))
    base = ROOT / 'upstream/metrics-mock-service'
    changed = [p for p, sha in lock['files'].items()
               if not (base / p).is_file() or hashlib.sha256((base / p).read_bytes()).hexdigest() != sha]
    extra = [str(p.relative_to(base)) for p in base.rglob('*')
             if p.is_file() and p.relative_to(base).as_posix() not in lock['files']
             and '__pycache__' not in p.parts]
    return {'ok': not changed and not extra, 'commit': lock['commit'],
            'files': len(lock['files']), 'changed': changed, 'extra': extra}


def append_json(path, value):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open('a', encoding='utf-8') as stream:
        stream.write(json.dumps(value, ensure_ascii=False) + '\n')
