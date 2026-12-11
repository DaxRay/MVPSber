"""Summarize actual local checks, keeping deployment limitations explicit."""
import json
import shutil
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from banklab.campaign import Campaign
from banklab.common import utc, verify_upstream


def main():
    runs = {}
    for folder in ('full-validation', 'research-validation', 'final-validation'):
        evidence = ROOT / 'data' / folder / 'verification.json'
        if not evidence.exists():
            continue
        record = json.loads(evidence.read_text('utf-8'))
        run = ROOT / record['run_dir'].replace('\\', '/')
        campaign = Campaign('http://127.0.0.1:0', run.parent)
        campaign.run_dir = run
        campaign.state = json.loads((run / 'summary.json').read_text('utf-8'))
        campaign.make_exports()
        record['data_quality'] = json.loads((run / 'data-quality.json').read_text('utf-8'))
        runs[folder] = record
    candidates = list((ROOT / 'data/research-validation/runs').glob('*/research-export-report.json'))
    export = max(candidates, key=lambda p: p.stat().st_mtime) if candidates else None
    contracts = ROOT / 'artifacts/research-contract-checks.json'
    ui = ROOT / 'artifacts/ui-verification.json'
    report = {'created_utc': utc(), 'research': verify_upstream(), 'integration': runs,
              'original_collector': json.loads(export.read_text('utf-8')) if export else None,
              'research_contracts': json.loads(contracts.read_text('utf-8')) if contracts.exists() else None,
              'ui': json.loads(ui.read_text('utf-8')) if ui.exists() else None,
              'deployment': {'docker_binary_available': shutil.which('docker') is not None, 'docker_stack_tested': False,
                             'restart_verified_with': 'local subprocess supervisor',
                             'reason': 'These integration checks use the local supervisor, not Docker'},
              'model_prediction_quality': {'evaluated': False, 'reason': 'Upstream contains no trained predictive model'}}
    (ROOT / 'VALIDATION.json').write_text(json.dumps(report, ensure_ascii=False, indent=2), 'utf-8')
    print(json.dumps({key: {'chains': value['count'], 'crashes': value['actual_process_exits'],
                           'labels': value['data_quality']['future_label_counts']} for key, value in runs.items()}, indent=2))


if __name__ == '__main__':
    main()
