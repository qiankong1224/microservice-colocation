"""Offline derived report for a finished nine-agent repeat campaign; no cluster access."""
import argparse
from collections import Counter
import csv
import hashlib
import json
from pathlib import Path
import random
import statistics as st

from task8_scale_analyze import STRATEGIES, verify_one
from task8_scale_repeat import timeline


def bootstrap_interval(differences):
    """Exploratory percentile interval; resample whole block differences."""
    if len(differences) < 4:
        return None
    rng = random.Random(81210)
    means = sorted(st.mean(rng.choices(differences, k=len(differences))) for _ in range(10000))
    return [means[249], means[9749]]


def analyze(root, output):
    journal = (root / 'journal.jsonl').read_bytes()
    events = [json.loads(line) for line in journal.splitlines()]
    prereg = json.loads((root / 'preregistration.json').read_text())
    failures = [event for event in events if event['event'] == 'campaign_failed']
    if not events or events[-1]['event'] not in ('campaign_finished', 'campaign_failed'):
        raise ValueError('Campaign has not reached a terminal event')
    scheduled = [(i, name) for i, block in enumerate(prereg['orders'], 1) for name in block]
    for kind in ('formal_started', 'formal_completed'):
        observed = [(e['block'], e['strategy']) for e in events if e['event'] == kind]
        if observed != scheduled[:len(observed)]:
            raise ValueError(f'{kind} is not a frozen sequence prefix')
    completed = [e for e in events if e['event'] == 'formal_completed']
    committed = [e['block'] for e in events if e['event'] == 'block_completed']
    if committed != list(range(1, len(committed)+1)) or len({e['run_id'] for e in completed}) != len(completed):
        raise ValueError('Invalid block or run identity')
    rows = []
    edge_rows = []
    for e in completed:
        folder = root / 'formal' / e['run_id']
        row = verify_one(root / 'formal', e)
        trace = timeline(folder)
        if trace != json.loads((folder / 'timeline.json').read_text()) or row['api_calls'] or row['mode'] != 'scripted':
            raise ValueError('Timeline drift or non-scripted run')
        m = e['result']
        row.update(in_primary=e['block'] in committed, critical_elapsed_ms=trace['critical_elapsed_ms'],
                   post_idle_tx_bytes_per_second=sum(v['tx_bytes']/v['elapsed_seconds'] for v in m['post_idle_private_nic'].values()))
        for node, counters in m['private_nic'].items():
            for key in ('tx_bytes', 'rx_bytes', 'elapsed_seconds'):
                row[node+'_'+key] = counters[key]
        for branch, value in trace['report_ready_ms_wall_clock'].items():
            row[branch+'_report_ready_ms'] = value
        for role, spans in trace['tool_spans'].items():
            row[role+'_tool_ms'] = sum(v['duration_ms'] for v in spans)
        for edge in trace['messages']:
            edge_rows.append({'run_id': e['run_id'], 'block': e['block'], 'strategy': e['strategy'],
                              **{k: edge[k] for k in ('request_id', 'source', 'destination', 'message_bytes')},
                              'send_ms': edge['send']['duration_ns']/1e6, 'receive_wait_ms': edge['receive']['duration_ns']/1e6})
        rows.append(row)
    primary = {(r['block'], r['strategy']): r for r in rows if r['in_primary']}
    if set(primary) != {(b, n) for b in committed for n in STRATEGIES}:
        raise ValueError('Committed block missing a strategy')
    distributions = {}
    for name in STRATEGIES:
        distributions[name] = {}
        for metric in ('private_nic_tx_bytes', 'private_nic_rx_bytes', 'workflow_ms', 'controller_wall_ms',
                       'cross_actor_envelope_bytes', 'estimated_private_application_bytes'):
            if not committed:
                continue
            values = [primary[b, name][metric] for b in committed]
            delta = [primary[b, name][metric]-primary[b, 'staged'][metric] for b in committed]
            distributions[name][metric] = {'mean': st.mean(values), 'median': st.median(values), 'range': [min(values), max(values)],
                'paired_differences_vs_staged': delta, 'difference_mean': st.mean(delta),
                'difference_sd': st.stdev(delta) if len(delta) > 1 else None, 'exploratory_bootstrap_95ci': bootstrap_interval(delta)}
    summary = {'journal_sha256': hashlib.sha256(journal).hexdigest(), 'events': dict(Counter(e['event'] for e in events)),
               'terminal_event': events[-1]['event'], 'complete_blocks': committed, 'primary_runs': len(primary),
               'completed_formal_runs': len(rows), 'completed_smoke_runs': sum(e['event'] == 'smoke_completed' for e in events),
               'model_calls_in_completed_formal_runs': sum(r['api_calls'] for r in rows),
               'final_state': json.loads((root/'final-state.json').read_text()) if (root/'final-state.json').exists() else None,
               'failures': failures, 'strategies': distributions,
               'scope': f'Complete blocks from {root.name} only; past campaigns and smoke excluded. Bootstrap intervals are descriptive.'}
    output.mkdir(parents=True, exist_ok=False)
    for name, values in [('runs.csv', rows), ('edges.csv', edge_rows)]:
        if values:
            with (output / name).open('x', newline='') as f:
                writer = csv.DictWriter(f, fieldnames=list(values[0]))
                writer.writeheader()
                writer.writerows(values)
    with (output / 'report.json').open('x') as f:
        json.dump(summary, f, indent=2)
        f.write('\n')


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('root', type=Path)
    parser.add_argument('--output', type=Path, required=True)
    args = parser.parse_args()
    analyze(args.root, args.output)
