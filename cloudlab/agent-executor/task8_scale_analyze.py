"""Offline independent verification and descriptive nine-agent pilot results."""
import argparse
import csv
import json
from pathlib import Path
import shutil
import statistics as st
import tempfile

import task8_scale as s
from task8_scale_run import grade
from task8_plan import score,transport_score

STRATEGIES=('staged','balanced_random','actor_cut','transport_aware')


def load(path):return json.loads(path.read_text())


def verify_one(root,event):
    result=event['result'];folder=root/result['run_id']
    persisted=load(folder/'scale-measurement.json');record=load(folder/'scale-result.json');session=load(folder/'session.json')
    if result!=persisted or not record['valid'] or not record['cleanup_ok'] or session['cleanup_errors'] or not session['native_pool_labels_restored']:
        raise ValueError('Measurement/cleanup quality mismatch')
    s.validate_roles(record['roles'])
    if record['placement_before']!=record['placement_after'] or len(record['placement_before'])!=9 or len({v['worker_ip'] for v in record['placement_before'].values()})!=9:
        raise ValueError('Nine distinct stable physical workers required')
    observed={name.removeprefix(result['run_id']+'-').replace('-','_'):v['node'] for name,v in record['placement_before'].items()}
    if observed!=record['roles']:raise ValueError('Actual node mapping does not match plan')
    lines=[line.removeprefix('SCALE_WORKFLOW_RESULT ') for line in (folder/'coordinator.log').read_text().splitlines() if line.startswith('SCALE_WORKFLOW_RESULT ')]
    if len(lines)!=1 or json.loads(lines[0])!=record['workflow']:raise ValueError('Coordinator trace mismatch')
    with tempfile.TemporaryDirectory() as td:
        tmp=Path(td)
        for branch in s.BRANCHES:shutil.copyfile(folder/('sql_'+branch+'-rows.json'),tmp/('sql_'+branch+'-rows.json'))
        checks=grade(record['workflow'],tmp,record['fixture_copies'],record['mode'])
        for branch in s.BRANCHES:
            if (tmp/(branch+'-report.md')).read_bytes()!=(folder/(branch+'-report.md')).read_bytes():raise ValueError('Report artifact mismatch')
    if checks!=record['checks'] or checks!=result['checks']:raise ValueError('Recomputed quality checks differ')
    if result['topology_before']!=result['topology_after']:raise ValueError('Proxy topology drift')
    for direction in ('tx_bytes','rx_bytes'):
        values=[]
        for node in ('node1','node2'):
            delta=result['counter_after'][node][direction]-result['counter_before'][node][direction]
            if delta<0 or delta!=result['private_nic'][node][direction]:raise ValueError('Counter mismatch')
            values.append(delta)
        if sum(values)!=result['private_nic_'+direction]:raise ValueError('NIC sum mismatch')
    if len(record['messages'])!=14:raise ValueError('Invalid DAG message count')
    graph={}
    for message in record['messages']:
        edge=graph.setdefault((message['source'],message['destination']),{'messages':0,'envelope_bytes':0})
        edge['messages']+=1;edge['envelope_bytes']+=message['message_bytes']
    return {'run_id':record['run_id'],'block':event.get('block'),'mode':record['mode'],'strategy':record['strategy'],
            'actor_count':9,'fixture_copies':record['fixture_copies'],'questions_passed':checks['questions_passed'],
            'api_calls':checks['api_calls'],'models_returned':json.dumps(checks['models_returned']),
            'workflow_ms':result['workflow_ms'],'controller_wall_ms':result['controller_wall_ms'],
            'private_nic_tx_bytes':result['private_nic_tx_bytes'],'private_nic_rx_bytes':result['private_nic_rx_bytes'],
            'counter_window_mean_seconds':st.mean(v['elapsed_seconds'] for v in result['private_nic'].values()),
            'idle_tx_bytes_per_second':sum(v['tx_bytes']/v['elapsed_seconds'] for v in result['idle_private_nic'].values()),
            'node1_cpu_busy_percent':result['private_nic']['node1']['node_cpu_busy_percent'],
            'node2_cpu_busy_percent':result['private_nic']['node2']['node_cpu_busy_percent'],
            'startup_capacity_retries':len(session.get('startup_capacity_waits',[])),
            **{role+'_node':record['roles'][role] for role in s.ROLES},
            **score(graph,record['roles']),**transport_score(graph,record['roles'],{},'node1','node1')}


def write_csv(path,rows):
    with path.open('w',newline='') as f:
        writer=csv.DictWriter(f,fieldnames=list(rows[0]));writer.writeheader();writer.writerows(rows)


