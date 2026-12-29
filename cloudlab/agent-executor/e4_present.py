"""Render verified sixteen-cell E4 pilot; single observations, no error bars."""
import argparse
import csv
import hashlib
import json
from pathlib import Path


def render(analysis,output):
    import matplotlib
    matplotlib.use('Agg')
    import matplotlib.pyplot as plt
    from matplotlib import font_manager
    if json.loads((analysis/'checks.json').read_text())['status']!='verified':raise ValueError('Verified E4 data required')
    with (analysis/'samples.csv').open() as f:rows=list(csv.DictReader(f))
    if len(rows)!=16:raise ValueError('All sixteen cells required')
    font=next((p for p in font_manager.findSystemFonts() if 'NotoSansCJK' in p),None)
    if not font:raise ValueError('Chinese font unavailable')
    prop=font_manager.FontProperties(fname=font)
    plt.rcParams.update({'font.family':prop.get_name(),'font.size':15,'axes.unicode_minus':False,'svg.fonttype':'none'})
    schemes=['Direct','Tool-near-agent','Tool-near-db','Tool-remote'];labels=['Agent直接访问','工具靠近Agent','工具靠近数据库','工具位于第三节点']
    output.mkdir(parents=True,exist_ok=False)
    for metric,name,title,ylabel,scale in [
        ('agent_end_to_end_ms','business','数据库访问：工具位置与业务耗时','就绪后的业务耗时（秒）',1000),
        ('private_nic_tx_bytes','traffic','数据库访问：实测私网发送量','五台Worker私网TX合计（MiB）',1024**2)]:
        fig,axes=plt.subplots(1,2,figsize=(16,9));fig.subplots_adjust(top=.78,bottom=.28,wspace=.25)
        for ax,load,caption in zip(axes,['aggregate','row_analysis'],['数据库端聚合：4行小结果','工具端分析：10,000行明细']):
            maximum=max(float(r[metric])/scale for r in rows if r['load']==load)
            for offset,rtt,color in [(-.18,0,'#477bb5'),(.18,50,'#e29038')]:
                values=[]
                for scheme in schemes:
                    subset=[r for r in rows if r['scheme']==scheme and r['load']==load and int(r['extra_rtt_ms'])==rtt]
                    if len(subset)!=1 or subset[0]['n']!='1':raise ValueError('Single-observation cell identity mismatch')
                    values.append(float(subset[0][metric])/scale)
                positions=[i+offset for i in range(4)];ax.bar(positions,values,width=.32,color=color,label=f'额外跨站点RTT {rtt}ms',zorder=2)
                for x,value in zip(positions,values):ax.text(x,value+maximum*.025,f'{value:.2f}',ha='center',va='bottom',fontsize=13)
            ax.set_xticks(range(4),labels,rotation=18);ax.set_ylim(0,maximum*1.20);ax.set_title(caption,fontsize=20,pad=20)
            ax.set_ylabel(ylabel);ax.grid(axis='y',alpha=.2,zorder=0);ax.spines[['top','right']].set_visible(False)
        fig.suptitle(title,fontsize=27,y=.95)
        fig.text(.5,.87,'SQL Agent固定node4｜独立PostgreSQL固定node1｜各子图纵轴刻度不同',ha='center',fontsize=16)
        handles,legend=axes[0].get_legend_handles_labels();fig.legend(handles,legend,ncol=2,loc='lower center',bbox_to_anchor=(.5,.10),frameon=False,fontsize=15)
        note='每组合仅1次功能/性能短测；脚本固定逻辑、0次模型调用，不作统计显著性推断。'
        fig.text(.5,.065,note,ha='center',fontsize=13)
        fig.text(.5,.025,'实际路径经过AX出口与relay；通信量包含控制/背景流量。启动与依赖准备另列。',ha='center',fontsize=13,color='#555')
        for ext in ('png','pdf','svg'):fig.savefig(output/(name+'.'+ext),dpi=180,facecolor='white')
        plt.close(fig)
    (output/'provenance.json').write_text(json.dumps({'samples_csv_sha256':hashlib.sha256((analysis/'samples.csv').read_bytes()).hexdigest(),'n_per_cell':1},indent=2)+'\n')


if __name__=='__main__':
    p=argparse.ArgumentParser();p.add_argument('analysis',type=Path);p.add_argument('--output',type=Path,required=True);a=p.parse_args();render(a.analysis,a.output)
