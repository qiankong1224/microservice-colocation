"""Scripted-only nine-agent repeated campaign, with separate short-test evidence."""
import argparse
import datetime as dt
import hashlib
import json
from pathlib import Path
import random
import shutil
import signal
import statistics as st
import subprocess
import time
import uuid

import task8_scale as scale
import task8_scale_control as ctl
from task8_batch import guard
from task8_scale_analyze import STRATEGIES, verify_one


def require(ok, detail):
    if not ok:
        raise ValueError(detail)


def sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def schedule(seed):
    rng = random.Random(seed)
    orders = []
    for _ in range(3):
        labels = list(STRATEGIES)
        rng.shuffle(labels)
        square = [[labels[(i + j) % 4] for j in (0, 1, 3, 2)] for i in range(4)]
        rng.shuffle(square)
        orders.extend(square)
    return orders


def dump(path, data):
    with path.open('x') as f:
        json.dump(data, f, indent=2)
        f.write('\n')


def snapshot(script, output, c=None, baseline=None):
    # Reuse the previously verified read-only snapshot, without its old output writer.
    source, separator, _ = script.read_text().partition('out=repo/')
    require(bool(separator), 'Unrecognized snapshot script')
    ns = {'__file__': str(script.resolve())}
    if c is not None:
        ns['CONFIG'] = c
    if baseline is not None:
        ns['BASELINE'] = baseline
    exec(compile(source, str(script), 'exec'), ns)
    dump(output, ns['report'])


def timeline(folder):
    record = json.loads((folder / 'scale-result.json').read_text())
    by_role = {}
    for role in scale.ROLES:
        by_role[role] = [e for line in (folder / (role + '.log')).read_text().splitlines()
                         if line.startswith('{') for e in [json.loads(line)] if e['event'].startswith('v4_')]
    edges = {}
    for message in record['messages']:
        ident = message['request_id']
        a, b = message['source'], message['destination']
        send, = [e for e in by_role[a] if e['event'] == 'v4_send' and e['request_id'] == ident]
        recv, = [e for e in by_role[b] if e['event'] == 'v4_receive' and e['request_id'] == ident]
        require(ident not in edges and min(send['duration_ns'], recv['duration_ns']) >= 0, 'Bad timeline edge')
        edges[ident] = {**message, 'send': send, 'receive': recv}
    origin, = [e['time_unix_ns'] for e in by_role['coordinator'] if e['event'] == 'v4_origin']
    reports = {e['branch']: (e['time_unix_ns']-origin)/1e6 for e in by_role['report'] if e['event'] == 'v4_report_ready'}
    require(set(reports) == set(scale.BRANCHES) and len(edges) == 14, 'Incomplete timeline')
    critical = []
    current = edges['audited']
    while True:
        critical.append(current['request_id'])
        preds = [e for e in edges.values() if e['destination'] == current['source']
                 and e['receive']['end_ns'] <= current['send']['start_ns']]
        if not preds:
            break
        current = max(preds, key=lambda e: e['receive']['end_ns'])
        require(current['request_id'] not in critical, 'Cyclic timeline')
    tools = {role: [e for e in events if e['event'] == 'v4_tool'] for role, events in by_role.items()}
    # All cases are released together after Quality; earlier report times are intermediate.
    release = (edges['audited']['receive']['end_ns']-origin)/1e6
    return {'report_ready_ms_wall_clock': reports, 'case_validated_completion_ms': dict.fromkeys(reports, release),
            'critical_dependency_edges': critical[::-1], 'critical_elapsed_ms': release,
            'cross_host_timestamp_warning': 'Report-ready offsets use host wall clocks; poll wait is not link latency.',
            'messages': list(edges.values()), 'tool_spans': tools}


