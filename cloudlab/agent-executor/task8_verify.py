"""Offline verification and paired uncertainty for the full frozen Task 8 schedule."""
import argparse
from collections import Counter
import hashlib
import json
from math import sqrt
from pathlib import Path
import statistics as st

from task7_run import CASES, grade, parse_workflow, validate_placement
from task7_tools import aggregate
from task8_analyze import read_runs, write_csv
from task8_plan import graph_from_record, score


def load(path):
    return json.loads(path.read_text())


def require(condition, message):
    if not condition:
        raise ValueError(message)


def paired_stats(baseline, recommended):
    d = [b - a for a, b in zip(baseline, recommended, strict=True)]
    # Two-sided 95% Student-t quantiles for the preregistered n=3 and n=8.
    critical = {3: 4.30265273, 8: 2.36462425}[len(d)]
    mean, sd = st.mean(d), st.stdev(d)
    half_width = critical * sd / sqrt(len(d))
    return {'baseline_mean': st.mean(baseline), 'recommended_mean': st.mean(recommended),
            'difference_mean': mean, 'difference_median': st.median(d), 'difference_sd': sd,
            'difference_min': min(d), 'difference_max': max(d),
            'difference_ci95_t': [mean - half_width, mean + half_width],
            'negative': sum(x < 0 for x in d), 'zero': d.count(0), 'positive': sum(x > 0 for x in d)}


def verify(root, schedule_path, plans):
    status = load(root / 'batch-status.json')
    journal = [json.loads(line) for line in (root / 'formal-journal.jsonl').read_text().splitlines()]
    schedule = load(schedule_path)
    blocks = schedule['pairs']
    require(status['status'] == 'completed' and status['events'] == journal, 'Unfinished or inconsistent journal')
    require(hashlib.sha256(schedule_path.read_bytes()).hexdigest() == status['schedule_sha256'], 'Schedule digest mismatch')
    counts = Counter((b['mode'], b['context_bytes']) for b in blocks)
    require(counts == {('scripted', 0): 8, ('scripted', 131072): 8, ('llm', 0): 3}, 'Unexpected schedule counts')
    expected = [(b['pair_id'], event, variant) for b in blocks for event, variant in [
        ('pre_pair_guard', None), *((e, v) for v in b['order'] for e in ('run_started', 'run_completed')),
        ('pair_completed', None)]] + [(None, 'batch_completed', None)]
    require(expected == [(e.get('pair_id'), e['event'], e.get('variant')) for e in journal], 'Schedule order or terminal event mismatch')
    golden_path = Path(__file__).resolve().parent / 'fixtures/task7-golden.json'
    golden, digest = load(golden_path), hashlib.sha256(golden_path.read_bytes()).hexdigest()
    by_id = {c['id']: c for c in CASES}
    cases = [by_id[k] for k in ('region', 'product', 'day')]
    rows = read_runs(root)
    blocks_by_id = {b['pair_id']: b for b in blocks}
    events = [e for e in journal if e['event'] == 'run_completed']
    require({p.name for p in root.glob('coloc-*') if p.is_dir()} == {r['run_id'] for r in rows}, 'Unexpected/missing run directory')
    for event in journal:
        if event['event'] in ('pre_pair_guard', 'pair_completed'):
            require(event['state']['network_unchanged'], 'Network guard failed')
    for row, event in zip(rows, events, strict=True):
        run = row['run_id']
        directory = root / run
        record, session = load(directory / 'task7-result.json'), load(directory / 'session.json')
        block = blocks_by_id[row['pair_id']]
        plan_path = plans / Path(block['plan']['path']).name
        require(hashlib.sha256(plan_path.read_bytes()).hexdigest() == block['plan']['sha256'] == row['plan_sha256'], run + ': plan hash')
        roles = load(plan_path)[row['variant']]['placement']
        require(record['placement_policy'] == {'variant': row['variant'], 'roles': roles}, run + ': frozen placement')
        validate_placement(record['placement'], 'split')
        require((row['mode'], row['sql_context_bytes']) == (block['mode'], block['context_bytes']), run + ': condition')
        require(record['golden_sha256'] == digest, run + ': golden hash')
        workflow = parse_workflow((directory / 'coordinator.log').read_text())
        require(workflow == record['workflow'] and workflow['run_id'] == run, run + ': workflow trace')
        require(grade(workflow, cases, golden, row['mode']) == record['checks'], run + ': golden checks')
        for case in workflow['cases']:
            case_id = case['case_id']
            sql = case['stages']['sql']['result']
            require(aggregate(sql, {'group_column': 'group_key', 'value_column': 'revenue_cents'}) == golden[case_id], run + ': SQL result ' + case_id)
            require((directory / (case_id + '-report.md')).read_text() == case['stages']['report']['result']['markdown'], run + ': report artifact ' + case_id)
        require(session['run_id'] == run and session['status'] == 'finished' and session['cleanup_errors'] == [], run + ': cleanup')
        deleted = [json.loads(line) for line in (directory / 'native-delete.log').read_text().splitlines()]
        require(deleted == [{'action': 'deleted', 'name': run + '-' + n} for n in ('node1', 'node2')], run + ': template deletion audit')
        require(row['api_calls'] == event['api_calls'] and (row['mode'] == 'llm' or not row['api_calls']), run + ': API count')
        m = event['result']
        require(m['status'] == 'ok' and m['topology_before'] == m['topology_after'], run + ': topology')
        models = {t['model']['model'] for c in workflow['cases']
                  for traces in [c['coordinator_traces'], *(s['traces'] for s in c['stages'].values())]
                  for t in traces if t['model'].get('api_call')}
        row['models_returned'] = json.dumps(sorted(models))
        for node in ('node1', 'node2'):
            for moment in ('before', 'after'):
                row[f'{node}_mem_available_{moment}_bytes'] = m[f'counter_{moment}'][node]['memory_bytes']['MemAvailable']
        for direction in ('tx', 'rx'):
            metric = direction + '_bytes'
            for node in ('node1', 'node2'):
                before, after = m['counter_before'][node], m['counter_after'][node]
                gap = after[metric] - before[metric]
                require(gap == m['private_nic'][node][metric] and gap >= 0, run + ': invalid NIC delta')
            require(row['private_nic_' + metric] == sum(m['private_nic'][n][metric] for n in ('node1', 'node2')), run + ': NIC sum')
        waits = session.get('startup_capacity_waits', [])
        row.update(score(graph_from_record(record), roles))
        require(row['cross_actor_messages'] == 12, run + ': cross-role message count')
        row.update({role + '_node': roles[role] for role in sorted(roles)})
        row.update(startup_capacity_retries=len(waits), startup_capacity_wait_s=sum(w['wait_seconds'] for w in waits))
    used = status['profile_api_calls'] + sum(r['api_calls'] for r in rows)
    require(used == status['api_calls_used'] == journal[-1]['api_calls_used'] <= schedule['api_calls_cap_including_profile'], 'API budget mismatch')
    require(len(blocks) == status['completed_pairs'] == journal[-1]['completed_pairs'] and len(rows) == 2 * len(blocks), 'Pair count mismatch')
    return rows


