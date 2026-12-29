"""Bounded read-only SQLite EX preparation, separate from model accuracy.

The official pinned EX is equality of Python row sets: ignores order and row
duplicates, preserves column order, uses exact Python equality (no tolerance).
Our executor adds read-only and resource restrictions absent from that script.
"""
import argparse
import ast
import hashlib
import json
import multiprocessing as mp
from pathlib import Path
import resource
import sqlite3
import time

try:
    from .bird_prepare import verify_downloads
except ImportError:
    from bird_prepare import verify_downloads


def strict_ex(predicted,ground_truth):return int(set(predicted)==set(ground_truth))


def official_ex(state):
    verify_downloads(state)
    tree=ast.parse((state/'github/evaluation/evaluation_ex.py').read_text())
    function=next(n for n in tree.body if isinstance(n,ast.FunctionDef) and n.name=='calculate_ex')
    namespace={};exec(compile(ast.Module(body=[function],type_ignores=[]),'<pinned BIRD calculate_ex>','exec'),namespace)
    return namespace['calculate_ex']


def read_only_query(path,sql,*,seconds=3,max_rows=100_000,max_bytes=8_000_000):
    if not isinstance(sql,str) or len(sql)>100_000:raise ValueError('SQL length bound')
    db=sqlite3.connect(path.resolve().as_uri()+'?mode=ro&immutable=1',uri=True)
    try:
        db.enable_load_extension(False);db.execute('PRAGMA query_only=ON')
        db.setlimit(sqlite3.SQLITE_LIMIT_LENGTH,max_bytes);db.setlimit(sqlite3.SQLITE_LIMIT_SQL_LENGTH,100_000)
        allowed={sqlite3.SQLITE_SELECT,sqlite3.SQLITE_READ,sqlite3.SQLITE_FUNCTION,sqlite3.SQLITE_RECURSIVE}
        denied_functions={'load_extension','readfile','writefile','fts3_tokenizer'}
        def authorize(action,arg1,arg2,_database,_trigger):
            if action not in allowed:return sqlite3.SQLITE_DENY
            if action==sqlite3.SQLITE_FUNCTION and str(arg2).lower() in denied_functions:return sqlite3.SQLITE_DENY
            return sqlite3.SQLITE_OK
        db.set_authorizer(authorize);deadline=time.monotonic()+seconds
        db.set_progress_handler(lambda:int(time.monotonic()>deadline),1000)
        cursor=db.execute(sql);rows=[];size=0
        while batch:=cursor.fetchmany(256):
            rows.extend(batch);size+=sum(len(repr(row).encode()) for row in batch)
            if len(rows)>max_rows or size>max_bytes:raise ValueError('Result bound exceeded')
            if time.monotonic()>deadline:raise TimeoutError('Query deadline')
        return rows
    finally:db.close()


def _worker(send,path,predicted,gold,timeout):
    resource.setrlimit(resource.RLIMIT_AS,(512*1024**2,512*1024**2))
    resource.setrlimit(resource.RLIMIT_CPU,(int(timeout)+1,int(timeout)+2))
    try:
        started=time.monotonic();a=read_only_query(path,predicted,seconds=timeout);b=read_only_query(path,gold,seconds=timeout)
        send.send({'status':'ok','execution_match':bool(strict_ex(a,b)),'predicted_row_count':len(a),'gold_row_count':len(b),
                   'elapsed_ms':(time.monotonic()-started)*1000,'semantic_correct':None})
    except Exception as exc:send.send({'status':'error','error_type':type(exc).__name__,'execution_match':False,'semantic_correct':None})
    finally:send.close()


def bounded_pair(path,predicted,gold,timeout=3):
    context=mp.get_context('spawn');receive,send=context.Pipe(duplex=False)
    process=context.Process(target=_worker,args=(send,path,predicted,gold,timeout));process.start();send.close()
    try:
        if receive.poll(timeout*2+3):
            try:return receive.recv()
            except EOFError:return {'status':'error','error_type':'WorkerExited','execution_match':False,'semantic_correct':None}
        return {'status':'error','error_type':'HardTimeout','execution_match':False,'semantic_correct':None}
    finally:
        if process.is_alive():process.terminate()
        process.join(2);receive.close()


