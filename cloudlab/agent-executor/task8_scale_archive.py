"""Offline audit and allowlisted archive for the frozen Task 8 nine-role pilot."""
import argparse
from collections import Counter
import datetime as dt
import hashlib
import json
from pathlib import Path
import re
import statistics as st
import tempfile

import task8_scale as scale
from task8_scale_analyze import analyze, load


def require(ok, message):
    if not ok:
        raise ValueError(message)


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def archive(root, state, out, key_file):
    campaign = root / 'campaign-v3'
    prereg = state / 'preregistration-v3.json'
    plan_path = state / 'plan.json'
    protocol = load(prereg)
    frozen = load(state / 'frozen-sources-v3.json')['all_local_sources']
    here = Path(__file__).resolve().parent
    require(all(digest(here / name) == sha for name, sha in frozen.items()), 'Frozen source mismatch')
    require(digest(plan_path) == protocol['plan_sha256'], 'Frozen plan hash mismatch')
    profile = load(root / protocol['profile_run_id'] / 'scale-result.json')
    require(profile['valid'] and profile['cleanup_ok'] and profile['checks']['api_calls'] == 0, 'Invalid profile')
    require(scale.build_plan(profile['messages'], profile['run_id'], 100) == load(plan_path), 'Candidate enumeration mismatch')
    status = load(campaign / 'nine-status.json')
    events = status['events']
    expected = [(event, row['block'], row['strategy']) for row in protocol['schedule']
                for event in ('run_started', 'run_completed')]
    expected += [(e, None, None) for e in ('llm_functional_started', 'llm_functional_completed', 'campaign_completed')]
    require([(e['event'], e.get('block'), e.get('strategy')) for e in events] == expected, 'Unexpected event sequence')
    require(status['completed_scripted_runs'] == events[-1]['scripted_runs'] == 12, 'Run count mismatch')
    require(status['api_calls'] == events[-1]['api_calls'] <= protocol['real_model_validation']['calls_max'], 'API count mismatch')
    runs = [e for e in events if 'result' in e]
    require(len({e['result']['run_id'] for e in runs}) == len(runs) == 13, 'Duplicate run ID')

    with tempfile.TemporaryDirectory() as directory:
        temp = Path(directory)
        (temp / 'preregistration.json').write_bytes(prereg.read_bytes())
        (temp / 'plan.json').write_bytes(plan_path.read_bytes())
        summary, rows, plan = analyze(campaign, temp, temp / 'out')
        files = {p.name: p.read_bytes() for p in (temp / 'out').iterdir()}
    final = load(root / 'final-state.json')
    clean = final['final_state']
    last_counter = max(v['wall_time_ns'] for e in runs for v in e['result']['counter_after'].values())
    last_guard = dt.datetime.fromisoformat(runs[-1]['guard']['at_utc'])
    verified = dt.datetime.fromisoformat(final['verified_at_utc'])
    require(verified > last_guard and verified.timestamp() * 1e9 > last_counter, 'Stale final-state audit')
    require(final['original_addresses_and_default_routes_unchanged'] and final['baseline_sha256'] == final['current_sha256']
            and final['private_qdisc_roots'] == {'node1': ['mq'], 'node2': ['mq']}, 'Final network mismatch')
    require(clean['worker_replicas'] == {'ax-workers': 1, 'cloudlab-node2': 1}
            and clean['credential_directory_empty'] and clean['native_pool_labels_absent']
            and not any(clean[k] for k in ('active_or_suspended_ax_tasks', 'remaining_gateways',
                                           'experiment_lock_present', 'controller_credential_present',
                                           'owned_helper_jobs_remaining')), 'Final cleanup mismatch')
    proof = []
    for event in runs:
        measured = event['result']
        run = measured['run_id']
        real = event['event'] == 'llm_functional_completed'
        base = campaign / ('llm-functional' if real else 'scripted')
        folder = base / run
        record = load(folder / 'scale-result.json')
        require(record['fixture_copies'] == measured['fixture_copies'] == protocol['fixture_copies'], 'Wrong fixture scale')
        require(measured['plan_sha256'] == protocol['plan_sha256'], 'Run plan mismatch')
        require(event['guard']['network_unchanged'], 'Network guard failed')
        require(record['roles'] == plan['strategies'][record['strategy']]['placement'], 'Wrong role plan')
        receipts = [json.loads(line) for line in (folder / 'native-delete.log').read_text().splitlines()]
        require(receipts == [{'action': 'deleted', 'name': run + '-' + n} for n in ('node1', 'node2')], 'Missing template receipts')
        workflow = record['workflow']
        traces = workflow['coordinator_traces'] + workflow['validator_traces'] + [
            t for report in workflow['reports'].values() for label in ('sql', 'analysis', 'report')
            for t in report[label + '_traces']]
        api = [t['model'] for t in traces if t['model']['api_call']]
        proof.append({'run_id': run, 'mode': record['mode'], 'strategy': record['strategy'], 'roles': record['roles'],
                      'branch_checks': workflow['audit'], 'template_deletion_receipts': receipts,
                      'api_calls': len(api), 'model_http_body_bytes': {
                          side: sum(t['http_' + side + '_body_bytes'] for t in api) for side in ('request', 'response')}})
    require(Counter(p['mode'] for p in proof) == {'scripted': 12, 'llm': 1}, 'Wrong mode counts')
    for subdir, mode in (('scripted', 'scripted'), ('llm-functional', 'llm')):
        require({p.name for p in (campaign / subdir).glob('coloc-*') if p.is_dir()}
                == {p['run_id'] for p in proof if p['mode'] == mode}, 'Unjournaled run directory')
    metrics = ('cross_actor_envelope_bytes', 'estimated_private_application_bytes', 'private_nic_tx_bytes',
               'private_nic_rx_bytes', 'workflow_ms', 'controller_wall_ms', 'counter_window_mean_seconds',
               'idle_tx_bytes_per_second')
    distributions = {name: {metric: {'mean': st.mean(values), 'median': st.median(values),
                                       'sd': st.stdev(values), 'min': min(values), 'max': max(values)}
                            for metric in metrics for values in [[r[metric] for r in rows if r['strategy'] == name]]}
                     for name in plan['strategies']}
    failures = {}
    for name in ('initial', 'campaign-v2'):
        old = load((root if name == 'initial' else root / name) / 'nine-status.json')
        failures[name] = {k: old[k] for k in ('status', 'completed_scripted_runs', 'api_calls')}
        failures[name]['events'] = [{k: e[k] for k in ('event', 'error_type') if k in e}
                                    for e in old['events'] if 'failed' in e['event']]
    for name, obj in {'audit.json': proof, 'distributions.json': distributions, 'earlier-batches.json': failures,
                      'frozen-source-hashes.json': frozen, 'preregistration.json': protocol, 'plan.json': plan,
                      'final-state.json': final, 'protocol-amendment.json': load(state / 'protocol-amendment-v3.json'),
                      'archive-provenance.json': {'execution_commit': '54518be', 'campaign': 'campaign-v3',
                          'journal_sha256': digest(campaign / 'nine-journal.jsonl'),
                          'readiness_ssh_retries': len(load(state / 'ssh-handshake-retries-v3.json')),
                          'llm_calls': summary['real_model_functional']['api_calls']}}.items():
        files[name] = (json.dumps(obj, indent=2, ensure_ascii=False) + '\n').encode()
    files['nine-agent-comparison.png'] = (root / 'analysis-v3/nine-agent-comparison.png').read_bytes()
    key = key_file.read_bytes().strip()  # Negative match only; never output or persist the credential.
    require(bool(key), 'Empty scan reference')
    private = re.compile(rb'-----BEGIN [^-\r\n]*PRIVATE KEY-----|eyJ[A-Za-z0-9_-]{15,}\.[A-Za-z0-9_-]{15,}\.[A-Za-z0-9_-]{15,}|/home/|(?im:^\s*kind:\s*Secret\b)')
    for name, data in files.items():
        require(key not in data and not private.search(data), 'Sensitive pattern in ' + name)
    manifest = {n: hashlib.sha256(data).hexdigest() for n, data in sorted(files.items())}
    files['manifest-sha256.json'] = (json.dumps(manifest, indent=2) + '\n').encode()
    out.mkdir(parents=True, exist_ok=False)
    for name, data in files.items():
        (out / name).write_bytes(data)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    for arg in ('root', 'state', 'output', 'key-file'):
        parser.add_argument('--' + arg, type=Path, required=True)
    args = parser.parse_args()
    archive(args.root, args.state, args.output, args.key_file)