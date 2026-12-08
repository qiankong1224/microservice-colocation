"""Descriptive paired analysis of the frozen Task8 schedule, without exclusions."""
import argparse
import csv
import hashlib
import json
from pathlib import Path
import statistics as st

from task8_plan import graph_from_record, model_api_bytes, transport_score


def read_runs(root):
    events=[json.loads(line) for line in (root/'formal-journal.jsonl').read_text().splitlines()]
    completed=[e for e in events if e['event']=='run_completed']
    seen=set();rows=[]
    for event in completed:
        m=event['result'];run=m['run_id'];directory=root/run
        if run in seen:raise ValueError('Duplicate run in journal')
        seen.add(run)
        r=json.loads((directory/'task7-result.json').read_text())
        audit=json.loads((directory/'session.json').read_text())
        persisted=json.loads((directory/'measurement.json').read_text())
        if persisted!=m or not all((r['valid'],r['cleanup_ok'],audit['native_pool_labels_restored'])):
            raise ValueError('Artifact quality gate mismatch')
        cases=r['workflow']['cases'];roles=r['placement_policy']['roles']
        if len(cases)!=3 or len(r['checks'])!=3 or any(not c['facts_match'] for c in r['checks']):
            raise ValueError('Three independent golden checks are required')
        if r['placement']!=r['placement_after']:raise ValueError('Placement drift')
        for role,node in roles.items():
            if r['placement'][run+'-'+role]['node']!=node:raise ValueError('Role placement mismatch')
        app=transport_score(graph_from_record(r),roles,model_api_bytes(r),'node1','node1')
        durations=[v['elapsed_seconds'] for v in m['private_nic'].values()]
        model_traces=[t['model'] for c in cases for traces in [c['coordinator_traces'],*[s['traces'] for s in c['stages'].values()]] for t in traces]
        rows.append({'pair_id':event['pair_id'],'variant':event['variant'],'run_id':run,'mode':r['mode'],
                     'sql_context_bytes':r['sql_context_bytes'],'case_count':3,'golden_passed':3,
                     'case_mean_ms':m['case_mean_ms'],'controller_wall_ms':m['controller_wall_ms'],
                     'private_nic_tx_bytes':m['private_nic_tx_bytes'],'private_nic_rx_bytes':m['private_nic_rx_bytes'],
                     'counter_window_mean_seconds':st.mean(durations),
                     'idle_tx_bytes_per_second':sum(v['tx_bytes']/v['elapsed_seconds'] for v in m['idle_private_nic'].values()),
                     'node1_cpu_busy_percent':m['private_nic']['node1']['node_cpu_busy_percent'],
                     'node2_cpu_busy_percent':m['private_nic']['node2']['node_cpu_busy_percent'],
                     'node1_mem_available_before_bytes':m['counter_before']['node1']['memory_bytes']['MemAvailable'],
                     'node1_mem_available_after_bytes':m['counter_after']['node1']['memory_bytes']['MemAvailable'],
                     'node2_mem_available_before_bytes':m['counter_before']['node2']['memory_bytes']['MemAvailable'],
                     'node2_mem_available_after_bytes':m['counter_after']['node2']['memory_bytes']['MemAvailable'],
                     'api_calls':sum(bool(t.get('api_call')) for t in model_traces),
                     'models_returned':json.dumps(sorted({t['model'] for t in model_traces if t.get('api_call')})),
                     'api_elapsed_ms':sum(t['elapsed_ms'] for t in model_traces if t.get('api_call')),
                     'api_total_tokens':sum(t.get('usage',{}).get('total_tokens',0) for t in model_traces),
                     'plan_sha256':m['plan_sha256'],**app})
    return rows


