"""Collect an ended E2 controller's owned evidence, never dependency binaries."""
import argparse
import base64
import datetime as dt
import hashlib
import io
import json
from pathlib import Path
import tarfile

import task8_measure as m


def collect(c,root):
    if dt.datetime.fromisoformat(c['EXPIRES_AT'])<=dt.datetime.now(dt.timezone.utc):
        raise ValueError('CloudLab lease expired; use the already collected local archive, not old SSH nodes')
    prepared=json.loads((root/'prepared.json').read_text());remote=prepared['remote']
    encoded=m.remote(c,'node0',f'''from pathlib import Path
import base64,io,json,tarfile,hashlib
p=Path({remote!r});r=json.loads((p/'results/results.json').read_text())
assert r['status'] in ('completed','failed'),'Controller still running'
assert all(hashlib.sha256((p/'code'/name).read_bytes()).hexdigest()==value for name,value in {prepared['source_sha256']!r}.items())
buffer=io.BytesIO()
with tarfile.open(fileobj=buffer,mode='w:gz') as t:
 for name in ('code','results','controller.json','controller.log'):t.add(p/name,arcname=name)
print(base64.b64encode(buffer.getvalue()).decode())
''',timeout=60)
    raw=base64.b64decode(encoded)
    (root/'remote-evidence.tar.gz').write_bytes(raw)
    target=root/'raw';target.mkdir(mode=0o700,exist_ok=False)
    with tarfile.open(fileobj=io.BytesIO(raw)) as t:t.extractall(target,filter='data')
    result=json.loads((target/'results/results.json').read_text())
    for file in target.glob('results/coloc-*/session.json'):
        session=json.loads(file.read_text())
        if session['status']=='cleanup_failed' or session.get('owned_tasks') or session.get('owned_workspaces') or session.get('cleanup_errors'):
            raise ValueError('Cleanup incomplete; retained lock requires recovery')
    return {'status':result['status'],'samples':len(result.get('samples',[])),'sha256':hashlib.sha256(raw).hexdigest()}


def main():
    p=argparse.ArgumentParser();p.add_argument('--config',type=Path,required=True);p.add_argument('root',type=Path);a=p.parse_args()
    print(json.dumps(collect(m.cl.config(a.config),a.root)))


if __name__=='__main__':main()
