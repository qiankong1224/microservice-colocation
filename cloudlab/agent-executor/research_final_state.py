"""Read-only six-node final audit reusing the frozen original-network guard."""
import argparse
import datetime as dt
import json
from pathlib import Path

import task8_measure as m


def snapshot(config,output):
    c=m.cl.config(config)
    if dt.datetime.fromisoformat(c['EXPIRES_AT'])<=dt.datetime.now(dt.timezone.utc):
        raise ValueError('Lease expired; retain the pre-expiry cleanup evidence and obtain a new lease for live checks')
    baseline=json.loads(Path(c['NETWORK_BASELINE']).read_text())
    source=Path(__file__).with_name('final_state_snapshot.py')
    prefix=source.read_text().split('CONFIG, BASELINE = _load_inputs()')[0]
    namespace={'__file__':str(source.absolute()),'__name__':'read_only_six_node_guard'}
    exec(compile(prefix,str(source),'exec'),namespace)
    report=namespace['build_report'](c,baseline)
    report['task']='Six-node E1/E2/E4 research cleanup audit'
    code=namespace['_final_state_script']({('ax-workers' if n=='node1' else 'cloudlab-'+n):1 for n in m.cl.NODES[1:]})
    # Add only read-only checks to the existing authenticated loopback forward.
    addition="""workspaces=subprocess.check_output(ax+['get','workspaces'],text=True).strip().splitlines()
 states['remaining_workspaces']=len(workspaces)-1
 assert states['remaining_workspaces']==0
 namespaces=json.loads(subprocess.check_output(kc+['get','namespaces','-o','json']))['items']
 states['temporary_research_namespaces']=[n['metadata']['name'] for n in namespaces if n['metadata']['name'].startswith(('coloc-','e1-probes-','cl-policy-')) and n['metadata'].get('labels',{}).get('cloudlab-owner')=='colocation']
 assert not states['temporary_research_namespaces']
 states['temporary_db_private_directories']=[p.name for p in Path('/var/lib/cloudlab-colocation').glob('coloc-*-db-private')]
 assert not states['temporary_db_private_directories']
 """
    code=code.replace(' print(json.dumps(states))',' '+addition+'print(json.dumps(states))')
    report['final_state']=json.loads(m.remote(c,'node0',code))
    output.parent.mkdir(parents=True,exist_ok=True)
    if output.exists():raise ValueError('Preserve earlier audit; choose new output')
    output.write_text(json.dumps(report,indent=2)+'\n');return report


if __name__=='__main__':
    p=argparse.ArgumentParser();p.add_argument('--config',type=Path,required=True);p.add_argument('--output',type=Path,required=True);a=p.parse_args()
    print(json.dumps(snapshot(a.config,a.output),indent=2))
