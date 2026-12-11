import concurrent.futures
import json
import tempfile
import unittest
from pathlib import Path

from banklab.chains import generate
from banklab.common import verify_upstream
from banklab.ledger import Ledger, Rejected
from banklab.metrics import Metrics


class CoreTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.ledger = Ledger(Path(self.temp.name) / 'bank.db')

    def tearDown(self):
        self.ledger.db.close()
        self.temp.cleanup()

    def test_concurrent_retries_and_persistence(self):
        def send(_):
            return self.ledger.transfer('client-01', 'client-02', 170, 'same-request')
        with concurrent.futures.ThreadPoolExecutor(max_workers=12) as pool:
            responses = list(pool.map(send, range(60)))
        self.assertEqual(sum(not r['replayed'] for r in responses), 1)
        self.assertEqual(len({r['transaction_id'] for r in responses}), 1)
        self.assertTrue(self.ledger.audit()['ok'])
        reopened = Ledger(Path(self.temp.name) / 'bank.db')
        try:
            self.assertTrue(reopened.transfer('client-01', 'client-02', 170, 'same-request')['replayed'])
            self.assertEqual(reopened.audit()['transactions'], 1)
        finally:
            reopened.db.close()

    def test_conflict_rollback_and_invalid_money(self):
        self.ledger.transfer('client-01', 'client-02', 170, 'key')
        with self.assertRaises(Rejected):
            self.ledger.transfer('client-01', 'client-02', 171, 'key')
        with self.assertRaises(Rejected):
            self.ledger.transfer('merchant', 'client-02', 1, 'empty')
        for amount in (True, 1.5, 0, -1, 1000001):
            with self.assertRaises(Rejected):
                self.ledger.transfer('client-01', 'client-02', amount, 'invalid')
        self.assertEqual(self.ledger.audit()['transactions'], 1)
        self.assertTrue(self.ledger.audit()['ok'])

    def test_chains_are_reproducible_and_distinct(self):
        chains = list(generate())
        self.assertEqual(len(chains), 3000)
        self.assertEqual(chains, list(generate()))
        self.assertEqual(len({json.dumps(c['actions'], sort_keys=True) for c in chains}), 3000)
        self.assertEqual(sum(c['expected'] == 'crash' for c in chains), 600)

    def test_prometheus_histogram_and_error_counter(self):
        metrics = Metrics()
        metrics.observe('POST', '/api/transfer', 200, .02)
        metrics.observe('POST', '/api/transfer', 503, .5)
        raw = metrics.prometheus({'queue_depth': 4, 'anomaly': 'errors', 'pressure': 2, 'boot_id': 'test'})
        self.assertIn('status_code="503"} 1', raw)
        self.assertIn('le="+Inf"} 2', raw)
        self.assertEqual(metrics.snapshot()['errors_total'], 1)

    def test_frozen_research(self):
        self.assertTrue(verify_upstream()['ok'])


if __name__ == '__main__':
    unittest.main()
