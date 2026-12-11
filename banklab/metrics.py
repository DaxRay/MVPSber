import collections
import os
import threading
import time


def memory_bytes():
    if os.name == 'nt':
        import ctypes
        from ctypes import wintypes
        class Counters(ctypes.Structure):
            _fields_ = [('cb', wintypes.DWORD), ('faults', wintypes.DWORD)] + [(n, ctypes.c_size_t) for n in
                ('peak_ws', 'ws', 'peak_paged', 'paged', 'peak_nonpaged', 'nonpaged', 'pagefile', 'peak_pagefile')]
        counters = Counters()
        counters.cb = ctypes.sizeof(counters)
        kernel = ctypes.WinDLL('kernel32', use_last_error=True)
        kernel.GetCurrentProcess.restype = wintypes.HANDLE
        psapi = ctypes.WinDLL('psapi', use_last_error=True)
        psapi.GetProcessMemoryInfo.argtypes = [wintypes.HANDLE, ctypes.c_void_p, wintypes.DWORD]
        if psapi.GetProcessMemoryInfo(kernel.GetCurrentProcess(), ctypes.byref(counters), counters.cb):
            return counters.ws
        return 0
    try:
        with open('/proc/self/statm') as stream:
            return int(stream.read().split()[1]) * os.sysconf('SC_PAGE_SIZE')
    except (OSError, ValueError, IndexError):
        return 0


def container_cpu_seconds():
    # Real cgroup usage in Linux containers, not a synthetic Kubernetes counter.
    try:
        with open('/sys/fs/cgroup/cpu.stat') as stream:
            fields = dict(line.split() for line in stream)
        return int(fields['usage_usec']) / 1_000_000
    except (OSError, KeyError, ValueError):
        try:
            with open('/sys/fs/cgroup/cpuacct/cpuacct.usage') as stream:
                return int(stream.read()) / 1_000_000_000
        except (OSError, ValueError):
            return None


class Metrics:
    BUCKETS = (.01, .05, .1, .25, .5, 1, 2.5, 5, 10)

    def __init__(self):
        self.lock = threading.Lock()
        self.requests = collections.Counter()
        self.hist = {}
        self.started = time.monotonic()
        self.cpu_start = time.process_time()

    def observe(self, method, endpoint, status, duration):
        with self.lock:
            self.requests[(method, endpoint, str(status))] += 1
            data = self.hist.setdefault(endpoint, {'count': 0, 'sum': 0., 'buckets': [0] * len(self.BUCKETS)})
            data['count'] += 1
            data['sum'] += duration
            for i, bound in enumerate(self.BUCKETS):
                data['buckets'][i] += duration <= bound

    def snapshot(self):
        with self.lock:
            return {'requests_total': sum(self.requests.values()),
                    'errors_total': sum(n for (_, _, status), n in self.requests.items() if int(status) >= 500),
                    'duration_sum': sum(h['sum'] for h in self.hist.values()),
                    'duration_count': sum(h['count'] for h in self.hist.values()),
                    'process_cpu_seconds': time.process_time(), 'memory_bytes': memory_bytes(),
                    'uptime_seconds': time.monotonic() - self.started}

    def prometheus(self, extra):
        # Endpoint labels are fixed route names, never account IDs or user input.
        rows = ['# HELP mock_app_requests_total Real completed banking HTTP requests', '# TYPE mock_app_requests_total counter',
                '# TYPE mock_app_processing_time_seconds histogram']
        with self.lock:
            for (method, endpoint, status), value in sorted(self.requests.items()):
                rows.append(f'mock_app_requests_total{{method="{method}",endpoint="{endpoint}",status_code="{status}"}} {value}')
            for endpoint, h in sorted(self.hist.items()):
                for bound, count in zip(self.BUCKETS, h['buckets']):
                    rows.append(f'mock_app_processing_time_seconds_bucket{{endpoint="{endpoint}",le="{bound:g}"}} {count}')
                rows += [f'mock_app_processing_time_seconds_bucket{{endpoint="{endpoint}",le="+Inf"}} {h["count"]}',
                         f'mock_app_processing_time_seconds_sum{{endpoint="{endpoint}"}} {h["sum"]}',
                         f'mock_app_processing_time_seconds_count{{endpoint="{endpoint}"}} {h["count"]}']
        snapshot = self.snapshot()
        rows += [f'# TYPE mock_app_queue_depth gauge', f'mock_app_queue_depth {extra["queue_depth"]}',
                 '# TYPE mock_app_anomaly_mode_active gauge']
        for kind in ('latency', 'errors', 'queue', 'memory'):
            rows.append(f'mock_app_anomaly_mode_active{{anomaly_type="{kind}"}} {int(extra["anomaly"] == kind)}')
        for name, value in snapshot.items():
            rows.append(f'bank_{name} {value}')
        rows += [f'process_cpu_seconds_total {snapshot["process_cpu_seconds"]}',
                 f'process_resident_memory_bytes {snapshot["memory_bytes"]}',
                 f'bank_fault_pressure {extra["pressure"]}',
                 f'bank_boot_info{{boot_id="{extra["boot_id"]}"}} 1']
        cpu = container_cpu_seconds()
        if cpu is not None:
            rows.append(f'container_cpu_usage_seconds_total{{container="mock-service"}} {cpu}')
        return '\n'.join(rows) + '\n'
