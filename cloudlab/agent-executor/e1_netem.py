"""Owned E1 site filters on dynamically discovered private host-gw interfaces.

No address, route, iptables or public-interface mutation. Both 0/50ms arms use
the same prio/netem queue hierarchy. Only opposite-site worker IPs and PodCIDRs
match; node0 control traffic and Internet destinations do not match.
"""
import ipaddress
import json
import re
import shlex
import uuid

import task8_measure as m

SITES={'node1':'A','node2':'A','node3':'A','node4':'B','node5':'B'}


def inspect(c):
    if tuple(m.cl.NODES)!=tuple('node'+str(i) for i in range(6)):
        raise ValueError('Six-node context required')
    config=json.loads(m.cl.kube(c,['get','cm','-n','kube-flannel','kube-flannel-cfg','-o','json']))
    if json.loads(config['data']['net-conf.json'])['Backend']['Type']!='host-gw':
        raise ValueError('Private destination filters require verified host-gw')
    nodes=json.loads(m.cl.kube(c,['get','nodes','-o','json']))['items']
    cidrs={n['metadata']['name']:n['spec']['podCIDR'] for n in nodes}
    result={}
    for node in SITES:
        peers=[n for n in SITES if n!=node]
        addresses={n:c['NODE'+str(m.cl.NODES.index(n))+'_IP'] for n in peers}
        data=json.loads(m.remote(c,node,f'''import json,subprocess
peers={addresses!r}
print(json.dumps({{'routes':{{n:json.loads(subprocess.check_output(['ip','-j','route','get',ip]))[0] for n,ip in peers.items()}},
'defaults':json.loads(subprocess.check_output(['ip','-j','route','show','default'])),
'addresses':json.loads(subprocess.check_output(['ip','-j','address'])),
'qdisc':json.loads(subprocess.check_output(['tc','-j','-d','qdisc','show']))}}))
'''))
        devs={r['dev'] for r in data['routes'].values()}
        if len(devs)!=1:raise ValueError('Peers use different interfaces')
        dev=devs.pop();public={r['dev'] for r in data['defaults']}
        own=c['NODE'+str(m.cl.NODES.index(node))+'_IP']
        iface=next(a for a in data['addresses'] if a['ifname']==dev)
        inet=[a['local'] for a in iface.get('addr_info',[]) if a['family']=='inet']
        if dev in public or inet!=[own] or not re.fullmatch(r'[A-Za-z0-9_.-]+',dev):
            raise ValueError('Private interface/address check failed')
        if any(r.get('gateway') or r.get('prefsrc')!=own for r in data['routes'].values()):
            raise ValueError('Expected directly connected experiment LAN')
        qdisc=[q for q in data['qdisc'] if q['dev']==dev]
        if [q['kind'] for q in qdisc if q.get('root')]!=['mq'] or any(q['kind'] not in ('mq','fq_codel') for q in qdisc):
            raise ValueError('Refuse to replace a custom or active experiment qdisc')
        destinations=[]
        for peer in peers:
            if SITES[peer]==SITES[node]:continue
            for value in (addresses[peer]+'/32',cidrs[peer]):
                net=ipaddress.ip_network(value)
                if not any(net.subnet_of(ipaddress.ip_network(private)) for private in ('10.0.0.0/8','172.16.0.0/12','192.168.0.0/16')):
                    raise ValueError('Only RFC1918 worker/Pod destinations permitted')
                destinations.append(str(net))
        result[node]={'interface':dev,'private_ip':own,'destinations':destinations,'original_qdisc':qdisc,'site':SITES[node]}
    return result


