"""Scientific E2 plots from independently verified rows, not hand-copied means."""
import argparse
import csv
import hashlib
import json
from pathlib import Path
import statistics


def render(analysis,output):
    import matplotlib
    matplotlib.use('Agg')
    import matplotlib.pyplot as plt
    from matplotlib import font_manager
    if json.loads((analysis/'checks.json').read_text())['status']!='verified':raise ValueError('Independent checks required')
    with (analysis/'samples.csv').open() as f:rows=list(csv.DictReader(f))
    font=next((p for p in font_manager.findSystemFonts() if 'NotoSansCJK' in p),None)
    if not font:raise ValueError('Chinese font unavailable')
    prop=font_manager.FontProperties(fname=font)
    plt.rcParams.update({'font.family':prop.get_name(),'font.size':15,'axes.unicode_minus':False,'svg.fonttype':'none'})
    methods=['Fresh-cached','Warm-session','Suspend-resume','Clean-reuse','Snapshot-restore']
    names=['新建销毁','同进程复用','暂停恢复','受控清理复用','可信基线新建']
    colors=['#477bb5','#21968b','#9068a5','#dd9445','#538b4b']
    present=[m for m in methods if any(r['method']==m for r in rows)]
    output.mkdir(parents=True,exist_ok=False)
    for metric,name,title in [('lifecycle_with_shared_allocation_ms','lifecycle','沙箱生命周期：计入共享启动与结束成本'),
                              ('request_ready_and_work_ms','requests','沙箱请求：从请求开始到工具完成')]:
        fig,axes=plt.subplots(1,2,figsize=(16,9));fig.subplots_adjust(top=.77,bottom=.25,wspace=.25)
        for ax,env in zip(axes,('Light','Data')):
            maxval=0
            for i,method in enumerate(present):
                values=[float(r[metric])/1000 for r in rows if r['environment']==env and r['method']==method]
                if len(values)!=5:raise ValueError('Five observations per method required')
                mean=statistics.mean(values);maxval=max(maxval,max(values));j=methods.index(method)
                ax.bar(i,mean,color=colors[j],width=.60,zorder=2)
                ax.scatter([i+(k-2)*.055 for k in range(5)],values,s=25,color='#23313d',zorder=3)
            for i,method in enumerate(present):
                values=[float(r[metric])/1000 for r in rows if r['environment']==env and r['method']==method]
                ax.text(i,max(values)+maxval*.025,f'{statistics.mean(values):.2f}',ha='center',fontsize=15)
            ax.set_xticks(range(len(present)),[names[methods.index(m)] for m in present],rotation=20)
            ax.set_title(env+' 环境',fontsize=21,pad=20);ax.set_ylabel('每请求耗时（秒）');ax.set_ylim(0,maxval*1.18)
            ax.grid(axis='y',alpha=.2,zorder=0);ax.spines[['top','right']].set_visible(False)
        fig.suptitle(title,fontsize=27,y=.95)
        fig.text(.5,.865,'固定 node2｜同一安全域的受控工具｜每种方式 5 次｜各子图纵轴刻度不同',ha='center',fontsize=16)
        note='共享启动/结束成本按 5 次分摊；点为实测，数字为均值。' if name=='lifecycle' else '共享环境的首次创建/准备另列；Fresh 包含新建和初始化。'
        fig.text(.5,.125,note,ha='center',fontsize=14)
        fig.text(.5,.080,'Data：Python 基础镜像已缓存；Fresh 每次从固定离线 wheel 安装依赖，安装成本单列。',ha='center',fontsize=13)
        fig.text(.5,.035,'描述性微基准；0 次模型调用；受控清理通过不代表任意代码或跨租户安全复用。',ha='center',fontsize=13,color='#555')
        for ext in ('png','pdf','svg'):fig.savefig(output/(name+'.'+ext),dpi=180,facecolor='white')
        plt.close(fig)
    (output/'provenance.json').write_text(json.dumps({'input_csv_sha256':hashlib.sha256((analysis/'samples.csv').read_bytes()).hexdigest(),'observations':len(rows)},indent=2)+'\n')


if __name__=='__main__':
    p=argparse.ArgumentParser();p.add_argument('analysis',type=Path);p.add_argument('--output',type=Path,required=True);a=p.parse_args();render(a.analysis,a.output)