def paired(rows):
    groups={}
    for row in rows:
        group=groups.setdefault(row['pair_id'],{})
        if row['variant'] in group:raise ValueError('Duplicate pair variant')
        group[row['variant']]=row
    pairs=[]
    for pair_id,group in groups.items():
        if set(group)!=set(('baseline','recommended')):raise ValueError('Incomplete pair; do not silently discard')
        a,b=group['baseline'],group['recommended']
        if any(a[k]!=b[k] for k in ('mode','sql_context_bytes','plan_sha256')):raise ValueError('Pair condition changed')
        p={'pair_id':pair_id,'mode':a['mode'],'sql_context_bytes':a['sql_context_bytes'],
           'first_variant':next(iter(group)),'baseline_run':a['run_id'],'recommended_run':b['run_id']}
        for metric in ('case_mean_ms','private_nic_tx_bytes','controller_wall_ms','estimated_private_application_bytes'):
            p['baseline_'+metric]=a[metric];p['recommended_'+metric]=b[metric]
            p[metric+'_difference']=b[metric]-a[metric]
            p[metric+'_reduction_percent']=100*(a[metric]-b[metric])/a[metric] if a[metric] else None
        pairs.append(p)
    return pairs


def summarize(pairs):
    summary=[]
    for mode,context in (('scripted',0),('scripted',131072),('llm',0)):
        group=[p for p in pairs if (p['mode'],p['sql_context_bytes'])==(mode,context)]
        if not group:continue
        s={'mode':mode,'sql_context_bytes':context,'pairs':len(group),'questions_per_run':3,'metrics':{}}
        for metric in ('case_mean_ms','private_nic_tx_bytes','controller_wall_ms','estimated_private_application_bytes'):
            a=st.mean(p['baseline_'+metric] for p in group);b=st.mean(p['recommended_'+metric] for p in group)
            d=[p[metric+'_difference'] for p in group]
            s['metrics'][metric]={'baseline_mean':a,'recommended_mean':b,
                                  'reduction_percent_of_means':100*(a-b)/a if a else None,
                                  'paired_difference_mean':st.mean(d),'paired_difference_median':st.median(d),
                                  'paired_difference_min':min(d),'paired_difference_max':max(d)}
        summary.append(s)
    return summary


def write_csv(path,rows):
    if not rows:raise ValueError('No observations')
    with path.open('w',newline='') as f:
        writer=csv.DictWriter(f,fieldnames=list(rows[0]));writer.writeheader();writer.writerows(rows)


