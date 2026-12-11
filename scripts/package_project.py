"""Package source, seeded scenarios and experiment evidence; omit browser caches and live databases."""
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def main():
    target = ROOT.parent / 'BankIncidentLab.zip'
    count = 0
    with zipfile.ZipFile(target, 'w', compression=zipfile.ZIP_DEFLATED, compresslevel=6) as archive:
        for path in sorted(ROOT.rglob('*')):
            if not path.is_file():
                continue
            rel = path.relative_to(ROOT)
            if '.git' in rel.parts or '__pycache__' in rel.parts or any(part.startswith('browser-') for part in rel.parts):
                continue
            if rel.parts[:2] == ('data', 'runtime'):
                continue
            if path.suffix in {'.pyc', '.sqlite3', '.log'} or path.name.endswith(('-wal', '-shm', '.stop')):
                continue
            archive.write(path, 'BankIncidentLab/' + rel.as_posix())
            count += 1
    with zipfile.ZipFile(target) as archive:
        assert archive.testzip() is None
        assert 'BankIncidentLab/start-local.cmd' in archive.namelist()
        assert 'BankIncidentLab/VALIDATION.json' in archive.namelist()
    print(f'{target}\n{count} files; {target.stat().st_size:,} bytes; CRC check passed')


if __name__ == '__main__':
    main()
