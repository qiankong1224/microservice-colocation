"""Serial second-round campaign with explicit gates and owned cleanup.

No paid models. E1 API-site ablation runs before E4 validation/repetitions.
The original frozen E4 schedule is copied byte-for-byte, never edited.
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

import e1_campaign as e1
from e1_supervisor import infrastructure_key
import e4_collect
import research_final_state

HERE=Path(__file__).resolve().parent
REPO=HERE.parents[1]


def plot_interpreter(path):
    # Resolving a venv's python symlink selects the base interpreter and loses
    # that environment's packages. Keep the executable's original directory.
    return path.absolute()


def run(args):
    config=args.config.resolve();root=args.outdir.resolve();plot=plot_interpreter(args.plot_python)
    resume=args.resume_after_e1
    c=e1.m.cl.config(config)
    minimum=4 if resume else 8
    if len(e1.m.cl.NODES)!=6 or dt.datetime.fromisoformat(c['EXPIRES_AT'])-dt.datetime.now(dt.timezone.utc)<dt.timedelta(hours=minimum):raise ValueError('Insufficient verified six-node lease including cleanup reserve')
    if not plot.is_file() or not root.is_relative_to(REPO/'cloudlab/results'):raise ValueError('Local plot interpreter and owned result directory required')
    # Local-only dependency check before starting any remote work.
    subprocess.run([str(plot),'-c','import matplotlib'],check=True,capture_output=True,timeout=30,
        env={**os.environ,'MPLCONFIGDIR':str(REPO/'cloudlab/.state/matplotlib')})
    artifact=json.loads(args.artifact_prepared.read_text())
    if artifact['lease_expires_at']!=c['EXPIRES_AT'] or len(artifact['wheels'])!=9:raise ValueError('Pinned Data artifact must belong to this lease')
    status=root/'pipeline.json';active=None;study=root/'e1-control'
    current_git=subprocess.check_output(['git','rev-parse','HEAD'],text=True).strip()
    if resume:
        state=json.loads(status.read_text());summary=json.loads((study/'analysis/summary.json').read_text())
        if state['status']!='failed' or state['lease_expires_at']!=c['EXPIRES_AT'] or summary['primary_runs']!=48 or summary['api_calls']!=0:raise ValueError('Only an already verified complete E1 can continue without resampling')
        if not any(e['phase']=='e1-figures' and e['event']=='failed' for e in state['events']):raise ValueError('This continuation is restricted to the local plotting failure')
        frozen=hashlib.sha256((study/'freeze.json').read_bytes()).hexdigest()
        if (study/'COMPLETED').read_text().strip()!=frozen or (study/'VALIDATED').read_text().strip()!=frozen:raise ValueError('E1 completion freeze mismatch')
        if hashlib.sha256((study/'formal-journal.jsonl').read_bytes()).hexdigest()!=summary['journal_sha256']:raise ValueError('Analyzed E1 data changed')
        if any((root/p).exists() for p in ('e4-pilot','e4-repeat','e4-frozen-repeat-plan.json')):raise ValueError('E4 already started; never silently replay a batch')
        if (study/'figures').exists():raise ValueError('Preserve existing figures; inspect the failed rendering separately')
        original=status.read_bytes()
        with (root/'pipeline-at-plot-failure.json').open('xb') as file:file.write(original)
        state.update(continuation_source_git=current_git,previous_pipeline_sha256=hashlib.sha256(original).hexdigest())
        state['prior_error_type']=state.pop('error_type',None)
        state['preserved_e1_sha256']={str(p.relative_to(root)):hashlib.sha256(p.read_bytes()).hexdigest() for p in
            [study/'formal-journal.jsonl',study/'analysis/runs.csv',study/'analysis/summary.json',study/'analysis/paired-api-effect.csv']}
    else:
        root.mkdir(parents=True,exist_ok=False);state={'status':'starting','phase':'initial','paid_model_calls':0,'lease_expires_at':c['EXPIRES_AT'],
            'source_git':current_git,'events':[]}
    def event(phase,kind,**fields):
        state['phase']=phase;state['events'].append({'utc':dt.datetime.now(dt.timezone.utc).isoformat(),'phase':phase,'event':kind,**fields})
        status.write_text(json.dumps(state,indent=2)+'\n');print(json.dumps({'phase':phase,'event':kind,**fields}),flush=True)
    def command(phase,argv,timeout):
        nonlocal active
        event(phase,'started')
        with (root/(phase+'.log')).open('xb') as log:
            active=subprocess.Popen(argv,stdout=log,stderr=subprocess.STDOUT,start_new_session=True,
                env={**os.environ,'MPLCONFIGDIR':str(root/'matplotlib-cache')})
            event(phase,'launched',pid=active.pid)
            try:code=active.wait(timeout=timeout)
            except BaseException:
                if active.poll() is None:
                    active.send_signal(signal.SIGINT)
                    try:active.wait(timeout=360)
                    except subprocess.TimeoutExpired:raise RuntimeError('Owned child did not finish cleanup; recovery inspection required')
                raise
            finally:active=None
        if code:raise RuntimeError(phase+' failed; inspect classified owned log')
        event(phase,'completed')
    def py(name,*values):return [sys.executable,str(HERE/name),*[str(x) for x in values]]
    def infrared(name):
        rows=e1.infrastructure(c);(root/name).write_text(json.dumps(rows,indent=2)+'\n');return infrastructure_key(rows)
    try:
        state['status']='running';event('initial','lease_checked');e1.m.cl.network_guard(c)
        if not resume:
            for phase in ('prepare','validate','run'):
                command('e1-'+phase,py('e1_control_ablation.py',phase,'--config',config,'--output',study),7200 if phase!='run' else 14400)
            if not (study/'COMPLETED').exists():raise RuntimeError('E1 incomplete; preserve partial block and do not start another study')
            command('e1-cleanup',py('e1_control_ablation.py','cleanup','--config',config,'--output',study),900)
            command('e1-analysis',py('e1_control_analyze.py',study,'--output',study/'analysis'),300)
        else:event('continuation','verified_e1_preserved',source_git=current_git)
        command('e1-figures-recovery' if resume else 'e1-figures',[str(plot),str(HERE/'round2_present.py'),str(study/'analysis'),'--kind','e1','--output',str(study/'figures')],300)
        expected=infrared('e4-infrastructure-baseline.json')
        for kind in ('pilot','repeat'):
            output=root/('e4-'+kind)
            command_args=py('e4_campaign.py','--config',config,'--outdir',output,'--artifact-prepared',args.artifact_prepared.resolve())
            if kind=='repeat':
                plan=REPO/'cloudlab/evidence/2026-12-29-p2-offline/e4-future-repeat-plan.json';copy=root/'e4-frozen-repeat-plan.json'
                with copy.open('xb') as file:file.write(plan.read_bytes())
                state['e4_repeat_plan_sha256']=hashlib.sha256(copy.read_bytes()).hexdigest()
                command_args+=['--repeat-plan',str(copy),'--validated-pilot',str(root/'e4-pilot')]
            command('e4-'+kind,command_args,10800)
            if infrared('e4-'+kind+'-infrastructure-after.json')!=expected:raise RuntimeError('Persistent infrastructure changed during E4')
            event('e4-'+kind+'-collect','started');receipt=e4_collect.collect(c,output);event('e4-'+kind+'-collect','completed',**receipt)
            analysis=py('e4_analyze.py',output)
            if kind=='repeat':analysis+=['--repeat-plan',str(root/'e4-frozen-repeat-plan.json')]
            command('e4-'+kind+'-analysis',analysis,300)
            if kind=='repeat':
                command('e4-repeat-figures',[str(plot),str(HERE/'round2_present.py'),str(output/'analysis'),'--kind','e4','--output',str(output/'figures')],300)
        event('final-audit','started');research_final_state.snapshot(config,root/'final-state.json')
        state['status']='completed';event('final-audit','completed')
    except BaseException as exc:
        state.update(status='failed',error_type=type(exc).__name__);event(state['phase'],'failed',error_type=type(exc).__name__)
        if (study/'freeze.json').is_file():
            try:command('recovery-e1-probes',py('e1_control_ablation.py','cleanup','--config',config,'--output',study),900)
            except BaseException as cleanup_error:event('recovery-e1-probes','needs_inspection',error_type=type(cleanup_error).__name__)
        try:research_final_state.snapshot(config,root/'failure-final-state.json')
        except BaseException as audit_error:event('failure-final-audit','needs_inspection',error_type=type(audit_error).__name__)
        raise
    return state


if __name__=='__main__':
    p=argparse.ArgumentParser();p.add_argument('--config',type=Path,required=True);p.add_argument('--outdir',type=Path,required=True)
    p.add_argument('--plot-python',type=Path,required=True);p.add_argument('--artifact-prepared',type=Path,required=True)
    p.add_argument('--resume-after-e1',action='store_true');a=p.parse_args()
    signal.signal(signal.SIGTERM,lambda *_:(_ for _ in ()).throw(KeyboardInterrupt('Graceful campaign stop')))
    run(a)