def scripts(target, extra_rtt_ms, token):
    if extra_rtt_ms not in (0,50) or not re.fullmatch(r'[0-9a-f]{16}',token):
        raise ValueError('Only frozen 0/50ms conditions with an owned token')
    dev=target['interface']
    if not re.fullmatch(r'[A-Za-z0-9_.-]+',dev):raise ValueError('Invalid interface')
    destinations=[]
    for d in target['destinations']:
        net=ipaddress.ip_network(d)
        if not any(net.subnet_of(ipaddress.ip_network(p)) for p in ('10.0.0.0/8','172.16.0.0/12','192.168.0.0/16')):
            raise ValueError('Non-private shaping destination')
        destinations.append(str(net))
    marker='/run/cloudlab-e1-'+dev+'.owner'
    # A stale watchdog cannot undo a later run: exact owner token + handle gate.
    restore=f'''set -eu
if [ -f {marker} ] && [ "$(cat {marker})" = {token} ]; then
 if tc qdisc show dev {dev} | grep -q '^qdisc prio 7e10: root'; then tc qdisc replace dev {dev} root mq; fi
 ! tc qdisc show dev {dev} | grep -qE '7e10:|7e40:'
 rm -f {marker}
fi
'''
    apply=f'''set -eu
python3 - <<'GUARD'
import json,subprocess
dev={dev!r};own={target['private_ip']!r}
assert dev not in {{r['dev'] for r in json.loads(subprocess.check_output(['ip','-j','route','show','default']))}}
iface=next(a for a in json.loads(subprocess.check_output(['ip','-j','address'])) if a['ifname']==dev)
assert [a['local'] for a in iface.get('addr_info',[]) if a['family']=='inet']==[own]
q=json.loads(subprocess.check_output(['tc','-j','qdisc','show','dev',dev]))
assert [v['kind'] for v in q if v.get('root')]==['mq']
GUARD
(set -C; printf '%s' {token} > {marker})
systemd-run --quiet --unit=cloudlab-e1-{token} --on-active=15m /bin/bash -c {shlex.quote(restore)}
tc qdisc replace dev {dev} root handle 7e10: prio bands 4 priomap 0 0 0 0 0 0 0 0 0 0 0 0 0 0 0 0
tc qdisc add dev {dev} parent 7e10:4 handle 7e40: netem delay {extra_rtt_ms/2:g}ms
'''
    for priority,cidr in enumerate(destinations,1):
        apply+=f'tc filter add dev {dev} parent 7e10: protocol ip prio {priority} u32 match ip dst {cidr} flowid 7e10:4\n'
    return apply,restore


class Shaping:
    def __init__(self,c,targets,rtt,output):
        self.c,self.targets,self.rtt,self.output=c,targets,rtt,output
        self.token=uuid.uuid4().hex[:16];self.touched=[]

    def apply(self):
        if self.c.get('NETWORK_CHANGE_APPROVED') != 'yes':
            raise ValueError('Explicit private qdisc change authorization required')
        self.output.mkdir(parents=True,exist_ok=False)
        for node,target in self.targets.items():
            apply,restore=scripts(target,self.rtt,self.token)
            (self.output/(node+'-apply.sh')).write_text(apply)
            (self.output/(node+'-restore.sh')).write_text(restore)
            self.touched.append(node)
            m.remote(self.c,node,'import subprocess\nsubprocess.run(["bash","-s"],input='+repr(apply)+',text=True,check=True)')

    def close(self):
        errors=[];counter_errors=[]
        for node in reversed(self.touched):
            try:
                dev=self.targets[node]['interface']
                code=f"import subprocess,json;print(json.dumps({{'qdiscs':json.loads(subprocess.check_output(['tc','-j','-s','qdisc','show','dev',{dev!r}])),'filters':json.loads(subprocess.check_output(['tc','-j','-s','filter','show','dev',{dev!r},'parent','7e10:']))}}))"
                data=json.loads(m.remote(self.c,node,code))
                (self.output/(node+'-counters.json')).write_text(json.dumps(data,indent=2)+'\n')
            except Exception:counter_errors.append(node)
            try:
                restore=scripts(self.targets[node],self.rtt,self.token)[1]
                code='import subprocess\nsubprocess.run(["bash","-s"],input='+repr(restore)+',text=True,check=True)\n'
                code+=f'subprocess.run(["systemctl","stop","cloudlab-e1-{self.token}.timer"],check=True)\n'
                m.remote(self.c,node,code)
            except Exception:errors.append(node)
        (self.output/'cleanup.json').write_text(json.dumps({'errors':errors,'counter_errors':counter_errors,'token':self.token}))
        if errors:raise RuntimeError('E1 qdisc restoration failed; owned watchdogs retained: '+','.join(errors))
        self.touched.clear()
