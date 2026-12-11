"""Seeded scenarios, with no neural network dependency or hidden generation costs."""
import argparse
import json
import random
from pathlib import Path


def generate(count=3000, seed=20261211):
    rng = random.Random(seed)
    profiles = ['healthy'] * 12 + ['slow', 'errors', 'queue', 'healthy',
                'crash_queue', 'crash_memory', 'crash_errors', 'crash_latency']
    for index in range(count):
        profile = profiles[index % len(profiles)]
        chain_id = f's{seed}-c{index + 1:05}'
        source, target = rng.sample(range(1, 21), 2)
        client, recipient = f'client-{source:02}', f'client-{target:02}'
        amount = rng.randint(1, 5000)
        transfer = {'method': 'POST', 'path': '/api/transfer', 'body': {
            'source': client, 'target': recipient, 'amount_cents': amount,
            'idempotency_key': chain_id + '-transfer'}}
        actions = [
            {'method': 'GET', 'path': '/api/accounts'},
            {'method': 'POST', 'path': '/api/deposit', 'body': {'target': client,
                'amount_cents': amount * 2, 'idempotency_key': chain_id + '-deposit'}},
            transfer, {**transfer},  # Deliberate retry of one committed operation.
            {'method': 'POST', 'path': '/api/payment', 'body': {'source': client,
                'amount_cents': amount // 2 + 1, 'idempotency_key': chain_id + '-payment'}},
            {'method': 'POST', 'path': '/api/withdraw', 'body': {'source': client,
                'amount_cents': amount // 3 + 1, 'idempotency_key': chain_id + '-withdraw'}},
            {'method': 'POST', 'path': '/api/reports', 'body': {}},
        ]
        tail = actions[4:]
        rng.shuffle(tail)
        actions[4:] = tail  # Order of the deposit and transfer stays valid.
        if profile.startswith('crash_'):
            # Twenty real report requests drive bounded resource/error pressure.
            # No action can directly kill the process.
            actions = [{'method': 'POST', 'path': '/api/reports', 'body': {
                'account_id': f'client-{rng.randint(1, 20):02}',
                'period_days': rng.choice([7, 14, 30, 60]),
                'report_id': chain_id + f'-report-{j}'}} for j in range(rng.randint(22, 27))]
        else:
            actions += [{'method': 'POST', 'path': '/api/reports', 'body': {}} for _ in range(rng.randint(0, 3))]
        yield {'id': chain_id, 'profile': profile, 'seed': seed,
               'expected': 'crash' if profile.startswith('crash_') else 'healthy' if profile == 'healthy' else 'degraded',
               'actions': actions}


def write(path, count=3000, seed=20261211):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open('w', encoding='utf-8') as stream:
        for chain in generate(count, seed):
            stream.write(json.dumps(chain, ensure_ascii=False) + '\n')
    return path


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--count', type=int, default=3000)
    parser.add_argument('--seed', type=int, default=20261211)
    parser.add_argument('--output', default='data/chains.jsonl')
    args = parser.parse_args()
    print(write(args.output, args.count, args.seed))


if __name__ == '__main__':
    main()
