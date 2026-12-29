import json
from pathlib import Path
import re
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'agent-executor'))
import deploy as d


class SixWorkerVerificationTests(unittest.TestCase):
    def exercise(self,changed_uid=False):
        nodes=['node'+str(i) for i in range(1,6)];names=['cloudlab-smoke-'+f'{i:08x}' for i in range(5)]
        pods=[{'metadata':{'name':'worker-'+n},'spec':{'nodeName':n},'status':{'podIP':f'10.244.{i}.2','conditions':[{'type':'Ready','status':'True'}]}} for i,n in enumerate(nodes,1)]
        reads={};deleted=[]
        def shell(c,script,capture=False):
            match=re.search(r'get task (cloudlab-smoke-[a-f0-9]+)',script)
            if match:
                name=match[1];reads[name]=reads.get(name,0)+1
                uid='other' if changed_uid and reads[name]>1 else 'uid-'+name
                return SimpleNamespace(stdout=d.yaml.safe_dump({'metadata':{'name':name,'uid':uid}}))
            match=re.search(r'delete task (cloudlab-smoke-[a-f0-9]+)',script)
            if match:deleted.append(match[1])
            return SimpleNamespace(stdout='runtime-ok\n'*5 if 'runtime-ok' in script else 'ok\n')
        def kube(c,args,*other):
            if args[:2]==['get','pods']:return json.dumps({'items':pods})
            if args[0]=='logs' and '--tail=1000' in args:
                return '\n'.join(json.dumps({'name':name,'msg':'task successfully resumed','workerIP':f'10.244.{i}.2:443'}) for i,name in enumerate(names,1))
            return ''
        with tempfile.TemporaryDirectory() as tmp,patch.object(d,'verification_image',return_value='pinned-test-image'),patch.object(d,'shell',side_effect=shell),patch.object(d.cl,'kube',side_effect=kube),patch.object(d.cl,'ssh',return_value=SimpleNamespace(stdout='resources')),patch.object(d.uuid,'uuid4',side_effect=[SimpleNamespace(hex=f'{i:08x}'+'0'*24) for i in range(5)]):
            d.verify({'AX_WORKER_NODES':' '.join(nodes),'AX_VERIFY_DELETE_TASKS':'yes'},Path(tmp))
            self.assertEqual(len(json.loads((Path(tmp)/'task-node-evidence.json').read_text())),5)
        return names,deleted

    def test_all_five_workers_proved_and_only_created_uids_deleted(self):
        with patch.object(d.cl,'NODES',tuple('node'+str(i) for i in range(6))):
            names,deleted=self.exercise();self.assertEqual(names,deleted)

    def test_identity_change_stops_cleanup(self):
        with patch.object(d.cl,'NODES',tuple('node'+str(i) for i in range(6))):
            with self.assertRaisesRegex(ValueError,'identity changed'):self.exercise(changed_uid=True)


if __name__=='__main__':unittest.main()