def summarize(output):
    events = [json.loads(line) for line in (output/'journal.jsonl').read_text().splitlines()]
    completed = [e for e in events if e['event'] == 'formal_completed']
    blocks = [e['block'] for e in events if e['event'] == 'block_completed']
    require(len({e['run_id'] for e in completed}) == len(completed), 'Duplicate formal run ID')
    rows = {b: {e['strategy']: verify_one(output/'formal', e) for e in completed if e['block'] == b} for b in blocks}
    require(all(set(g) == set(STRATEGIES) for g in rows.values()), 'Incomplete committed block')
    metrics = ('private_nic_tx_bytes', 'private_nic_rx_bytes', 'workflow_ms', 'controller_wall_ms',
               'cross_actor_envelope_bytes', 'estimated_private_application_bytes')
    summary = {'completed_blocks': blocks, 'formal_runs': len(completed), 'api_calls': 0,
               'excluded_incomplete_block_runs': [e['run_id'] for e in completed if e['block'] not in blocks],
               'per_block': rows, 'strategies': {}}
    if blocks:
        for name in STRATEGIES:
            summary['strategies'][name] = {}
            for metric in metrics:
                observed = [rows[b][name][metric] for b in blocks]
                delta = [rows[b][name][metric]-rows[b]['staged'][metric] for b in blocks]
                summary['strategies'][name][metric] = {
                    'mean': st.mean(observed), 'median': st.median(observed), 'min': min(observed), 'max': max(observed),
                    'paired_differences_vs_staged': delta, 'difference_mean': st.mean(delta),
                    'difference_sd': st.stdev(delta) if len(delta) > 1 else None}
    dump(output/'summary.json', summary)


class ControlledCancel(RuntimeError):
    pass


def canceled(_):
    raise ControlledCancel('Intentional pre-GO cancellation')


