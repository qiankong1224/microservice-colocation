"""Independent six-node E1 evidence verification and descriptive pilot analysis."""
import argparse
from collections import Counter, defaultdict
import csv
import hashlib
import json
from pathlib import Path
import shutil
import statistics as st
import tempfile

import e1_plan
from task8_scale import ROLES, BRANCHES, validate_roles
from task8_scale_run import grade
from task8_scale_repeat import timeline
from task8_measure import counter_delta


def verify(root,event,plan,*,ablation=False):
    measured=event['result'];run=measured['run_id'];folder=root/'formal'/run
    plan_path=root/'plan.json' if ablation else root/'frozen/plan.json'
    if measured['plan_sha256']!=hashlib.sha256(plan_path.read_bytes()).hexdigest():raise ValueError('Frozen plan digest mismatch')
    record=json.loads((folder/'scale-result.json').read_text());audit=json.loads((folder/'session.json').read_text())
    if measured!=json.loads((folder/'scale-measurement.json').read_text()):raise ValueError('Journal/measurement mismatch')
    if record['mode']!='scripted' or measured['status']!='ok' or not record['valid'] or not record['cleanup_ok']:
        raise ValueError('Invalid workflow status/mode')
    if audit['cleanup_errors'] or audit['owned_tasks'] or not audit['native_pool_labels_restored'] or audit['status']!='finished':
        raise ValueError('Cleanup evidence failed')
    expected=plan['strategies'][event['strategy']]['placement'];validate_roles(record['roles'],e1_plan.CAPACITIES)
    if record['roles']!=expected or record['extra_rtt_ms']!=event['extra_rtt_ms'] or measured['extra_rtt_ms']!=event['extra_rtt_ms']:
        raise ValueError('Frozen condition mismatch')
    actual=record['placement_before']
    if actual!=record['placement_after'] or len(actual)!=9 or len({v['worker_ip'] for v in actual.values()})!=9:
        raise ValueError('Physical worker uniqueness or stability failed')
    observed={r:actual[run+'-'+r.replace('_','-')]['node'] for r in ROLES}
    if observed!=expected:raise ValueError('Observed physical roles differ from the plan')
    lines=[line[len('SCALE_WORKFLOW_RESULT '):] for line in (folder/'coordinator.log').read_text().splitlines() if line.startswith('SCALE_WORKFLOW_RESULT ')]
    if len(lines)!=1 or json.loads(lines[0])!=record['workflow']:raise ValueError('Coordinator evidence mismatch')
    with tempfile.TemporaryDirectory() as td:
        out=Path(td)
        for branch in BRANCHES:shutil.copyfile(folder/('sql_'+branch+'-rows.json'),out/('sql_'+branch+'-rows.json'))
        checks=grade(record['workflow'],out,100,'scripted')
        for branch in BRANCHES:
            if (out/(branch+'-report.md')).read_bytes()!=(folder/(branch+'-report.md')).read_bytes():raise ValueError('Rendered report differs')
    if checks!=record['checks'] or checks!=measured['checks'] or checks['api_calls']!=0:raise ValueError('Correctness/provenance failed')
    if set(measured['counter_before'])!=set(e1_plan.CAPACITIES):raise ValueError('Missing physical NIC')
    deltas=counter_delta(measured['counter_before'],measured['counter_after'])
    if deltas!=measured['private_nic']:raise ValueError('Recomputed counter deltas differ')
    for direction in ('tx_bytes','rx_bytes'):
        if sum(v[direction] for v in deltas.values())!=measured['private_nic_'+direction]:raise ValueError('NIC sum differs')
    if measured['topology_before']!=measured['topology_after']:raise ValueError('Proxy topology changed')
    netem=next((p.parent for p in (root/'netem').glob('formal-*/cleanup.json') if json.loads(p.read_text())['token']==measured['ready_hook_evidence']['netem_token']),None)
    if netem is None or json.loads((netem/'cleanup.json').read_text())['errors']:raise ValueError('No successful qdisc recovery')
    if hashlib.sha256((netem/'calibration.json').read_bytes()).hexdigest()!=measured['ready_hook_evidence']['calibration_sha256']:
        raise ValueError('Calibration evidence differs')
    calibration=json.loads((netem/'calibration.json').read_text())
    if len(calibration)!=40 or any(abs(x['increase_ms']-x['expected_increase_ms'])>3 for x in calibration):raise ValueError('Host/Pod RTT validation failed')
    if len(record['messages'])!=14:raise ValueError('Changed DAG message count')
    graph={(x['source'],x['destination']):{'messages':1,'envelope_bytes':x['message_bytes']} for x in record['messages']}
    if ablation:
        cross=lambda a,b:(a in ('node4','node5'))!=(b in ('node4','node5'))
        score={'cross_actor_envelope_bytes':sum(v['envelope_bytes'] for (a,b),v in graph.items() if expected[a]!=expected[b]),
               'cross_site_actor_bytes':sum(v['envelope_bytes'] for (a,b),v in graph.items() if cross(expected[a],expected[b]))}
    else:score=e1_plan.score(expected,graph,plan['topology'],plan['compute_ms'],event['extra_rtt_ms'])
    trace=timeline(folder)
    row={'run_id':run,'block':event['block'],'strategy':event['strategy'],'extra_rtt_ms':event['extra_rtt_ms'],
         'questions_passed':checks['questions_passed'],'api_calls':0,'workflow_ms':record['workflow']['elapsed_ms'],
         'controller_wall_ms':record['controller_wall_ms'],'startup_ms':record['startup_to_peer_ready_ms'],
         'barrier_ms':record['pre_workflow_barrier_ms'],'lifecycle_ms':record['lifecycle_total_ms'],'cleanup_ms':audit['cleanup_ms'],
         'private_nic_tx_bytes':measured['private_nic_tx_bytes'],'private_nic_rx_bytes':measured['private_nic_rx_bytes'],
         **({} if ablation else {'predicted_workflow_ms':plan['strategies'][event['strategy']][str(event['extra_rtt_ms'])+'ms']['predicted_workflow_ms']}),
         **{k:v for k,v in score.items() if not k.startswith('predicted_')}}
    if ablation:row.update(api_profile=event['api_profile'],api_node=event['api_node'])
    for n,v in deltas.items():
        row[n+'_cpu_busy_percent']=v['node_cpu_busy_percent'];row[n+'_tx_bytes']=v['tx_bytes']
        row[n+'_mem_available_before']=measured['counter_before'][n]['memory_bytes']['MemAvailable']
        row[n+'_mem_available_after']=measured['counter_after'][n]['memory_bytes']['MemAvailable']
    for b,elapsed in trace['report_ready_ms_wall_clock'].items():row[b+'_report_ready_ms_wall_clock']=elapsed
    return row,trace


