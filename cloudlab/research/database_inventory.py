"""Inspect downloaded database metadata only, never restore PostgreSQL dumps."""
import argparse
import hashlib
import json
from pathlib import Path
import sqlite3


def inspect(state,output):
    lock=json.loads((state/'oci-current/lock.json').read_text())
    if lock['status']!='completed' or len(lock['sqlite_files'])!=11 or len(lock['postgres_dump_files'])!=11:raise ValueError('Complete pinned database payloads required')
    schemas=json.loads((state/'hf/schemas/sqlite.json').read_text());sqlite=[];pg=[]
    try:
        from .routing_features import schema_facts
    except ImportError:
        from routing_features import schema_facts
    for database,info in sorted(lock['sqlite_files'].items()):
        path=Path(info['path']);before=hashlib.sha256(path.read_bytes()).hexdigest()
        if before!=info['sha256']:raise ValueError('SQLite payload changed')
        with sqlite3.connect(path.resolve().as_uri()+'?mode=ro&immutable=1',uri=True) as connection:
            connection.execute('PRAGMA query_only=ON')
            tables=sorted(r[0] for r in connection.execute("SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'"))
            expected=sorted(schema_facts(schemas[database])['tables'])
            if tables!=expected:raise ValueError('Actual SQLite tables differ from pinned schema: '+database)
            sqlite.append({'database_id':database,'bytes':info['bytes'],'sha256':before,'table_count':len(tables),
                'table_names_match_pinned_schema':True,'application_id':connection.execute('PRAGMA application_id').fetchone()[0],
                'user_version':connection.execute('PRAGMA user_version').fetchone()[0],
                'source_manifest_digest':info['source_manifest_digest'],'payload_layer_digest':info['layer_digest']})
        if hashlib.sha256(path.read_bytes()).hexdigest()!=before:raise ValueError('Read-only inspection changed database')
    for item in lock['postgres_dump_files']:
        path=Path(item['path'])
        if hashlib.sha256(path.read_bytes()).hexdigest()!=item['sha256']:raise ValueError('PostgreSQL dump changed')
        with path.open('rb') as file:header=file.read(512)
        if not header.startswith(b'PGDMP'):raise ValueError('PostgreSQL custom dump header required')
        # Report only the explicit header match, not inferred restored DB state.
        pg.append({'database_id':Path(item['archive_member']).stem,'bytes':item['bytes'],'sha256':item['sha256'],
                   'custom_dump_format':'.'.join(str(n) for n in header[5:8]),
                   'header_contains_postgresql_14_12':b'14.12 (Debian 14.12-1.pgdg120+1)' in header,'restored':False})
    if {p['database_id'] for p in pg}!=set(lock['sqlite_files']):raise ValueError('Dump database inventory mismatch')
    images={dialect:{db:{k:image[k] for k in ('repository','tag','index_digest','manifest_digest','config_digest','architecture','os','declared_versions')} for db,image in group.items()} for dialect,group in lock['images'].items()}
    report={'status':'verified_payloads','sqlite':sqlite,'postgresql_dumps':pg,'images':images,
            'sqlite_runtime_version':sqlite3.sqlite_version,'sqlite_internal_schema_versions_are_not_release_ids':True,
            'postgresql_image_declared_version':lock['images']['postgresql']['toxicology']['declared_versions'],
            'postgresql_restored_and_executed':False,'containers_executed':0,'actual_model_calls':0}
    with output.open('x') as file:json.dump(report,file,indent=2);file.write('\n')
    return report


if __name__=='__main__':
    p=argparse.ArgumentParser();p.add_argument('--state',type=Path,required=True);p.add_argument('--output',type=Path,required=True);a=p.parse_args()
    r=inspect(a.state,a.output);print(json.dumps({'sqlite':len(r['sqlite']),'postgresql_dumps':len(r['postgresql_dumps']),'status':r['status']}))