def plot(pairs,summary,out):
    import matplotlib
    matplotlib.use('Agg')
    import matplotlib.pyplot as plt
    from matplotlib import font_manager
    choices=[f for f in font_manager.fontManager.ttflist if any(n in f.name for n in ('Noto Sans CJK','WenQuanYi','Source Han Sans'))]
    if not choices:raise RuntimeError('A Chinese font is required for publication')
    plt.rcParams.update({'font.family':choices[0].name,'font.size':16,'axes.unicode_minus':False,'svg.fonttype':'none','pdf.fonttype':42})
    conditions=[('scripted',0,'原始工具消息\n固定逻辑'),('scripted',131072,'128 KiB 工具上下文\n固定逻辑'),('llm',0,'原始工具消息\n真实模型')]
    for metric,scale,ylabel,name in [('private_nic_tx_bytes',1024**2,'私网发送量（MiB / 三题流程）','task8_communication'),('case_mean_ms',1000,'单题平均完成时间（秒）','task8_time')]:
        fig,axes=plt.subplots(1,3,figsize=(16,9),facecolor='white')
        fig.subplots_adjust(top=.74,bottom=.28,left=.07,right=.98,wspace=.35)
        fig.suptitle('协同放置：固定基线与通信优化方案对比',x=.5,y=.95,fontsize=27,weight='bold')
        fig.text(.5,.87,'CloudLab 两个物理 worker｜每节点两个角色｜逐对对照｜各子图纵轴刻度不同',ha='center',fontsize=17,color='#485465')
        for ax,(mode,context,title) in zip(axes,conditions):
            group=[p for p in pairs if (p['mode'],p['sql_context_bytes'])==(mode,context)]
            if not group:ax.set_visible(False);continue
            for p in group:
                values=[p['baseline_'+metric]/scale,p['recommended_'+metric]/scale]
                ax.plot([0,1],values,color='#aeb7c2',linewidth=1.5,alpha=.7,zorder=1)
                ax.scatter([0,1],values,c=['#2878B5','#F28E2B'],s=50,zorder=2)
            means=[st.mean(p[v+'_'+metric]/scale for p in group) for v in ('baseline','recommended')]
            ax.scatter([0,1],means,c=['#2878B5','#F28E2B'],s=160,marker='D',edgecolors='white',zorder=3)
            ax.set_title(title+f'｜{len(group)} 对',fontsize=18,pad=18)
            ax.set_xticks([0,1],['固定基线','优化放置']);ax.set_xlim(-.35,1.35);ax.set_ylim(bottom=0)
            ax.set_ylabel(ylabel,fontsize=14);ax.grid(axis='y',color='#e4e8ed');ax.set_axisbelow(True)
            for spine in ('top','right'):ax.spines[spine].set_visible(False)
            reduction=100*(means[0]-means[1])/means[0]
            label=f'均值：{means[0]:.2f} → {means[1]:.2f}\n'+('减少 ' if reduction>=0 else '增加 ')+f'{abs(reduction):.1f}%'
            ax.text(.5,-.22,label,transform=ax.transAxes,ha='center',fontsize=16)
        fig.text(.5,.10,'每条灰线代表一对实验；菱形为组均值。三题流程为一次运行，题目不作为独立重复。',ha='center',fontsize=14,color='#485465')
        fig.text(.5,.05,'私网计数包含后台及 AX 控制流量；上下文压力仅用于固定逻辑。无 netem；描述性结果，非普遍加速保证。',ha='center',fontsize=13,color='#485465')
        for suffix in ('png','svg','pdf'):fig.savefig(out/(name+'.'+suffix),dpi=180,facecolor='white')
        plt.close(fig)


def main():
    p=argparse.ArgumentParser(description=__doc__);p.add_argument('root',type=Path);p.add_argument('--output',type=Path,required=True)
    p.add_argument('--plots',action='store_true');a=p.parse_args();a.output.mkdir(parents=True,exist_ok=True)
    status=json.loads((a.root/'batch-status.json').read_text())
    if status['status']!='completed':raise ValueError('Batch is not complete; inspect all failures first')
    rows=read_runs(a.root);pairs=paired(rows);summary=summarize(pairs)
    write_csv(a.output/'runs.csv',rows);write_csv(a.output/'pairs.csv',pairs)
    diagnostics=[]
    for condition in summary:
        group=[r for r in rows if (r['mode'],r['sql_context_bytes'])==(condition['mode'],condition['sql_context_bytes'])]
        diagnostics.append({'mode':condition['mode'],'sql_context_bytes':condition['sql_context_bytes'],
            'means_by_variant':{variant:{metric:st.mean(r[metric] for r in group if r['variant']==variant)
                for metric in ('counter_window_mean_seconds','idle_tx_bytes_per_second','node1_cpu_busy_percent','node2_cpu_busy_percent','api_elapsed_ms')}
                for variant in ('baseline','recommended')}})
    result={'conditions':summary,'diagnostics':diagnostics,'formal_runs':len(rows),'formal_pairs':len(pairs),'formal_golden_checks':len(rows)*3,
            'api_calls_including_profile':status['api_calls_used'],'statistical_unit':'paired run, each run contains 3 fixed cases',
            'journal_sha256':hashlib.sha256((a.root/'formal-journal.jsonl').read_bytes()).hexdigest(),
            'scope':'descriptive means and all paired differences; no significance test or latency exclusions; raw NIC counts include AX/background traffic'}
    (a.output/'summary.json').write_text(json.dumps(result,indent=2,ensure_ascii=False)+'\n')
    if a.plots:plot(pairs,summary,a.output)
    print(json.dumps(result,indent=2,ensure_ascii=False))

if __name__=='__main__':main()
