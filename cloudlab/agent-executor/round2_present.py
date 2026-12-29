"""Chinese second-round figures from independently verified raw observations."""
import argparse
from collections import defaultdict
import csv
import hashlib
import json
from pathlib import Path
import statistics as st


def read_csv(path):
    with path.open() as file:return list(csv.DictReader(file))


def setup_fonts():
    import matplotlib
    matplotlib.use('Agg')
    import matplotlib.pyplot as plt
    from matplotlib import font_manager
    font=next((p for p in font_manager.findSystemFonts() if 'NotoSansCJK' in p),None)
    if not font:raise ValueError('Chinese font missing')
    prop=font_manager.FontProperties(fname=font)
    plt.rcParams.update({'font.family':prop.get_name(),'font.size':15,'axes.unicode_minus':False,'svg.fonttype':'none'})
    return plt


def render(analysis,output,kind):
    if kind=='e1':
        summary=json.loads((analysis/'summary.json').read_text())
        if summary['primary_runs']!=48 or summary['api_calls']!=0:raise ValueError('Complete verified E1 ablation required')
        rows=[r for r in read_csv(analysis/'runs.csv') if r['in_primary']=='True']
        schemes=['staged','balanced_random','actor_cut','network_aware'];labels=['分阶段','均衡随机','逻辑图布局','路径感知布局']
        panels=[(0,'额外跨站点RTT = 0ms'),(50,'额外跨站点RTT = 50ms')]
        bars=[('api_cross_site','API与元数据跨站点','#477bb5'),('api_same_site','API与元数据同站点','#e29038')]
        choose=lambda r,p,b,s:int(r['extra_rtt_ms'])==p and r['api_profile']==b and r['strategy']==s
        metrics=[('workflow_ms','business','控制路径：API站点与业务耗时','就绪后的业务耗时（秒）',1000),
                 ('private_nic_tx_bytes','traffic','控制路径：API站点与实测私网TX','五台Worker私网TX合计（MiB）',1024**2)]
        source=analysis/'runs.csv';subtitle='九个独立AX沙箱｜四组角色布局固定｜每格3轮，柱为均值、点为实测'
    elif kind=='e4':
        checks=json.loads((analysis/'checks.json').read_text())
        if checks['status']!='verified' or checks['cells']!=48 or checks['n_per_cell']!=3:raise ValueError('Complete verified E4 repetitions required')
        rows=read_csv(analysis/'samples.csv');schemes=['Direct','Tool-near-agent','Tool-near-db','Tool-remote']
        labels=['Agent直接访问','工具靠近Agent','工具靠近数据库','工具位于第三节点']
        panels=[('aggregate','数据库端聚合：4行小结果'),('row_analysis','工具端分析：10,000行明细')]
        bars=[(0,'额外跨站点RTT 0ms','#477bb5'),(50,'额外跨站点RTT 50ms','#e29038')]
        choose=lambda r,p,b,s:r['load']==p and int(r['extra_rtt_ms'])==b and r['scheme']==s
        metrics=[('agent_end_to_end_ms','business','工具位置：三组重复下的业务耗时','就绪后的业务耗时（秒）',1000),
                 ('private_nic_tx_bytes','traffic','工具位置：三组重复下的实测私网TX','五台Worker私网TX合计（MiB）',1024**2)]
        source=analysis/'samples.csv';subtitle='SQL Agent=node4｜独立PostgreSQL=node1｜每格3次，柱为均值、点为实测'
    else:raise ValueError('Known second-round experiment required')
    plt=setup_fonts();output.mkdir(parents=True,exist_ok=False)
    for metric,name,title,ylabel,scale in metrics:
        fig,axes=plt.subplots(1,2,figsize=(16,9));fig.subplots_adjust(top=.78,bottom=.27,wspace=.26)
        for ax,(panel,caption) in zip(axes,panels):
            values_all=[]
            for i,scheme in enumerate(schemes):
                for j,(bar,legend,color) in enumerate(bars):
                    values=[float(r[metric])/scale for r in rows if choose(r,panel,bar,scheme)]
                    if len(values)!=3:raise ValueError('Expected exactly three observations per visual cell')
                    x=i+(-.19 if j==0 else .19);mean=st.mean(values);values_all.extend(values)
                    ax.bar(x,mean,width=.34,color=color,label=legend if i==0 else None,zorder=2)
                    ax.scatter([x+(k-1)*.055 for k in range(3)],values,s=24,color='#24313d',zorder=3)
                    ax.annotate(f'{mean:.2f}',(x,max(values)),xytext=(0,9),textcoords='offset points',ha='center',fontsize=13)
            ax.set_ylim(0,max(values_all)*1.28);ax.set_xticks(range(4),labels,rotation=16);ax.set_ylabel(ylabel)
            ax.set_title(caption,fontsize=20,pad=18);ax.grid(axis='y',alpha=.2,zorder=0);ax.spines[['top','right']].set_visible(False)
        fig.suptitle(title,fontsize=27,y=.95);fig.text(.5,.87,subtitle,ha='center',fontsize=16)
        handles,text=axes[0].get_legend_handles_labels();fig.legend(handles,text,ncol=2,loc='lower center',bbox_to_anchor=(.5,.10),frameon=False,fontsize=14)
        fig.text(.5,.065,'各子图纵轴刻度不同；三完整区组、描述性先导实验，不作统计显著性推断。',ha='center',fontsize=13)
        fig.text(.5,.025,'0次模型调用；启动/准备另列；私网TX包含控制与背景流量，不能等同纯业务载荷。',ha='center',fontsize=13,color='#555')
        for ext in ('png','pdf','svg'):fig.savefig(output/(name+'.'+ext),dpi=180,facecolor='white')
        plt.close(fig)
    (output/'provenance.json').write_text(json.dumps({'kind':kind,'source_sha256':hashlib.sha256(source.read_bytes()).hexdigest(),'n_per_cell':3},indent=2)+'\n')