def analyze(root,state,out):
    status=load(root/'nine-status.json');prereg=load(state/'preregistration.json');plan=load(state/'plan.json')
    if status['status']!='completed':raise ValueError('Campaign is not complete; retain and inspect failures first')
    events=[json.loads(line) for line in (root/'nine-journal.jsonl').read_text().splitlines()]
    if events!=status['events']:raise ValueError('Journal/status mismatch')
    complete=[e for e in events if e['event']=='run_completed']
    if [(e['block'],e['strategy']) for e in complete]!=[(e['block'],e['strategy']) for e in prereg['schedule']]:raise ValueError('Frozen order mismatch')
    rows=[verify_one(root/'scripted',e) for e in complete]
    if len(rows)!=12 or any(r['api_calls'] or r['mode']!='scripted' for r in rows):raise ValueError('Expected twelve scripted pilot runs')
    for row in rows:
        expected=plan['strategies'][row['strategy']]['placement']
        if any(row[r+'_node']!=expected[r] for r in s.ROLES):raise ValueError('Frozen strategy layout mismatch')
    real=[e for e in events if e['event']=='llm_functional_completed']
    if len(real)!=1:raise ValueError('One separate real-model functional check required')
    realrow=verify_one(root/'llm-functional',real[0])
    if realrow['api_calls']!=status['api_calls'] or not 1<=realrow['api_calls']<=14:raise ValueError('Real-model budget mismatch')
    summary=[];baseline=[r for r in rows if r['strategy']=='staged']
    for name in STRATEGIES:
        group=[r for r in rows if r['strategy']==name]
        if len(group)!=3:raise ValueError('Three repeated observations per method required')
        entry={'strategy':name,'runs':3,'metrics':{}}
        for metric in ('private_nic_tx_bytes','workflow_ms','controller_wall_ms','estimated_private_application_bytes'):
            values=[r[metric] for r in group];base=st.mean(r[metric] for r in baseline)
            entry['metrics'][metric]={'mean':st.mean(values),'min':min(values),'max':max(values),
                 'reduction_percent_vs_staged':100*(base-st.mean(values))/base if base else None}
        summary.append(entry)
    out.mkdir(parents=True,exist_ok=False)
    write_csv(out/'verified-runs.csv',rows);write_csv(out/'real-model-functional.csv',[realrow])
    candidates=[{'candidate':i+1,**{k:v for k,v in c.items() if k!='placement'},**c['placement']} for i,c in enumerate(plan['candidates'])]
    write_csv(out/'candidate-placements.csv',candidates)
    result={'actor_count':9,'node_slots':{'node1':5,'node2':4},'candidate_count':len(candidates),
            'distinct_strategy_layouts':len({json.dumps(p['placement'],sort_keys=True) for p in plan['strategies'].values()}),
            'scripted_runs':12,'scripted_questions_passed':sum(r['questions_passed'] for r in rows),
            'real_model_functional':realrow,'conditions':summary,
            'scope':'Three repeated scripted pilots per strategy; one real-model functionality run separately; no significance test or general speedup claim; worker NIC includes background and control traffic'}
    (out/'summary.json').write_text(json.dumps(result,indent=2,ensure_ascii=False)+'\n')
    return result,rows,plan


def plot(rows,out):
    import matplotlib
    matplotlib.use('Agg')
    import matplotlib.pyplot as plt
    from matplotlib import font_manager
    fonts=[f.name for f in font_manager.fontManager.ttflist if 'Noto Sans CJK' in f.name]
    if not fonts:raise RuntimeError('Chinese font required')
    plt.rcParams.update({'font.family':fonts[0],'font.size':16,'axes.unicode_minus':False,'svg.fonttype':'none','pdf.fonttype':42})
    labels=['阶段隔离','固定随机','角色图割边','代理路径感知'];colors=['#2878B5','#929AA5','#9270BF','#F28E2B']
    fig,axes=plt.subplots(1,2,figsize=(16,9),facecolor='white');fig.subplots_adjust(top=.75,bottom=.26,wspace=.30,left=.08,right=.96)
    fig.suptitle('九个独立 Agent：四种放置策略短测',fontsize=27,weight='bold',y=.95)
    fig.text(.5,.86,'两台物理 worker｜固定 5+4 槽位｜126 种候选｜三条并行 SQL / 分析分支＋独立校验',ha='center',fontsize=17)
    for ax,metric,scale,title in zip(axes,('private_nic_tx_bytes','workflow_ms'),(1024**2,1000),('私网发送量（MiB / 完整流程）','完整流程耗时（秒）')):
        for x,name in enumerate(STRATEGIES):
            values=[r[metric]/scale for r in rows if r['strategy']==name];mean=st.mean(values)
            ax.bar(x,mean,color=colors[x],alpha=.8,width=.58)
            ax.scatter([x-.10,x,x+.10],values,color='#263746',s=45,zorder=3)
            ax.annotate(f'{mean:.3f}',(x,max(values)),xytext=(0,9),textcoords='offset points',ha='center',fontsize=15)
        ax.set_xticks(range(4),labels,rotation=12);ax.set_ylabel(title);ax.set_ylim(bottom=0);ax.margins(y=.18)
        ax.spines[['top','right']].set_visible(False);ax.grid(axis='y',alpha=.2);ax.set_axisbelow(True)
    fig.text(.5,.14,'每种策略 3 次固定逻辑运行；圆点保留全部实测。真实模型仅单独做功能验收，未混入本图。',ha='center',fontsize=15)
    fig.text(.5,.08,'100 份合成销售数据；无 netem。网卡计数包含 AX 控制与后台流量；大体量 SQL 取证在测量结束后下载。',ha='center',fontsize=13,color='#485465')
    for suffix in ('png','svg','pdf'):fig.savefig(out/('nine-agent-comparison.'+suffix),dpi=180,facecolor='white')
    plt.close(fig)


def main():
    p=argparse.ArgumentParser(description=__doc__);p.add_argument('root',type=Path);p.add_argument('--state',type=Path,required=True)
    p.add_argument('--output',type=Path,required=True);p.add_argument('--plots',action='store_true');a=p.parse_args()
    result,rows,_=analyze(a.root,a.state,a.output)
    if a.plots:plot(rows,a.output)
    print(json.dumps(result,indent=2,ensure_ascii=False))

if __name__=='__main__':main()
