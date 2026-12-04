#!/usr/bin/env python3
"""Plan explicit internal-NIC shaping. Applying requires approval; no public interfaces."""
import argparse
import ipaddress
import json
import re
import os
import signal
from pathlib import Path
import shlex
import subprocess
import sys
import uuid
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'scripts'))
import cluster as cl


def inspect(c):
    cm=json.loads(cl.kube(c,['get','cm','-n','kube-flannel','kube-flannel-cfg','-o','json']))
    assert json.loads(cm['data']['net-conf.json'])['Backend']['Type']=='host-gw', 'PodCIDR filter requires host-gw'
    nodes=json.loads(cl.kube(c,['get','nodes','-o','json']))['items']
    result={}
    for i,node in enumerate(cl.NODES[1:],1):
        peer=3-i
        raw=cl.ssh(c,node,"ip -j route get "+c[f'NODE{peer}_IP']+"; ip -j route show default; ip -j address",capture=True).stdout.splitlines()
        route,default,addresses=map(json.loads,raw); dev=route[0]['dev']
        assert dev not in [r['dev'] for r in default], 'REFUSE management/default-route interface'
        iface=next(a for a in addresses if a['ifname']==dev)
        assert all(ipaddress.ip_address(a['local']).is_private for a in iface.get('addr_info',[])), 'REFUSE public-address interface'
        q=json.loads(cl.ssh(c,node,'tc -j -d qdisc show dev '+shlex.quote(dev),capture=True,sudo=True).stdout)
        cidr=next(n['spec']['podCIDR'] for n in nodes if n['metadata']['name']==cl.NODES[peer])
        ipaddress.ip_network(cidr)
        result[node]={'interface':dev,'peer_podcidr':cidr,'qdiscs':q}
    return result


def plan(c,delay,out):
    targets=inspect(c)
    (out/'targets.json').write_text(json.dumps(targets,indent=2))
    scripts={}
    for node,t in targets.items():
        d=shlex.quote(t['interface']); cidr=shlex.quote(t['peer_podcidr'])
        root=next(q for q in t['qdiscs'] if q.get('root'))
        assert root['kind']=='mq' and all(q['kind'] in ('mq','fq_codel') for q in t['qdiscs']), 'Only unmodified default mq/fq_codel supported; inspect custom qdiscs'
        half=delay/2
        scripts[node]=f'''# Private experiment NIC only. Replaces default mq; changes queuing, never addresses/routes.
tc qdisc replace dev {d} root handle 7e10: prio bands 4 priomap 0 0 0 0 0 0 0 0 0 0 0 0 0 0 0 0
tc qdisc add dev {d} parent 7e10:4 handle 7e40: netem delay {half}ms
tc filter add dev {d} parent 7e10: protocol ip prio 1 u32 match ip dst {cidr} flowid 7e10:4
'''
        (out/f'{node}-apply.sh').write_text(scripts[node])
        (out/f'{node}-restore.sh').write_text(restore_script(t['interface']))
    return targets,scripts


def restore_script(dev):
    d=shlex.quote(dev)
    return f'''# Only remove the handle this tool owns, never arbitrary qdiscs.
if tc qdisc show dev {d} | grep -q '^qdisc prio 7e10: root'; then
  tc qdisc replace dev {d} root mq
fi
! tc qdisc show dev {d} | grep -qE '7e10:|7e40:'
'''


def ping_matrix(c):
    pods=json.loads(cl.kube(c,['get','pods','-n','boutique-cloudlab','-o','json']))['items']
    live=[p for p in pods if not p['metadata'].get('deletionTimestamp') and p['status']['phase']=='Running']
    sources=[p for p in live if p['metadata']['labels'].get('app')=='locust']
    assert len(sources)==1
    source=sources[0]; result={}
    for p in live:
        app=p['metadata']['labels'].get('app')
        if app=='locust': continue
        raw=cl.kube(c,['exec','-n','boutique-cloudlab',source['metadata']['name'],'-c','locust','--','ping','-c','5','-i','0.2','-W','2','-q',p['status']['podIP']])
        match=re.search(r'(?:min/avg/max[^=]*)=\s*[0-9.]+/([0-9.]+)/',raw)
        assert match, f'No ping RTT for {app}'
        result[app]={'node':p['spec']['nodeName'],'ip':p['status']['podIP'],'source_node':source['spec']['nodeName'],'avg_ms':float(match.group(1))}
    return result


