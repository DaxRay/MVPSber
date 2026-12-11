"""Run the frozen collector, either against real VictoriaMetrics or an explicit offline replay."""
import argparse
import csv
import importlib.util
import json
import math
import sys
import types
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.dont_write_bytecode = True
from banklab.common import verify_upstream


class Response:
    status_code = 200

    def __init__(self, values):
        self.values = values

    def json(self):
        return {'status': 'success', 'data': {'resultType': 'matrix', 'result':
                [{'metric': {}, 'values': self.values}] if self.values else []}}


class Replay:
    """Only the five queries used by the original collector; this is not a PromQL server.

    Uses real observed telemetry, trailing 30-second counter deltas, and counter-reset handling.
    It is a collector compatibility test; it does not validate VictoriaMetrics scrape/rate semantics.
    """
    def __init__(self, path):
        with path.open(encoding='utf-8') as stream:
            self.rows = list(csv.DictReader(stream))

    def get(self, url, params, timeout):
        query = params['query']
        values = []
        for timestamp in range(int(params['start']), int(params['end']) + 1, 5):
            past = [r for r in self.rows if float(r['epoch']) <= timestamp]
            if not past or timestamp - float(past[-1]['epoch']) > 2 or past[-1]['up'] != '1':
                continue
            row = past[-1]
            if query == 'max(mock_app_queue_depth)':
                value = float(row['queue_depth'])
            elif query == 'max(mock_app_anomaly_mode_active)':
                value = float(row['is_anomaly'])
            else:
                window = [r for r in past if timestamp - 30 <= float(r['epoch']) and r['up'] == '1']
                if len(window) < 2:
                    continue
                def increase(column):
                    total = 0.
                    for before, after in zip(window, window[1:]):
                        current, old = float(after[column]), float(before[column])
                        total += current - old if before['boot_id'] == after['boot_id'] else current
                    return max(0., total)
                dt = max(.001, float(window[-1]['epoch']) - float(window[0]['epoch']))
                if query == 'sum(rate(mock_app_requests_total[30s]))':
                    value = increase('requests_total') / dt
                elif query.startswith('sum(rate(mock_app_processing_time_seconds_sum'):
                    n = increase('duration_count')
                    if not n:
                        continue
                    value = increase('duration_sum') / n
                elif query.startswith('sum(rate(container_cpu_usage_seconds_total'):
                    value = increase('process_cpu_seconds') / dt
                else:
                    raise ValueError('Replay does not implement this query: ' + query)
            if math.isfinite(value):
                values.append([timestamp, str(value)])
        return Response(values)


def load_collector(requests_module=None):
    if requests_module is not None:
        sys.modules['requests'] = requests_module
    path = ROOT / 'upstream/metrics-mock-service/run_experiment.py'
    spec = importlib.util.spec_from_file_location('frozen_research_collector', path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--run', default='latest', help='Run directory, or latest in data/runs')
    parser.add_argument('--vm-url', default='http://127.0.0.1:18428')
    parser.add_argument('--replay', action='store_true', help='Explicit offline telemetry replay; no TSDB verification')
    args = parser.parse_args()
    check = verify_upstream()
    if not check['ok']:
        raise SystemExit('Upstream integrity check failed')
    run = max((ROOT / 'data/runs').glob('*/summary.json'), key=lambda p: p.stat().st_mtime).parent if args.run == 'latest' else Path(args.run).resolve()
    summary = json.loads((run / 'summary.json').read_text('utf-8'))
    try:
        if args.replay:
            replay = Replay(run / 'metrics.csv')
            collector = load_collector(types.SimpleNamespace(get=replay.get))
        else:
            collector = load_collector()
        collector.VM_QUERY_RANGE_URL = args.vm_url.rstrip('/') + '/api/v1/query_range'
        df = collector.collect_metrics_from_vm(summary['started_epoch'], summary['ended_epoch'])
    except ModuleNotFoundError as error:
        raise SystemExit(f'Missing dependency {error.name}. Use Dockerfile.research or pip install -r requirements-research.txt')
    df.to_csv(run / 'research-dataset.csv', index=False)
    missing = {column: int(df[column].isna().sum()) for column in df.columns}
    report = {'research': verify_upstream(), 'source': 'offline_telemetry_replay' if args.replay else 'VictoriaMetrics',
              'original_function_executed': True, 'rows': len(df), 'missing': missing,
              'collector_success': bool(len(df)) and not any(missing.values()),
              'semantics': 'is_anomaly is the current fault flag; nearest/interpolation unchanged',
              'limitations': ['No predictive model exists in upstream',
                  'Offline replay is not a substitute for testing the Docker/TSDB stack'] if args.replay else
                  ['No predictive model exists in upstream']}
    (run / 'research-export-report.json').write_text(json.dumps(report, ensure_ascii=False, indent=2), 'utf-8')
    quality_path = run / 'data-quality.json'
    if quality_path.exists():
        quality = json.loads(quality_path.read_text('utf-8'))
        quality.update(original_collector_executed=True, collector_source=report['source'],
                       collector_success=report['collector_success'])
        quality_path.write_text(json.dumps(quality, indent=2), 'utf-8')
    print(json.dumps(report, ensure_ascii=False, indent=2))
    raise SystemExit(0 if report['collector_success'] and report['research']['ok'] else 2)


if __name__ == '__main__':
    main()
