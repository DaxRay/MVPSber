"""SQLite transactions; integer minor currency units; durable idempotency."""
import hashlib
import json
import sqlite3
import threading
from pathlib import Path


class Rejected(Exception):
    def __init__(self, message, status=422):
        super().__init__(message)
        self.status = status


class Ledger:
    INITIAL_TOTAL = 1_000_000_000_000

    def __init__(self, path):
        Path(path).parent.mkdir(parents=True, exist_ok=True)
        self.db = sqlite3.connect(path, check_same_thread=False, isolation_level=None, timeout=10)
        self.lock = threading.RLock()
        self.db.execute('PRAGMA journal_mode=WAL')
        self.db.execute('PRAGMA synchronous=FULL')
        self.db.executescript('''
            CREATE TABLE IF NOT EXISTS accounts (id TEXT PRIMARY KEY, balance INTEGER NOT NULL CHECK(balance >= 0));
            CREATE TABLE IF NOT EXISTS ledger (
                id INTEGER PRIMARY KEY, idem TEXT NOT NULL UNIQUE, fingerprint TEXT NOT NULL,
                source TEXT NOT NULL, target TEXT NOT NULL, amount INTEGER NOT NULL CHECK(amount > 0),
                created TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now')));
        ''')
        with self.lock:
            if self.db.execute('SELECT COUNT(*) FROM accounts').fetchone()[0] == 0:
                self.db.execute('BEGIN IMMEDIATE')
                try:
                    for index in range(1, 21):
                        self.db.execute('INSERT INTO accounts VALUES (?, ?)', (f'client-{index:02}', 1_000_000))
                    self.db.execute('INSERT INTO accounts VALUES (?, ?)', ('merchant', 0))
                    self.db.execute('INSERT INTO accounts VALUES (?, ?)', ('treasury', self.INITIAL_TOTAL - 20_000_000))
                    self.db.execute('COMMIT')
                except BaseException:
                    self.db.execute('ROLLBACK')
                    raise

    def accounts(self):
        with self.lock:
            return [{'id': row[0], 'balance_cents': row[1]} for row in self.db.execute('SELECT id,balance FROM accounts ORDER BY id')]

    def transfer(self, source, target, amount, key):
        if type(amount) is not int or not 1 <= amount <= 1_000_000:
            raise Rejected('amount_cents must be an integer from 1 to 1000000')
        if not isinstance(key, str) or not 1 <= len(key) <= 160:
            raise Rejected('idempotency_key is required (1..160 characters)')
        if not isinstance(source, str) or not isinstance(target, str) or source == target:
            raise Rejected('Source and target must be different account IDs')
        fingerprint = hashlib.sha256(json.dumps([source, target, amount]).encode()).hexdigest()
        with self.lock:
            self.db.execute('BEGIN IMMEDIATE')
            try:
                old = self.db.execute('SELECT id,fingerprint FROM ledger WHERE idem=?', (key,)).fetchone()
                if old:
                    if old[1] != fingerprint:
                        raise Rejected('Idempotency key already used with a different payload', 409)
                    self.db.execute('COMMIT')
                    return {'transaction_id': old[0], 'replayed': True}
                balance = self.db.execute('SELECT balance FROM accounts WHERE id=?', (source,)).fetchone()
                exists = self.db.execute('SELECT 1 FROM accounts WHERE id=?', (target,)).fetchone()
                if balance is None or not exists:
                    raise Rejected('Account not found', 404)
                if balance[0] < amount:
                    raise Rejected('Insufficient funds', 409)
                self.db.execute('UPDATE accounts SET balance=balance-? WHERE id=?', (amount, source))
                self.db.execute('UPDATE accounts SET balance=balance+? WHERE id=?', (amount, target))
                cursor = self.db.execute('INSERT INTO ledger(idem,fingerprint,source,target,amount) VALUES (?,?,?,?,?)',
                                         (key, fingerprint, source, target, amount))
                self.db.execute('COMMIT')
                return {'transaction_id': cursor.lastrowid, 'replayed': False}
            except BaseException:
                self.db.execute('ROLLBACK')
                raise

    def audit(self):
        with self.lock:
            total, minimum = self.db.execute('SELECT SUM(balance),MIN(balance) FROM accounts').fetchone()
            count = self.db.execute('SELECT COUNT(*) FROM ledger').fetchone()[0]
            # Independently reconstruct every account from committed postings.
            mismatches = []
            for account in self.accounts():
                name = account['id']
                initial = (self.INITIAL_TOTAL - 20_000_000 if name == 'treasury' else
                           0 if name == 'merchant' else 1_000_000)
                incoming = self.db.execute('SELECT COALESCE(SUM(amount),0) FROM ledger WHERE target=?', (name,)).fetchone()[0]
                outgoing = self.db.execute('SELECT COALESCE(SUM(amount),0) FROM ledger WHERE source=?', (name,)).fetchone()[0]
                if account['balance_cents'] != initial + incoming - outgoing:
                    mismatches.append(name)
            integrity = self.db.execute('PRAGMA quick_check').fetchone()[0]
            return {'ok': total == self.INITIAL_TOTAL and minimum >= 0 and not mismatches and integrity == 'ok',
                    'total_cents': total, 'expected_total_cents': self.INITIAL_TOTAL,
                    'minimum_balance_cents': minimum, 'transactions': count,
                    'posting_mismatches': mismatches, 'sqlite_check': integrity}
