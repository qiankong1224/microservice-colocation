"""Nine-actor branched workflow and exact balanced-placement planning.

This is a separate workload from the historical four-role Task8 experiment.
Large messages contain real generated SQL rows, never arbitrary padding.
"""
from collections import Counter
from contextlib import closing
import hashlib
import itertools
import json
import random
import sqlite3

from task7_data import CASES, PRODUCTS, ORDERS, ITEMS
from task7_tools import aggregate, execute_tool

BRANCHES=tuple(c['id'] for c in CASES)
ROLES=('coordinator',*[role+'_'+branch for branch in BRANCHES for role in ('sql','analysis')],'report','validator')


def create_database(path,copies):
    if type(copies) is not int or not 1<=copies<=100 or path.exists():
        raise ValueError('Fresh database and 1..100 fixture copies required')
    with closing(sqlite3.connect(path)) as db:
        db.executescript('''CREATE TABLE orders(order_id INTEGER PRIMARY KEY, day TEXT, region TEXT, status TEXT);
CREATE TABLE products(product_id INTEGER PRIMARY KEY,name TEXT);
CREATE TABLE order_items(order_id INTEGER,product_id INTEGER,quantity INTEGER,unit_price_cents INTEGER);''')
        db.executemany('INSERT INTO products VALUES (?,?)',PRODUCTS)
        for copy in range(copies):
            offset=copy*len(ORDERS)
            db.executemany('INSERT INTO orders VALUES (?,?,?,?)',[(oid+offset,*rest) for oid,*rest in ORDERS])
            db.executemany('INSERT INTO order_items VALUES (?,?,?,?)',[(oid+offset,*rest) for oid,*rest in ITEMS])
        db.commit()
    path.chmod(0o400)


def query(database,sql):
    # Keep the original authorizer/row cap intact for historical workflows.
    if not isinstance(sql,str) or not 1<=len(sql)<=6000:raise ValueError('Invalid SQL')
    allowed_tables={'orders','products','order_items'}
    def authorize(action,arg1,arg2,db,source):
        if action==sqlite3.SQLITE_SELECT:return sqlite3.SQLITE_OK
        if action==sqlite3.SQLITE_READ and arg1 in allowed_tables:return sqlite3.SQLITE_OK
        return sqlite3.SQLITE_DENY
    import time
    started=time.monotonic()
    with closing(sqlite3.connect(database.resolve().as_uri()+'?mode=ro',uri=True,timeout=1)) as db:
        db.execute('PRAGMA query_only=ON');db.set_authorizer(authorize)
        db.set_progress_handler(lambda:int(time.monotonic()-started>2),1000)
        cursor=db.execute(sql)
        if [c[0] for c in cursor.description or []]!=['group_key','revenue_cents']:raise ValueError('Invalid columns')
        rows=cursor.fetchmany(2201)
    if not 1<=len(rows)<=2200:raise ValueError('Bounded line-item result required')
    if any(not isinstance(k,str) or not k or type(v) is not int or v<0 for k,v in rows):raise ValueError('Invalid rows')
    return [{'group_key':k,'revenue_cents':v} for k,v in rows]


def analyze(rows):
    # Deterministic aggregation of all actual rows, retaining existing strict tool.
    if not isinstance(rows,list) or not 1<=len(rows)<=2200:raise ValueError('Invalid row count')
    partial=[aggregate(rows[i:i+200],{'group_column':'group_key','value_column':'revenue_cents'}) for i in range(0,len(rows),200)]
    merged=[{'group_key':k,'revenue_cents':v} for part in partial for k,v in part['metrics_cents'].items()]
    return aggregate(merged,{'group_column':'group_key','value_column':'revenue_cents'})


def row_digest(rows):return hashlib.sha256(json.dumps(rows,sort_keys=True,separators=(',',':')).encode()).hexdigest()


def build_plan(messages,profile_run_id,copies):
    from task8_plan import transport_score, score
    graph={}
    for m in messages:
        a,b=m['source'],m['destination'];size=m['message_bytes']
        if a not in ROLES or b not in ROLES or a==b or type(size) is not int or size<=0:raise ValueError('Invalid communication profile')
        e=graph.setdefault((a,b),{'messages':0,'envelope_bytes':0});e['messages']+=1;e['envelope_bytes']+=size
    if not graph:raise ValueError('Missing measured graph')
    candidates=[]
    for node1_roles in itertools.combinations(ROLES,5):
        placement={r:('node1' if r in node1_roles else 'node2') for r in ROLES}
        candidates.append({'placement':placement,**score(graph,placement),**transport_score(graph,placement,{},'node1','node1')})
    by_cut=min(candidates,key=lambda c:(c['cross_actor_envelope_bytes'],tuple(c['placement'][r] for r in ROLES)))
    by_path=min(candidates,key=lambda c:(c['estimated_private_application_bytes'],c['cross_actor_envelope_bytes'],tuple(c['placement'][r] for r in ROLES)))
    stage={r:('node1' if r in ('coordinator','validator') or r.startswith('sql_') else 'node2') for r in ROLES}
    shuffled=list(ROLES);random.Random(1208).shuffle(shuffled)
    random_layout={r:('node1' if r in shuffled[:5] else 'node2') for r in ROLES}
    def entry(p):return {'placement':p,**score(graph,p),**transport_score(graph,p,{},'node1','node1')}
    return {'schema_version':1,'actor_count':9,'capacities':{'node1':5,'node2':4},'fixture_copies':copies,
        'source_run_id':profile_run_id,'source_mode':'scripted','objective':'profiled application bytes; fixed node1 egress and relay; not a latency prediction',
        'feasible_assignments':len(candidates),'strategies':{'staged':entry(stage),'balanced_random':entry(random_layout),
        'actor_cut':by_cut,'transport_aware':by_path},'graph':[{'source':a,'destination':b,**v} for (a,b),v in sorted(graph.items())],
        'candidates':candidates,'actual_wire_traffic':False}


def validate_roles(roles, capacities=None):
    capacities = capacities or {'node1':5,'node2':4}
    permitted = ({'node1':5,'node2':4}, {f'node{i}': (1 if i==1 else 2) for i in range(1,6)})
    if capacities not in permitted or set(roles)!=set(ROLES) or Counter(roles.values())!=Counter(capacities):
        raise ValueError('Exactly nine declared roles and the explicit frozen node capacity required')