def execute(args):
    started = time.monotonic()
    c = ctl.m.cl.config(args.config)
    expiry = dt.datetime.fromisoformat(c['EXPIRES_AT'])
    hard = started + min(8*3600, (expiry-dt.datetime.now(dt.timezone.utc)).total_seconds())
    require(hard-started >= 7200, 'Insufficient lease for short tests, a block, and cleanup')
    baseline = json.loads(args.baseline.read_text())
    plan = json.loads(args.plan.read_text())
    require(sha(args.plan) == 'e253507be1101d62052e4d9b0ec7775ec6a310e57a0f61df8d30bb3e19dcaa1f', 'Not the frozen v3 plan')
    for entry in plan['strategies'].values():
        scale.validate_roles(entry['placement'])
    orders = schedule(args.seed)
    frozen = {p: sha(p) for p in ctl.m.HERE.glob('*.py') if p.name.startswith(('task7_', 'task8_'))
              or p.name in ('ax_runtime.py', 'placement.py', 'relay.py')}
    frozen[args.snapshot] = sha(args.snapshot)
    frozen[args.config] = sha(args.config)
    frozen[args.baseline] = sha(args.baseline)
    args.output.mkdir(parents=True, exist_ok=False)
    frozen_plan = args.output / 'plan.json'
    shutil.copyfile(args.plan, frozen_plan)
    frozen[frozen_plan] = sha(frozen_plan)
    dump(args.output / 'preregistration.json', {'seed': args.seed, 'orders': orders, 'max_blocks': 12,
         'max_runs': 48, 'api_budget': 0, 'fixture_copies': 100, 'lease_expiry': expiry.isoformat(),
         'source_git': subprocess.check_output(['git', 'rev-parse', 'HEAD'], text=True).strip(),
         'sha256': {p.name: v for p, v in frozen.items()}, 'cleanup_margin_seconds': 3600,
         'analysis': 'Only complete blocks; within-block differences versus staged; retained partials and failures.'})
    # Private staging paths: no changes to the v3 remote code/results directories.
    campaign = ctl.m.REMOTE+'/repeat-'+uuid.uuid4().hex[:12]
    ctl.CODE, ctl.RESULTS = campaign+'/code', campaign+'/results'
    dump(args.output / 'private-remote-paths.json', {'code': ctl.CODE, 'results': ctl.RESULTS})
    journal = args.output / 'journal.jsonl'
    journal.touch(exist_ok=False)

    def emit(event, **fields):
        rec = {'event': event, 'utc': dt.datetime.now(dt.timezone.utc).isoformat(), **fields}
        with journal.open('a') as f:
            f.write(json.dumps(rec)+'\n')
        print(json.dumps({k: v for k, v in rec.items() if k != 'result'}), flush=True)

    def frozen_check():
        require(all(sha(p) == h for p, h in frozen.items()), 'Frozen local input drift')

    with ctl.Connections(c) as rpc:
        c['_rpc'] = rpc
        try:
            snapshot(args.snapshot, args.output/'preflight.json', c, baseline)
            active = ctl.m.remote(c, 'node0', """from pathlib import Path
count=0
for p in Path('/proc').glob('[0-9]*/cmdline'):
 try: args=p.read_bytes().split(bytes([0]))
 except OSError: continue
 if any(a.endswith(b'/task8_scale_run.py') for a in args): count+=1
print(count)
""")
            require(active.strip() == b'0', 'Existing remote scale controller')
            dump(args.output/'network-guard-before.json', guard(c, baseline))
            dump(args.output/'counter-preflight.json', ctl.m.counters(c))
            ctl.m.remote(c, 'node0', f"from pathlib import Path; p=Path({campaign!r}); p.mkdir(mode=0o700); (p/'results').mkdir(mode=0o700)")
            dump(args.output/'prepared.json', ctl.prepare(c))
            try:
                ctl.execute(c, args.output/'cancellation', 100, 'staged', frozen_plan,
                            trace_v4=True, ready_hook=canceled)
            except ControlledCancel:
                folder = args.output/'cancellation'
                evidence, = folder.glob('*-failed.json')
                failed = json.loads(evidence.read_text())
                run = folder/failed['run_id']
                audit = json.loads((run/'session.json').read_text())
                require(not failed['measurement_started'] and not (run/'GO').exists()
                        and not audit['owned_tasks'] and not audit['cleanup_errors']
                        and audit['native_pool_labels_restored'], 'Cancellation cleanup not proved')
                snapshot(args.snapshot, args.output/'cancellation-clean.json', c, baseline)
                emit('cancellation_passed', run_id=failed['run_id'])
            else:
                raise ValueError('Expected cancellation did not occur')

            def measured(strategy, group, block):
                frozen_check()
                require(time.monotonic()+3600+1500 < hard, 'Insufficient safe margin for next run')
                guard(c, baseline)
                emit(group+'_started', block=block, strategy=strategy)
                dest = args.output/group
                result = ctl.execute(c, dest, 100, strategy, frozen_plan, trace_v4=True)
                record = verify_one(dest, {'result': result, 'block': block})
                require(record['api_calls'] == 0 and record['questions_passed'] == 3, 'Scripted quality gate')
                path = dest/result['run_id']
                dump(path/'timeline.json', timeline(path))
                guard(c, baseline)
                emit(group+'_completed', block=block, strategy=strategy, run_id=result['run_id'], result=result)

            for name in STRATEGIES:
                measured(name, 'smoke', 0)
            snapshot(args.snapshot, args.output/'short-tests-clean.json', c, baseline)
            for block, order in enumerate(orders, 1):
                if time.monotonic()+3600+4*1500 >= hard:
                    emit('budget_stop', completed_blocks=block-1)
                    break
                for name in order:
                    measured(name, 'formal', block)
                emit('block_completed', block=block)
        except BaseException as exc:
            emit('campaign_failed', error_type=type(exc).__name__)
            raise
        finally:
            dump(args.output/'ssh-handshakes.json', rpc.handshake_retries)
            try:
                snapshot(args.snapshot, args.output/'final-state.json', c, baseline)
            finally:
                summarize(args.output)
    emit('campaign_finished')


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ('config', 'baseline', 'plan', 'snapshot', 'output'):
        parser.add_argument('--'+name, type=Path, required=True)
    parser.add_argument('--seed', type=int, default=81209)
    args = parser.parse_args()
    def stop(_signum, _frame):
        raise KeyboardInterrupt('Stop requested')
    signal.signal(signal.SIGTERM, stop)
    execute(args)