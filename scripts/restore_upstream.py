"""Materialize the pinned GitHub snapshot without changing a single byte."""
import base64
import hashlib
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def main():
    bundle = json.loads((ROOT / 'scripts/upstream-bundle.json').read_text('utf-8'))
    target = ROOT / 'upstream/metrics-mock-service'
    lock = {'repository': bundle['repository'], 'commit': bundle['commit'], 'files': {}}
    for item in bundle['files']:
        relative = Path(item['path'])
        if relative.is_absolute() or '..' in relative.parts:
            raise ValueError('Unsafe upstream path')
        raw = base64.b64decode(item['content']) if item['encoding'] == 'base64' else item['content'].encode('utf-8')
        blob = hashlib.sha1(b'blob ' + str(len(raw)).encode() + b'\0' + raw).hexdigest()
        if blob != item['sha']:
            raise ValueError(f'Git blob mismatch: {relative}')
        path = target / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        if path.exists() and path.read_bytes() != raw:
            raise ValueError(f'Refusing to overwrite modified research: {relative}')
        path.write_bytes(raw)
        lock['files'][item['path']] = hashlib.sha256(raw).hexdigest()
    (ROOT / 'research-lock.json').write_text(json.dumps(lock, indent=2) + '\n', 'utf-8')
    print(f"Verified and restored {len(lock['files'])} upstream files at {lock['commit']}")


if __name__ == '__main__':
    main()