def execute(c,delay,command,out,max_seconds=600):
    signal.signal(signal.SIGTERM, lambda *_: sys.exit(143))
    assert 1 <= max_seconds <= 600, 'Bound child to <=600 seconds, below the 15-minute recovery timer'
    assert delay in (5,10)
    assert c.get('NETWORK_CHANGE_APPROVED')=='yes', 'Review plan and obtain approval before setting NETWORK_CHANGE_APPROVED=yes'
    targets,scripts=plan(c,delay,out)
    baseline=ping_matrix(c)
    (out/'ping-base.json').write_text(json.dumps(baseline,indent=2))
    touched=[]
    units={}
    try:
        for node,t in targets.items():
            touched.append(node)
            # A remote timer restores our own handle even if the controller disconnects/crashes.
            unit='cloudlab-netem-'+uuid.uuid4().hex[:10]
            units[node]=unit
            restore=restore_script(t['interface'])
            watchdog='systemd-run --quiet --unit='+unit+' --on-active=15m /bin/bash -c '+shlex.quote('set -euo pipefail\n'+restore)+'\n'
            cl.ssh(c,node,watchdog+scripts[node],sudo=True)
            (out/f'{node}-watchdog.txt').write_text(unit+'\n')
            status=cl.ssh(c,node,'tc -s qdisc show dev '+t['interface']+'; tc filter show dev '+t['interface'],capture=True,sudo=True).stdout
            (out/f'{node}-status.txt').write_text(status)
            assert '7e40:' in status and 'flowid 7e10:4' in status
        measured=ping_matrix(c)
        assert set(measured)==set(baseline)
        cross=0
        for app,now in measured.items():
            old=baseline[app]
            assert (now['node'],now['ip'])==(old['node'],old['ip']), 'Placement changed during netem verification'
            same=now['node']==now['source_node']; want=0 if same else delay
            cross+=not same
            assert abs((now['avg_ms']-old['avg_ms'])-want)<=1.0, f'RTT calibration failed for {app}'
        assert cross, 'No cross-node probe target'
        (out/'ping-netem.json').write_text(json.dumps(measured,indent=2))
        (out/'RTT_VERIFIED').write_text(str(delay)+'\n')
        env=dict(os.environ,CLOUDLAB_NETEM_EVIDENCE=str(out))
        child=subprocess.Popen(command,env=env,start_new_session=True)
        try:
            rc=child.wait(timeout=max_seconds)
            if rc: raise subprocess.CalledProcessError(rc,command)
        except BaseException:
            if child.poll() is None:
                os.killpg(child.pid,signal.SIGTERM)
                try: child.wait(timeout=30)
                except subprocess.TimeoutExpired:
                    os.killpg(child.pid,signal.SIGKILL);child.wait()
            raise
    finally:
        errors=[]
        for node in touched:
            t=targets[node]
            try:
                counters=cl.ssh(c,node,'tc -s qdisc show dev '+t['interface'],capture=True,sudo=True).stdout
                (out/f'{node}-counters.txt').write_text(counters)
            except Exception:
                (out/f'{node}-counter-error.txt').write_text('Could not collect counters; still attempting restore\n')
            try:
                cl.ssh(c,node,restore_script(t['interface']),sudo=True)
                # Cancel only after successful restoration; an old timer must never undo a later run.
                cl.ssh(c,node,'systemctl stop '+shlex.quote(units[node]+'.timer')+' || true',sudo=True)
            except Exception: errors.append(node)
        if errors: raise ValueError(f'Cleanup failed on {errors}; remote watchdog remains scheduled; inspect before continuing')
        cl.network_guard(c)


def main():
    a=argparse.ArgumentParser(); a.add_argument('action',choices=['plan','run','status']);a.add_argument('--delay',type=int,choices=[5,10],default=5)
    a.add_argument('--max-seconds',type=int,default=600)
    v,command=a.parse_known_args();v.command=command;c=cl.config();out=cl.result_dir('netem-'+v.action);print(out,flush=True)
    if v.action=='plan': plan(c,v.delay,out)
    elif v.action=='status': print(json.dumps(inspect(c),indent=2))
    else:
        command=v.command[1:] if v.command[:1]==['--'] else v.command
        assert command, 'Supply a bounded command after --; maximum child runtime 600 seconds per invocation'
        execute(c,v.delay,command,out,v.max_seconds)


if __name__=='__main__':
    try: main()
    except (ValueError,AssertionError,subprocess.CalledProcessError,subprocess.TimeoutExpired) as e:
        print('ERROR: '+(str(e) if not isinstance(e,subprocess.CalledProcessError) else 'remote command failed'),file=sys.stderr);sys.exit(1)
