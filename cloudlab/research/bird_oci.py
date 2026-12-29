"""Fetch only database payload layers from the official HF-linked public OCI images.

No Docker daemon/container/agent execution. Anonymous registry pull tokens are
memory-only and removed on cross-host redirects. All blobs are SHA256 checked.
"""
import argparse
import datetime as dt
import hashlib
import json
import re
import shutil
import tarfile
import time
from pathlib import Path
import urllib.parse
import urllib.request
import urllib.error

ACCEPT=', '.join(('application/vnd.oci.image.index.v1+json','application/vnd.docker.distribution.manifest.list.v2+json',
                  'application/vnd.oci.image.manifest.v1+json','application/vnd.docker.distribution.manifest.v2+json'))


class SafeRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self,req,fp,code,msg,headers,newurl):
        response=super().redirect_request(req,fp,code,msg,headers,newurl)
        if response is not None and urllib.parse.urlsplit(req.full_url).hostname!=urllib.parse.urlsplit(newurl).hostname:
            response.remove_header('Authorization')
        return response


class Registry:
    def __init__(self,dialect):
        if dialect not in ('sqlite','postgresql'):raise ValueError('Official database repositories only')
        self.repository='3036197201/bird-mini-dev-'+dialect
        self.opener=urllib.request.build_opener(SafeRedirect());self.token=None;self.until=0

    def auth(self):
        if self.token is not None and time.monotonic()<self.until:return
        url='https://auth.docker.io/token?'+urllib.parse.urlencode({'service':'registry.docker.io','scope':'repository:'+self.repository+':pull'})
        with self.opener.open(url,timeout=30) as response:data=json.load(response)
        self.token=data['token'];self.until=time.monotonic()+max(30,int(data.get('expires_in',300))-30)

    def open(self,path):
        self.auth()
        request=urllib.request.Request('https://registry-1.docker.io/v2/'+self.repository+'/'+path,
            headers={'Authorization':'Bearer '+self.token,'Accept':ACCEPT,'User-Agent':'colocation-data-preparation'})
        for attempt in range(3):
            try:return self.opener.open(request,timeout=30)
            except urllib.error.HTTPError as exc:
                # Never work around registry authorization or rate limits.
                if exc.code not in (500,502,503,504) or attempt==2:raise
            except (urllib.error.URLError,TimeoutError):
                if attempt==2:raise
            time.sleep(attempt+1)

    def small(self,path,expected=None):
        with self.open(path) as response:raw=response.read(4*1024**2+1)
        if len(raw)>4*1024**2:raise ValueError('Unexpected large image metadata')
        digest='sha256:'+hashlib.sha256(raw).hexdigest()
        if expected is not None and digest!=expected:raise ValueError('Image metadata hash mismatch')
        return json.loads(raw),digest

    def resolve(self,tag):
        if not re.fullmatch(r'(?:sha256:[a-f0-9]{64}|[A-Za-z0-9_.-]{1,180})',tag):raise ValueError('Bounded OCI tag/digest')
        index,index_digest=self.small('manifests/'+tag,tag if tag.startswith('sha256:') else None)
        if 'manifests' in index:
            choices=[x for x in index['manifests'] if x.get('platform',{}).get('architecture')=='amd64' and x['platform'].get('os')=='linux']
            if len(choices)!=1:raise ValueError('Exactly one linux/amd64 manifest required')
            image,digest=self.small('manifests/'+choices[0]['digest'],choices[0]['digest'])
        else:image=index;digest=index_digest
        config,_=self.small('blobs/'+image['config']['digest'],image['config']['digest'])
        history=[x for x in config.get('history',[]) if not x.get('empty_layer',False)]
        if len(history)!=len(image['layers']):raise ValueError('Cannot reliably map payload layers to build history')
        layers=[{**layer,'copy_command':item.get('created_by') if item.get('created_by','').startswith('COPY') else None} for layer,item in zip(image['layers'],history)]
        versions={}
        for entry in config.get('config',{}).get('Env',[]):
            name,_,value=entry.partition('=')
            if name in ('PG_MAJOR','PG_VERSION','PYTHON_VERSION','SQLITE_VERSION'):versions[name]=value
        return {'repository':self.repository,'tag':tag,'index_digest':index_digest,'manifest_digest':digest,
            'config_digest':image['config']['digest'],'architecture':config['architecture'],'os':config['os'],
            'declared_versions':versions,'layers':layers,'container_executed':False}

    def blob(self,layer,cache):
        digest=layer['digest']
        if not re.fullmatch(r'sha256:[a-f0-9]{64}',digest) or not 0<layer['size']<=1024**3:raise ValueError('Bounded standard database layer required')
        cache.mkdir(parents=True,exist_ok=True);target=cache/(digest.split(':')[1]+'.layer')
        if target.is_file():
            if target.stat().st_size!=layer['size'] or sha(target)!=digest.split(':')[1]:raise ValueError('Cached blob corrupt')
            return target
        if shutil.disk_usage(cache).free<layer['size']+2*1024**3:raise ValueError('Insufficient disk reserve')
        temporary=target.with_suffix('.part');h=hashlib.sha256();count=0;next_message=32*1024**2
        # A partial transfer is not evidence. Restart it; never trust partial bytes.
        temporary.unlink(missing_ok=True)
        with self.open('blobs/'+digest) as response,temporary.open('xb') as output:
            while True:
                chunk=response.read(1024**2)
                if not chunk:break
                count+=len(chunk)
                if count>layer['size']:raise ValueError('Blob exceeds declared size')
                h.update(chunk);output.write(chunk)
                if count>=next_message:
                    print(json.dumps({'event':'database_payload_download','digest_prefix':digest[:22],'bytes':count}),flush=True);next_message+=32*1024**2
        if count!=layer['size'] or h.hexdigest()!=digest.split(':')[1]:raise ValueError('Payload SHA256 mismatch')
        temporary.replace(target);return target