def analyze(root,output):
    output.mkdir(parents=True,exist_ok=False)
    plan=json.loads((root/'frozen/plan.json').read_text());prereg=json.loads((root/'frozen/preregistration.json').read_text())
    journal=(root/'formal-journal.jsonl').read_bytes();events=[json.loads(x) for x in journal.splitlines()]
    completed=[e for e in events if e['event']=='run_completed']
    scheduled=[(v['block'],v['strategy'],v['extra_rtt_ms']) for v in prereg['runs']]
    for kind in ('run_started','run_completed'):
        observed=[(e['block'],e['strategy'],e['extra_rtt_ms']) for e in events if e['event']==kind]
        if observed!=scheduled[:len(observed)]:raise ValueError('Run order differs from preregistered prefix')
    if len({e['result']['run_id'] for e in completed})!=len(completed):raise ValueError('Duplicate physical run')
    rows=[];traces={}
    for e in completed:
        row,trace=verify(root,e,plan);rows.append(row);traces[row['run_id']]=trace
    counts=Counter(r['block'] for r in rows);blocks=[b for b in range(1,4) if counts[b]==8]
    primary=[r for r in rows if r['block'] in blocks]
    for row in rows:row['in_primary']=row['block'] in blocks
    groups=defaultdict(list)
    for r in primary:groups[r['strategy'],r['extra_rtt_ms']].append(r)
    metrics=('workflow_ms','private_nic_tx_bytes','private_nic_rx_bytes','startup_ms','cleanup_ms','lifecycle_ms',
             'cross_actor_envelope_bytes','cross_site_actor_bytes','estimated_private_application_bytes','estimated_cross_site_application_bytes')
    cells=[]
    for (strategy,rtt),items in sorted(groups.items()):
        entry={'strategy':strategy,'extra_rtt_ms':rtt,'runs':len(items),'metrics':{}}
        for metric in metrics:
            values=[v[metric] for v in items]
            delta=[v[metric]-next(r[metric] for r in primary if r['block']==v['block'] and r['strategy']=='staged' and r['extra_rtt_ms']==rtt) for v in items]
            entry['metrics'][metric]={'mean':st.mean(values),'min':min(values),'max':max(values),'paired_delta_vs_staged':delta,'mean_delta_vs_staged':st.mean(delta)}
        cells.append(entry)
    rtt_effect=[]
    for strategy in e1_plan.STRATEGIES:
        diffs=[]
        for b in blocks:
            by_rtt={r['extra_rtt_ms']:r for r in primary if r['strategy']==strategy and r['block']==b}
            diffs.append(by_rtt[50]['workflow_ms']-by_rtt[0]['workflow_ms'])
        if diffs:rtt_effect.append({'strategy':strategy,'paired_50_minus_0_ms':diffs,'mean_ms':st.mean(diffs)})
    summary={'complete_blocks':blocks,'verified_formal_runs':len(rows),'primary_runs':len(primary),
             'questions_passed':sum(r['questions_passed'] for r in primary),'api_calls':0,'cells':cells,'same_layout_rtt_effect':rtt_effect,
             'journal_sha256':hashlib.sha256(journal).hexdigest(),'events':dict(Counter(e['event'] for e in events)),
             'scope':'Six-node E1 descriptive pilot; n<=3 per cell; physical TX includes control/background; no significance or general speedup claim',
             'clock_warning':'Report-ready cross-host offsets are intermediate milestones; receive wait is not link latency',
             'excluded_partial_runs':[r['run_id'] for r in rows if not r['in_primary']]}
    (output/'summary.json').write_text(json.dumps(summary,indent=2)+'\n')
    (output/'timelines.json').write_text(json.dumps(traces,indent=2)+'\n')
    if rows:
        with (output/'runs.csv').open('x',newline='') as f:
            w=csv.DictWriter(f,fieldnames=list(rows[0]));w.writeheader();w.writerows(rows)
    return summary,primary