def compare(rows):
    metrics = ('private_nic_tx_bytes', 'private_nic_rx_bytes', 'case_mean_ms', 'controller_wall_ms',
               'cross_actor_envelope_bytes', 'estimated_private_application_bytes', 'counter_window_mean_seconds',
               'idle_tx_bytes_per_second', 'api_elapsed_ms')
    by_pair = {(r['pair_id'], r['variant']): r for r in rows}
    conditions = []
    for mode, context in (('scripted', 0), ('scripted', 131072), ('llm', 0)):
        a = [r for r in rows if (r['mode'], r['sql_context_bytes'], r['variant']) == (mode, context, 'baseline')]
        b = [by_pair[r['pair_id'], 'recommended'] for r in a]
        conditions.append({'mode': mode, 'sql_context_bytes': context, 'pairs': len(a), 'metrics': {
            m: paired_stats([r[m] for r in a], [r[m] for r in b]) for m in metrics}})
    return conditions


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('root', type=Path)
    parser.add_argument('--schedule', type=Path, required=True)
    parser.add_argument('--plans', type=Path, required=True)
    parser.add_argument('--output', type=Path, required=True)
    args = parser.parse_args()
    rows = verify(args.root, args.schedule, args.plans)
    summary = {'difference': 'recommended minus baseline', 'interval_method': 'exploratory paired Student-t, 95%',
               'conditions': compare(rows)}
    args.output.mkdir(parents=True, exist_ok=False)
    write_csv(args.output / 'verified-runs.csv', [dict(sorted(row.items())) for row in rows])
    (args.output / 'paired-uncertainty.json').write_text(json.dumps(summary, indent=2) + '\n')


if __name__ == '__main__':
    main()