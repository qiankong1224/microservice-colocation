"""Pinned public BIRD text preparation; no model calls or database mutation.

Publish features, counts and hashes, not question text or gold SQL. Gold-derived
features and difficulty labels go in a separate offline-only CSV.
"""
import argparse
from collections import Counter
import csv
import hashlib
import json
from pathlib import Path
import urllib.request

LOCK=Path(__file__).with_name('bird_download_lock.json')


def digest(path):return hashlib.sha256(path.read_bytes()).hexdigest()


def verify_downloads(state,download=False):
    lock=json.loads(LOCK.read_text())
    for relative,item in lock['files'].items():
        target=state/relative
        if not target.is_file() and download:
            target.parent.mkdir(parents=True,exist_ok=True)
            with urllib.request.urlopen(item['url'],timeout=45) as response:raw=response.read(item['bytes']+1)
            if len(raw)!=item['bytes'] or hashlib.sha256(raw).hexdigest()!=item['sha256']:raise ValueError('Pinned download mismatch: '+relative)
            target.write_bytes(raw)
        if not target.is_file() or target.stat().st_size!=item['bytes'] or digest(target)!=item['sha256']:raise ValueError('Pinned input missing/changed: '+relative)
    return lock


def csv_write(path,rows):
    if not rows:raise ValueError('Empty derived data')
    with path.open('x',newline='') as output:
        writer=csv.DictWriter(output,fieldnames=list(rows[0]));writer.writeheader();writer.writerows(rows)


def prepare(state,output,download=False):
    try:
        from .routing_features import online_features, offline_gold_features, schema_facts
    except ImportError:
        from routing_features import online_features, offline_gold_features, schema_facts
    lock=verify_downloads(state,download);manifest=json.loads((state/'hf/manifest.json').read_text())
    datasets={};online=[];offline=[];schema_rows=[];summary={}
    for dialect in ('sqlite','postgresql','mysql'):
        path=state/f'hf/data/mini_dev_{dialect}.jsonl'
        if digest(path)!=manifest['files'][dialect]['sha256']:raise ValueError('Publisher manifest mismatch')
        rows=[json.loads(line) for line in path.read_text().splitlines()];datasets[dialect]=rows
        ids=[r['question_id'] for r in rows];dbs=sorted({r['db_id'] for r in rows})
        if len(rows)!=500 or ids!=list(range(500)) or len(dbs)!=11:raise ValueError('Unexpected pinned release inventory')
        schemas=json.loads((state/f'hf/schemas/{dialect}.json').read_text())
        if set(schemas)!=set(dbs):raise ValueError('Schema database set mismatch')
        for db in dbs:
            facts=schema_facts(schemas[db],dialect)
            schema_rows.append({'dialect':dialect,'database_id':db,'task_count':sum(r['db_id']==db for r in rows),
                'table_count':len(facts['tables']),'column_count':len(facts['columns']),'foreign_key_count':facts['foreign_key_count'],
                'ddl_sha256':hashlib.sha256(schemas[db].encode()).hexdigest()})
        failures=[]
        for row in rows:
            identity={'dialect':dialect,'task_id':row['question_id'],'database_id':row['db_id']}
            f=online_features(question=row['question'],schema=schemas[row['db_id']],agent_role='SQL',branch_count=3,dialect=dialect)
            online.append({**identity,**f})
            try:gold=offline_gold_features(row['SQL'],dialect);error=''
            except Exception as exc:
                # Missing gold AST features remain missing, not fabricated zeros.
                gold={k:None for k in offline_gold_features('SELECT 1',dialect)};error=type(exc).__name__;failures.append(row['question_id'])
            offline.append({**identity,'difficulty_label':row['difficulty'],**gold,'parse_error':error})
        summary[dialect]={'tasks':len(rows),'databases':len(dbs),'difficulty_counts':dict(sorted(Counter(r['difficulty'] for r in rows).items())),
            'gold_feature_parse_failures':failures,'file_sha256':digest(path)}
    reference=[{k:v for k,v in row.items() if k!='SQL'} for row in datasets['sqlite']]
    if any([{k:v for k,v in row.items() if k!='SQL'} for row in rows]!=reference for rows in datasets.values()):raise ValueError('Non-SQL fields differ across dialects')
    output.mkdir(parents=True,exist_ok=False)
    csv_write(output/'online_features.csv',online);csv_write(output/'offline_gold_features.csv',offline);csv_write(output/'schema_inventory.csv',schema_rows)
    report={'status':'prepared','hf_revision':lock['hf_revision'],'github_revision':lock['github_revision'],'release':manifest['release'],
        'dialects':summary,'unique_questions':500,'total_dialect_queries':1500,'non_sql_fields_identical':True,
        'online_feature_rows':len(online),'online_branch_count_context':3,'online_role_context':'SQL',
        'gold_sql_used_for_online_routing':False,'publisher_cross_dialect_exceptions':manifest['owner_approved_cross_dialect_exception_ids'],
        'actual_model_calls':0,'license_card':lock['license'],'upstream_database_licenses':'Not exhaustively audited; keep database payloads local',
        'publisher_execution_claim_is_not_our_validation':True,'semantic_ground_truth_revalidated':False,
        'sqlglot_version':__import__('sqlglot').__version__}
    (output/'inventory.json').write_text(json.dumps(report,indent=2)+'\n')
    (output/'download-lock.json').write_text(json.dumps(lock,indent=2)+'\n')
    return report


if __name__=='__main__':
    p=argparse.ArgumentParser();p.add_argument('--state',type=Path,required=True);p.add_argument('--output',type=Path,required=True);p.add_argument('--download',action='store_true');a=p.parse_args()
    report=prepare(a.state,a.output,a.download)
    print(json.dumps(report,indent=2))