def sha(path):
    h=hashlib.sha256()
    with path.open('rb') as file:
        while chunk:=file.read(1024**2):h.update(chunk)
    return h.hexdigest()


def prepare(state,*,download=True,postgres_dump=False):
    queryfile=state/'hf/data/mini_dev_sqlite.jsonl'
    database_ids=sorted({json.loads(line)['db_id'] for line in queryfile.read_text().splitlines()})
    if len(database_ids)!=11 or any(not re.fullmatch(r'[a-z0-9_]+',n) for n in database_ids):raise ValueError('Canonical eleven database IDs required')
    out=state/'databases';out.mkdir(exist_ok=True);metadata=state/'oci-current';metadata.mkdir(exist_ok=True)
    report={'status':'preparing','created_at':dt.datetime.now(dt.timezone.utc).isoformat(),'images':{},'sqlite_files':{},'postgres_dump_files':[],
            'actual_model_calls':0,'containers_executed':0,'scope':'HF-linked reviewed Mini-Dev1024-r1 per-database tags; data payloads only'}
    if (metadata/'lock.json').is_file():
        report=json.loads((metadata/'lock.json').read_text())
        if report['actual_model_calls']!=0 or report['containers_executed']!=0:raise ValueError('Unexpected provenance')
        for item in list(report['sqlite_files'].values())+report['postgres_dump_files']:
            file=Path(item['path'])
            if not file.is_file() or file.stat().st_size!=item['bytes'] or sha(file)!=item['sha256']:raise ValueError('Previously verified database changed')
        report['status']='preparing'
    def save():(metadata/'lock.json').write_text(json.dumps(report,indent=2)+'\n')
    if report['postgres_dump_files'] and len(report['postgres_dump_files'])!=11:
        raise ValueError('Incomplete prior dump extraction: preserve it and use a new state directory')
    pins=json.loads(Path(__file__).with_name('bird_oci_lock.json').read_text())['images']
    save();dump_done=bool(report['postgres_dump_files'])
    for dialect in ('sqlite','postgresql'):
        registry=Registry(dialect);report['images'].setdefault(dialect,{})
        for database in database_ids:
            pin=pins[dialect][database]
            if pin['repository']!=registry.repository:raise ValueError('Pinned repository mismatch')
            image=report['images'][dialect].get(database)
            if image is None:
                image=registry.resolve(pin['index_digest']);image['tag']=pin['tag']
                report['images'][dialect][database]=image;save()
            if any(image[k]!=pin[k] for k in ('index_digest','manifest_digest','config_digest')):raise ValueError('Pinned image metadata mismatch')
            for layer in pin['payload_layers']:
                if not any(all(actual[k]==layer[k] for k in layer) for actual in image['layers']):raise ValueError('Pinned payload layer mismatch')
            if dialect=='sqlite' and database in report['sqlite_files']:continue
            if dialect=='sqlite' and download:
                matches=[x for x in image['layers'] if x.get('copy_command') and 'COPY seed.sqlite ' in x['copy_command']]
                if len(matches)!=1:raise ValueError('Exactly one reviewed SQLite seed layer required')
                layer=matches[0];blob=registry.blob(layer,state/'oci-blobs');target=out/database/(database+'.sqlite');target.parent.mkdir(exist_ok=True)
                if target.exists():raise ValueError('Preserve prior database extraction; use a new state directory')
                with tarfile.open(blob,'r:*') as archive:
                    members=[m for m in archive.getmembers() if m.isfile() and m.name.endswith('/seed.sqlite')]
                    if len(members)!=1 or members[0].size>4*1024**3:raise ValueError('Bounded single seed file required')
                    with archive.extractfile(members[0]) as source,target.open('xb') as destination:
                        first=source.read(16)
                        if first!=b'SQLite format 3\x00':raise ValueError('SQLite header invalid')
                        destination.write(first);shutil.copyfileobj(source,destination,1024**2)
                target.chmod(0o444)
                report['sqlite_files'][database]={'path':str(target),'bytes':target.stat().st_size,'sha256':sha(target),'layer_digest':layer['digest'],'source_manifest_digest':image['manifest_digest']};save()
                print(json.dumps({'event':'sqlite_database_ready','database':database,'bytes':target.stat().st_size}),flush=True)
            if dialect=='postgresql' and postgres_dump and not dump_done:
                matches=[x for x in image['layers'] if x.get('copy_command') and 'COPY build/postgresql/dumps/' in x['copy_command']]
                if len(matches)!=1:raise ValueError('Reviewed PostgreSQL dump layer missing')
                blob=registry.blob(matches[0],state/'oci-blobs');dump_root=state/'postgres-dumps';dump_root.mkdir(exist_ok=True)
                with tarfile.open(blob,'r:*') as archive:
                    files=[m for m in archive.getmembers() if m.isfile() and m.name.endswith(('.sql','.dump'))]
                    if not files:raise ValueError('No database dump payloads found')
                    if sum(m.size for m in files)>8*1024**3:raise ValueError('Uncompressed PostgreSQL data bound')
                    for i,member in enumerate(files):
                        # Ignore archive paths; save controlled numbered filenames.
                        destination=dump_root/(str(i)+'-'+Path(member.name).name)
                        if destination.exists():raise ValueError('Do not overwrite imported data')
                        with archive.extractfile(member) as source,destination.open('xb') as output:shutil.copyfileobj(source,output,1024**2)
                        destination.chmod(0o444);report['postgres_dump_files'].append({'archive_member':member.name,'path':str(destination),'bytes':destination.stat().st_size,'sha256':sha(destination)})
                dump_done=True;save()
                print(json.dumps({'event':'postgres_dumps_ready','files':len(files),'bytes':sum(x['bytes'] for x in report['postgres_dump_files'])}),flush=True)
    report['status']='completed';save();return report


if __name__=='__main__':
    p=argparse.ArgumentParser();p.add_argument('--state',type=Path,required=True);p.add_argument('--metadata-only',action='store_true');p.add_argument('--postgres-dumps',action='store_true');a=p.parse_args()
    result=prepare(a.state,download=not a.metadata_only,postgres_dump=a.postgres_dumps)
    print(json.dumps({'status':result['status'],'sqlite_files':len(result['sqlite_files']),'postgres_dump_files':len(result['postgres_dump_files']),'actual_model_calls':0,'containers_executed':0}),flush=True)