def e4_summary(analysis):
    checks=json.loads((analysis/'checks.json').read_text())
    if checks['status']!='verified' or checks['cells']!=48:raise ValueError('Verified E4 repetitions required')
    rows=read_csv(analysis/'samples.csv');groups=defaultdict(list)
    for row in rows:groups[row['scheme'],row['load'],int(row['extra_rtt_ms'])].append(row)
    output=[];paired=[]
    for (scheme,load,rtt),items in sorted(groups.items()):
        if len(items)!=3 or {int(r['block']) for r in items}!={1,2,3}:raise ValueError('Incomplete independent block set')
        row={'scheme':scheme,'load':load,'extra_rtt_ms':rtt,'n':3}
        for metric in ('agent_end_to_end_ms','connect_and_tls_verify_ms','execute_and_transfer_ms','analysis_ms','private_nic_tx_bytes'):
            values=[float(r[metric]) for r in items];row[metric+'_mean']=st.mean(values);row[metric+'_min']=min(values);row[metric+'_max']=max(values)
        output.append(row)
        for r in items:
            direct=next(x for x in rows if x['scheme']=='Direct' and x['load']==load and int(x['extra_rtt_ms'])==rtt and x['block']==r['block'])
            paired.append({'block':int(r['block']),'scheme':scheme,'load':load,'extra_rtt_ms':rtt,
                'business_minus_direct_ms':float(r['agent_end_to_end_ms'])-float(direct['agent_end_to_end_ms']),
                'private_tx_minus_direct_bytes':int(r['private_nic_tx_bytes'])-int(direct['private_nic_tx_bytes'])})
    for name,values in (('summary.csv',output),('paired-direct.csv',paired)):
        with (analysis/name).open('x',newline='') as file:
            writer=csv.DictWriter(file,fieldnames=list(values[0]));writer.writeheader();writer.writerows(values)


if __name__=='__main__':
    p=argparse.ArgumentParser();p.add_argument('analysis',type=Path);p.add_argument('--output',type=Path,required=True);p.add_argument('--kind',choices=('e1','e4'),required=True);a=p.parse_args()
    if a.kind=='e4':e4_summary(a.analysis)
    render(a.analysis,a.output,a.kind)
