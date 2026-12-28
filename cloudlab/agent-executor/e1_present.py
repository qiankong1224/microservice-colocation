"""Presentation-only plots from verified E1 CSV; frozen plots stay untouched."""
import argparse
import csv
import hashlib
import json
from pathlib import Path
import statistics as st


def render(root,output):
    import matplotlib
    matplotlib.use('Agg')
    import matplotlib.pyplot as plt
    from matplotlib import font_manager
    source=root/'analysis/runs.csv';rows=list(csv.DictReader(source.open()))
    rows=[r for r in rows if r['in_primary']=='True']
    if len(rows)!=24:raise ValueError('This presentation requires all 24 verified primary runs')
    font=next((p for p in font_manager.findSystemFonts() if 'NotoSansCJK' in p),None)
    if font is None:raise ValueError('Chinese font unavailable')
    prop=font_manager.FontProperties(fname=font)
    plt.rcParams.update({'font.family':prop.get_name(),'font.size':15,'axes.unicode_minus':False,'svg.fonttype':'none'})
    strategies=('staged','balanced_random','actor_cut','network_aware')
    labels=['分阶段','均衡随机','逻辑图优化','网络路径优化'];colors=['#3973ac','#8a94a6','#e39b34','#15958b']
    summary=json.loads((root/'analysis/summary.json').read_text())
    output.mkdir(parents=True,exist_ok=False)
    for metric,name,title,ylabel,divisor in [('workflow_ms','workflow','六节点共置：0ms 与 50ms 的业务耗时','完整业务耗时（ms）',1),('private_nic_tx_bytes','traffic','六节点共置：实测私网发送量','五台 Worker 私网 TX 合计（MiB）',1024**2)]:
        maximum=max(float(r[metric])/divisor for r in rows);padding=maximum*.025
        fig,axes=plt.subplots(1,2,figsize=(16,9));fig.subplots_adjust(top=.78,bottom=.20,wspace=.23)
        for ax,rtt in zip(axes,(0,50)):
            for i,strategy in enumerate(strategies):
                values=[float(r[metric])/divisor for r in rows if r['strategy']==strategy and int(r['extra_rtt_ms'])==rtt]
                if len(values)!=3:raise ValueError('Unbalanced presentation cell')
                mean=st.mean(values);expected=next(c['metrics'][metric]['mean']/divisor for c in summary['cells'] if c['strategy']==strategy and c['extra_rtt_ms']==rtt)
                if abs(mean-expected)>1e-8:raise ValueError('CSV/summary mismatch')
                ax.bar(i,mean,color=colors[i],width=.6,zorder=2)
                ax.scatter([i+(j-1)*.10 for j in range(3)],values,color='#202a33',s=40,zorder=3)
                ax.text(i,max(values)+padding,f'{mean:.1f}',ha='center',va='bottom',fontsize=16)
            ax.set_xticks(range(4),labels,rotation=15);ax.set_title(f'额外跨站点 RTT = {rtt}ms',fontsize=19,pad=17)
            ax.set_ylabel(ylabel);ax.grid(axis='y',alpha=.2,zorder=0);ax.spines[['top','right']].set_visible(False);ax.set_ylim(0,maximum*1.2)
        fig.suptitle(title,fontsize=27,y=.94)
        fig.text(.5,.865,'九个独立 AX 沙箱｜五台物理 Worker｜固定布局跨条件对照',ha='center',fontsize=17)
        fig.text(.5,.075,'柱：均值；点：三次实测；数字：均值。两面板同刻度，仅作先导验证。',ha='center',fontsize=14)
        fig.text(.5,.035,'scripted 固定逻辑；0 次模型调用；私网流量包含控制与背景通信。',ha='center',fontsize=13,color='#555')
        for ext in ('png','svg','pdf'):fig.savefig(output/(name+'.'+ext),dpi=180,facecolor='white')
        plt.close(fig)
    (output/'provenance.json').write_text(json.dumps({'input_csv_sha256':hashlib.sha256(source.read_bytes()).hexdigest(),
        'scope':'Presentation layout only; exact verified observations and means; frozen analysis and original figures preserved'},indent=2)+'\n')


if __name__=='__main__':
    p=argparse.ArgumentParser(description=__doc__);p.add_argument('root',type=Path);p.add_argument('--output',type=Path,required=True);a=p.parse_args();render(a.root,a.output)
