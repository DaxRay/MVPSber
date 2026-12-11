"""Reproducible contract checks of the frozen research; no cluster changes."""
import ast
import asyncio
import json
import sys
import types
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / 'scripts'))
sys.dont_write_bytecode = True
from banklab.common import verify_upstream
from research_export import load_collector, Response


def main():
    base = ROOT / 'upstream/metrics-mock-service'
    assert verify_upstream()['ok']
    state_namespace = {}
    exec(compile((base / 'app/core/state.py').read_text('utf-8'), 'frozen_state', 'exec'), state_namespace)
    state = state_namespace['chaos_state']

    class Gauge:
        def labels(self, **kwargs):
            return self
        def set(self, value):
            pass

    class BackgroundTasks:
        def add_task(self, *args):
            pass

    chaos_tree = ast.parse((base / 'app/api/chaos.py').read_text('utf-8'))
    inject = next(node for node in chaos_tree.body if isinstance(node, ast.AsyncFunctionDef) and node.name == 'inject_anomaly')
    inject.decorator_list = []  # Isolate HTTP entrypoint; the original function body is untouched.
    module = ast.Module(body=[ast.ImportFrom(module='__future__', names=[ast.alias(name='annotations')], level=0), inject], type_ignores=[])
    namespace = {'chaos_state': state, 'ANOMALY_ACTIVE': Gauge(), 'Query': lambda default, **kwargs: default}
    exec(compile(ast.fix_missing_locations(module), 'isolated_original_inject', 'exec'), namespace)
    error_message = None
    try:
        asyncio.run(namespace['inject_anomaly'](BackgroundTasks(), 'errors', True, 20.))
    except ValueError as error:
        error_message = str(error)
    assert error_message and 'errors_anomaly' in error_message
    assert state.error_anomaly is False

    def sparse_get(url, params, timeout):
        values = [[10, '100'], [20, '200']]
        if 'anomaly' in params['query']:
            values = [[10, '0'], [20, '1']]
        return Response(values)
    collector = load_collector(types.SimpleNamespace(get=sparse_get))
    frame = collector.collect_metrics_from_vm(0., 20.)
    assert frame.iloc[0]['queue_depth'] == 100.
    assert frame.iloc[0]['timestamp'] == '1970-01-01 00:00:00'
    # This executes the actual collector body, not a rewritten alignment approximation.
    strings = [n.value for n in ast.walk(ast.parse((base / 'run_experiment.py').read_text('utf-8')))
               if isinstance(n, ast.Constant) and isinstance(n.value, str)]
    assert 'max(mock_app_anomaly_mode_active)' in strings
    assert not any('status_code=' in value for value in strings)
    result = {'checks_passed': True, 'research': verify_upstream(), 'confirmed': {
        'errors_entrypoint': error_message,
        'future_alignment': {'feature_timestamp': 0, 'first_observation_timestamp': 10,
                             'queue_depth_at_zero': float(frame.iloc[0]['queue_depth'])},
        'current_injection_label': True, 'no_5xx_ratio_query': True},
        'method': 'Original entrypoint body isolated with HTTP/task stubs; original collector called with sparse API responses',
        'predictive_model_evaluated': False}
    output = ROOT / 'artifacts'
    output.mkdir(exist_ok=True)
    (output / 'research-contract-checks.json').write_text(json.dumps(result, indent=2, ensure_ascii=False), 'utf-8')
    print(json.dumps(result, indent=2, ensure_ascii=False))


if __name__ == '__main__':
    main()
