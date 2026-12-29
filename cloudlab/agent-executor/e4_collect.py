"""Collect ended E4 owned evidence; private DB storage is never in this root."""
import argparse
import base64
import datetime as dt
import hashlib
import io
import json
from pathlib import Path
import re
import tarfile

import task8_measure as m


def collect(c,root):
    if dt.datetime.fromisoformat(c['EXPIRES_AT'])<=dt.datetime.now(dt.timezone.utc):
        raise ValueError('CloudLab lease expired; use local evidence rather than reconnecting old nodes')
    prepared=json.loads((root/'prepared.json').read_text());remote=prepared['remote']
    encoded=m.remote(c,'node0',f'''from pathlib import Path
import base64,io,json,tarfile,hashlib
p=Path({remote!r});r=json.loads((p/'results/results.json').read_text())
assert r['status'] in ('completed','failed'),'Still running'
assert all(hashlib.sha256((p/'code'/n).read_bytes()).hexdigest()==v for n,v in {prepared['sources']!r}.items())
for path in (p/'results').glob('coloc-*/session.json'):
 s=json.loads(path.read_text());assert s['status']!='cleanup_failed' and not s['owned_tasks'] and not s.get('cleanup_errors')
 assert not s.get('business_database_namespace') or s.get('business_database_removed') is True
buffer=io.BytesIO()
with tarfile.open(fileobj=buffer,mode='w:gz') as t:
 for name in ('code','results','controller.json','controller.log'):t.add(p/name,arcname=name)
print(base64.b64encode(buffer.getvalue()).decode())
''',timeout=60)
    raw=base64.b64decode(encoded);target=root/'raw';target.mkdir(mode=0o700,exist_ok=False)
    keyfile=Path(__file__).resolve().parents[1]/'.state/task7-api-key';configured=keyfile.read_bytes().strip() if keyfile.is_file() else b''
    with tarfile.open(fileobj=io.BytesIO(raw)) as t:
        for member in t.getmembers():
            if not member.isfile():continue
            data=t.extractfile(member).read()
            if configured and configured in data:raise ValueError('Configured API Key in evidence')
            if re.search(rb'-----BEGIN (?:OPENSSH |RSA |EC )?PRIVATE KEY-----',data):raise ValueError('Private key in evidence')
            if re.search(rb'eyJ[A-Za-z0-9_-]{15,}\.[A-Za-z0-9_-]{15,}\.[A-Za-z0-9_-]{15,}',data):raise ValueError('JWT-like token in evidence')
        t.extractall(target,filter='data')
    (root/'remote-evidence.tar.gz').write_bytes(raw)
    result=json.loads((target/'results/results.json').read_text())
    return {'status':result['status'],'samples':len(result.get('samples',[])),'sha256':hashlib.sha256(raw).hexdigest()}


if __name__=='__main__':
    p=argparse.ArgumentParser();p.add_argument('--config',type=Path,required=True);p.add_argument('root',type=Path);a=p.parse_args()
    print(json.dumps(collect(m.cl.config(a.config),a.root)))
