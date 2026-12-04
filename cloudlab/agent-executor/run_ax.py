"""One coordinated AX relay experiment. No platform redeployment, netem or public-network changes.

Run on node0 with an explicit context. Failures are saved and exit nonzero.
External wall_ms includes the initiator's AX SSH/control overhead; agent elapsed
is recorded separately. Historical measurements keep their original definitions.
"""
import argparse
import json
import os
from pathlib import Path
import subprocess
import time

from ax_runtime import Session, HERE, add_arguments, terminate_on_signal
import placement


def parser():
    p = argparse.ArgumentParser(description=__doc__)
    add_arguments(p)
    p.add_argument('--rounds', type=int, default=2)
    p.add_argument('--latency-ms', type=float, default=25)
    p.add_argument('--real', action='store_true', help='explicitly call paid model API')
    return p


def result_from(output, rounds, mode):
    lines = [line[7:] for line in output.splitlines() if line.startswith('RESULT ')]
    if len(lines) != 1:
        raise ValueError('Expected exactly one agent RESULT')
    result = json.loads(lines[0])
    if result.get('status') != 'ok' or result.get('error') or result.get('rounds') != rounds or result.get('mode') != mode:
        raise ValueError('Agent failed, mode differs, or rounds incomplete')
    return result


def run_round(args):
    if not 1 <= args.rounds <= 200 or not 0 <= args.latency_ms <= 1000:
        raise ValueError('rounds must be 1..200 and latency-ms 0..1000')
    key = os.environ.get('DEEPSEEK_API_KEY', '').strip() if args.real else ''
    if args.real and not key:
        raise ValueError('--real requires DEEPSEEK_API_KEY; mock fallback is forbidden')
    model = os.environ.get('DEEPSEEK_MODEL', 'deepseek-chat')
    mode = 'llm' if args.real else 'mock'
    with Session(args) as session:
        placement.KC = session.kubectl
        rec = {'schema_version': 2, 'run_id': session.id, 'layout': args.layout,
               'rounds': args.rounds, 'mode': mode, 'model': model if args.real else None,
               'latency_ms': args.latency_ms, 'transport': 'ax-relay-http',
               'payload': 'short sales text (not 32KB)', 'valid': False,
               'status': 'failed', 'measurement': 'initiator AX SSH wall time',
               'netem_evidence': os.environ.get('CLOUDLAB_NETEM_EVIDENCE')}
        rec.update(extra_rtt_ms=None, rtt_verified=False)
        child = None
        try:
            evidence = rec['netem_evidence']
            if evidence:
                delay = int((Path(evidence) / 'RTT_VERIFIED').read_text().strip())
                if delay not in (5, 10):
                    raise ValueError('Unsupported RTT evidence')
                rec.update(extra_rtt_ms=delay, pod_rtt_verified=True,
                           calibration_scope='Boutique Pod network; AX proxy path unverified')
            relay = session.relay(real=args.real)
            tasks = [session.task(s, gateway=True) for s in ('a', 'b')]
            for task in tasks:
                session.upload(task, 'agent_llm.py', (HERE / 'agent_llm.py').read_text())
                if args.real:
                    session.upload(task, 'dk', key, private=True)
            actual = placement.task_nodes(tasks)
            valid, reason = placement.check_layout(actual, args.layout)
            rec.update(placement=actual, placement_reason=reason, placement_valid=valid)
            if not valid:
                raise RuntimeError('Physical placement mismatch: ' + reason)
            common = ['--relay', relay, '--rounds', str(args.rounds),
                      '--latency-ms', str(args.latency_ms)]
            if args.real:
                common += ['--real', '--model', model]
            def agent(task, role, peer, start=False):
                return session.axcli + ['ssh', task, '--', 'python3', '/tmp/agent_llm.py',
                    '--role', role, '--name', task, '--peer', peer, *common,
                    *(['--start'] if start else [])]
            # Use a file, not an unconsumed pipe which can deadlock on long RESULTs.
            with (session.out / 'responder.log').open('w') as log:
                child = subprocess.Popen(agent(tasks[1], 'report', tasks[0]),
                    stdout=log, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL,
                    env={**os.environ, 'KUBECONFIG': '/etc/kubernetes/admin.conf', 'AX_SERVER': ''})
                time.sleep(2)
                t0 = time.monotonic()
                from ax_runtime import command
                aout = command(agent(tasks[0], 'analysis', tasks[1], True), timeout=600)
                rec['wall_ms'] = round((time.monotonic() - t0) * 1000, 3)
                (session.out / 'initiator.log').write_text(aout)
                child.wait(timeout=90)
            if child.returncode:
                raise RuntimeError('Responder SSH failed')
            bout = (session.out / 'responder.log').read_text()
            rec['agents'] = [result_from(o, args.rounds, mode) for o in (aout, bout)]
            final_placement = placement.task_nodes(tasks)
            if final_placement != actual:
                raise RuntimeError('Placement changed during measurement')
            rec.update(valid=True, status='ok', placement_after=final_placement)
        except BaseException as exc:
            rec['error'] = type(exc).__name__  # do not persist secrets in errors
            raise
        finally:
            if child and child.poll() is None:
                child.terminate()
                try:
                    child.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    child.kill(); child.wait()
            (session.out / 'result.json').write_text(json.dumps(rec, indent=2) + '\n')
    rec['cleanup_ok'] = True
    (session.out / 'result.json').write_text(json.dumps(rec, indent=2) + '\n')
    print(json.dumps(rec), flush=True)
    return rec


def main(argv=None):
    args = parser().parse_args(argv)
    with terminate_on_signal():
        return run_round(args)


if __name__ == '__main__':
    main()
