"""Supervise frozen E1 validation/formal stages and read-only infra invariants.

Adds signal handling and before/after infrastructure UID checks outside the
measurement window. Does not alter placements, workloads, order or statistics.
"""
import argparse
import datetime as dt
import hashlib
import json
import os
from pathlib import Path
import signal
import subprocess
import sys
import time

import e1_campaign as campaign


def infrastructure_key(rows):
    prefixes=('atenet-egress-','atenet-router-','ate-api-server-','ate-controller-',
              'ate-idp-server-','k8s-credential-provider-','ax-server-','ax-postgres-',
              'postgres-','rustfs-')
    return {(p['namespace'],p['name']):(p['uid'],p['node']) for p in rows
            if p['namespace'] in ('ate-system','ax-system') and p['phase']=='Running'
            and p['name'].startswith(prefixes)}


def main():
    p=argparse.ArgumentParser(description=__doc__);p.add_argument('--config',type=Path,required=True)
    p.add_argument('--output',type=Path,required=True);p.add_argument('--plot-python',type=Path,required=True)
    args=p.parse_args();root=args.output.resolve()
    def stop(signum,frame):raise SystemExit(128+signum)
    signal.signal(signal.SIGTERM,stop)
    status=root/'supervisor-status.json'
    def state(value,**fields):campaign.write(status,{'status':value,'at_utc':dt.datetime.now(dt.timezone.utc).isoformat(),**fields})
    state('waiting_for_validation')
    try:
        until=time.monotonic()+3600
        while not (root/'VALIDATED').exists():
            journal=root/'validation-journal.jsonl'
            if journal.exists() and any(json.loads(line)['event']=='run_failed' for line in journal.read_text().splitlines()):
                raise RuntimeError('Physical validation failed; formal sampling is blocked')
            if time.monotonic()>until:raise TimeoutError('Validation did not finish within one hour')
            time.sleep(5)
        events=[json.loads(line) for line in (root/'validation-journal.jsonl').read_text().splitlines()]
        if sum(e['event']=='run_completed' for e in events)!=5 or events[-1]['event']!='batch_finished' or not (root/'cancellation-clean.json').exists():
            raise ValueError('Incomplete smoke/cancellation evidence')
        expected=infrastructure_key(json.loads((root/'path-infrastructure.json').read_text()))
        if len(expected)<8:raise ValueError('Missing frozen infrastructure baseline')
        original=campaign.control.execute
        guards=root/'infrastructure-guards';guards.mkdir(exist_ok=False)
        def checked(c,*positional,**kwargs):
            before=campaign.infrastructure(c)
            if infrastructure_key(before)!=expected:raise ValueError('Infrastructure moved before a formal run')
            result=original(c,*positional,**kwargs)
            after=campaign.infrastructure(c)
            campaign.write(guards/(result['run_id']+'.json'),{'before':before,'after':after,'verified':infrastructure_key(after)==expected})
            if infrastructure_key(after)!=expected:raise ValueError('Infrastructure moved during a formal run')
            return result
        campaign.control.execute=checked
        campaign.write(root/'supervisor-provenance.json',{
            'sha256':hashlib.sha256(Path(__file__).read_bytes()).hexdigest(),
            'source_git':subprocess.check_output(['git','rev-parse','HEAD'],text=True).strip(),
            'scope':'Additional read-only infrastructure UID/location guards outside counters and graceful SIGTERM; frozen E1 workload/plan/order/statistics unchanged'})
        state('formal_running')
        previous=sys.argv
        try:
            sys.argv=['e1_campaign.py','run','--config',str(args.config),'--output',str(root)]
            campaign.main()
        finally:sys.argv=previous
        state('cleaning')
        c=campaign.configure(args.config,root)
        probe=json.loads((root/'probes.json').read_text());ns=probe['namespace']
        meta=json.loads(campaign.m.cl.kube(c,['get','namespace',ns,'-o','json']))['metadata']
        if meta.get('labels',{}).get('cloudlab-e1')!=root.name:raise ValueError('Probe namespace ownership changed')
        campaign.m.cl.kube(c,['delete','namespace',ns,'--wait=true','--timeout=90s'])
        campaign.write(root/'probe-cleanup.json',{'namespace':ns,'removed':True})
        snapshot=Path(__file__).with_name('final_state_snapshot.py')
        source=snapshot.read_text().split('CONFIG, BASELINE = _load_inputs()')[0]
        namespace={'__file__':str(snapshot.resolve())};exec(compile(source,str(snapshot),'exec'),namespace)
        baseline=json.loads(Path(c['NETWORK_BASELINE']).read_text())
        report=namespace['build_report'](c,baseline);report['task']='Six-node E1'
        campaign.write(root/'final-state.json',report)
        state('analyzing')
        subprocess.run([str(args.plot_python.absolute()),str(Path(__file__).with_name('e1_analyze.py')),str(root),'--output',str(root/'analysis'),'--plots'],check=True,
                       env={**os.environ,'MPLCONFIGDIR':'/tmp/colocation-e1-matplotlib'})
        summary=json.loads((root/'analysis/summary.json').read_text())
        state('completed' if (root/'COMPLETED').exists() else 'partial',verified_formal_runs=summary['verified_formal_runs'],primary_runs=summary['primary_runs'],api_calls=0)
    except BaseException as exc:
        state('failed',error_type=type(exc).__name__)
        raise


if __name__=='__main__':main()