def plots(summary,rows,output):
    import matplotlib
    matplotlib.use('Agg')
    import matplotlib.pyplot as plt
    from matplotlib import font_manager
    font=next((p for p in font_manager.findSystemFonts() if 'NotoSansCJK' in p),None)
    if font is None:raise ValueError('Install/use an available Chinese font before exporting')
    prop=font_manager.FontProperties(fname=font)
    plt.rcParams.update({'font.family':prop.get_name(),'font.size':15,'axes.unicode_minus':False,'svg.fonttype':'none'})
    labels=['分阶段','均衡随机','逻辑图优化','网络路径优化'];colors=['#3973ac','#8a94a6','#e39b34','#15958b']
    for metric,name,title,ylabel,divisor in [('workflow_ms','workflow','六节点共置：0ms 与 50ms 的业务耗时','完整业务耗时（ms）',1),('private_nic_tx_bytes','traffic','六节点共置：实测私网发送量','五台 Worker 私网 TX 合计（MiB）',1024**2)]:
        fig,axes=plt.subplots(1,2,figsize=(16,9));fig.subplots_adjust(top=.78,bottom=.20,wspace=.23)
        for ax,rtt in zip(axes,(0,50)):
            for i,strategy in enumerate(e1_plan.STRATEGIES):
                values=[r[metric]/divisor for r in rows if r['strategy']==strategy and r['extra_rtt_ms']==rtt]
                if not values:continue
                mean=st.mean(values);ax.bar(i,mean,color=colors[i],width=.6,zorder=2)
                ax.scatter([i+(j-(len(values)-1)/2)*.10 for j in range(len(values))],values,color='#202a33',s=45,zorder=3)
                ax.annotate(f'{mean:.1f}',(i,mean),xytext=(0,8),textcoords='offset points',ha='center',fontsize=16)
            ax.set_xticks(range(4),labels,rotation=15);ax.set_title(f'额外跨站点 RTT = {rtt}ms',fontsize=19,pad=17)
            ax.set_ylabel(ylabel);ax.grid(axis='y',alpha=.2,zorder=0);ax.spines[['top','right']].set_visible(False)
            ax.set_ylim(0,max([r[metric]/divisor for r in rows] or [1])*1.2)
        fig.suptitle(title,fontsize=27,y=.94)
        fig.text(.5,.865,'九个独立 AX 沙箱｜五台物理 Worker｜固定布局跨条件对照',ha='center',fontsize=17)
        fig.text(.5,.075,'柱：均值；点：各次实测。每组合最多 3 轮，仅作先导验证。',ha='center',fontsize=15)
        fig.text(.5,.035,'scripted 固定逻辑；0 次模型调用；私网流量包含控制与背景通信。',ha='center',fontsize=13,color='#555')
        for ext in ('png','svg','pdf'):fig.savefig(output/(name+'.'+ext),dpi=180,facecolor='white')
        plt.close(fig)


if __name__=='__main__':
    p=argparse.ArgumentParser(description=__doc__);p.add_argument('root',type=Path);p.add_argument('--output',type=Path,required=True);p.add_argument('--plots',action='store_true');a=p.parse_args()
    result,rows=analyze(a.root,a.output)
    if a.plots:plots(result,rows,a.output)
    print(json.dumps({k:result[k] for k in ('complete_blocks','verified_formal_runs','primary_runs','questions_passed','api_calls')}))