def smoke(state,output):
    # Deterministic first question per database, plus two publisher regressions.
    compare=official_ex(state)
    fixtures=[([(1,),(1,)],[(1,)]), ([(1,),(2,)],[(2,),(1,)]), ([(1,2)],[(2,1)]), ([(.1,)],[(.100001,)])]
    if any(strict_ex(a,b)!=compare(a,b) for a,b in fixtures):raise ValueError('Official EX semantics mismatch')
    rows=[json.loads(line) for line in (state/'hf/data/mini_dev_sqlite.jsonl').read_text().splitlines()]
    selected={}
    for row in rows:selected.setdefault(row['db_id'],row)
    tasks={r['question_id']:r for r in selected.values()}
    for row in rows:
        if row['question_id'] in (62,383):tasks[row['question_id']]=row
    oci=json.loads((state/'oci-current/lock.json').read_text());results=[]
    for qid,row in sorted(tasks.items()):
        info=oci['sqlite_files'][row['db_id']];path=Path(info['path'])
        if hashlib.sha256(path.read_bytes()).hexdigest()!=info['sha256']:raise ValueError('Database hash changed')
        result=bounded_pair(path,row['SQL'],row['SQL'])
        result.update({'task_id':qid,'database_id':row['db_id'],'purpose':'gold-vs-itself executor smoke; not model accuracy'})
        results.append(result);print(json.dumps({k:result[k] for k in ('task_id','database_id','status')}),flush=True)
    report={'status':'passed' if all(r['status']=='ok' and r['execution_match'] for r in results) else 'incomplete',
        'tasks':len(results),'distinct_databases':len(selected),'results':results,'official_comparator_fixture_checks':len(fixtures),
        'metric':'strict row-set EX','actual_model_calls':0,'model_accuracy_measured':False,
        'postgresql_queries_executed':0,'limits':{'pair_hard_seconds':9,'query_seconds':3,'rows':100000,'result_repr_bytes':8000000,'process_address_space_mib':512},
        'sqlite_runtime_version':sqlite3.sqlite_version}
    output.parent.mkdir(parents=True,exist_ok=True)
    with output.open('x') as file:json.dump(report,file,indent=2);file.write('\n')
    return report


def publisher_regressions(state,output):
    verify_downloads(state)
    manifest=json.loads((state/'hf/manifest.json').read_text())
    expected=manifest['cross_dialect_comparison']['scoring_regressions_expected_outputs']
    queries={r['question_id']:r for r in (json.loads(line) for line in (state/'hf/data/mini_dev_sqlite.jsonl').read_text().splitlines())}
    checks=[]
    for qid,answers in expected.items():
        row=queries[int(qid)];path=state/'databases'/row['db_id']/(row['db_id']+'.sqlite')
        # Publisher-provided scalar counts, checked in the same bounded worker.
        answer=int(answers['sqlite']);result=bounded_pair(path,row['SQL'],'SELECT '+str(answer))
        if result['status']!='ok' or result['execution_match'] is not True:raise ValueError('Publisher regression mismatch')
        checks.append({'task_id':int(qid),'database_id':row['db_id'],'publisher_scalar_count':answer,'passed':True})
    report={'status':'passed','checks':checks,'semantic_correctness_independently_established':False,'source':'pinned publisher manifest regression counts','actual_model_calls':0}
    with output.open('x') as file:json.dump(report,file,indent=2);file.write('\n')
    return report


if __name__=='__main__':
    p=argparse.ArgumentParser();p.add_argument('--state',type=Path,required=True);p.add_argument('--output',type=Path,required=True);p.add_argument('--publisher-regressions',action='store_true');a=p.parse_args()
    r=publisher_regressions(a.state,a.output) if a.publisher_regressions else smoke(a.state,a.output)
    print(json.dumps({k:v for k,v in r.items() if k!='results'},indent=2))
