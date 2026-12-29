"""Online question/schema features and separately namespaced gold-SQL analysis.

No model calls. Online extraction has no SQL/answer/difficulty argument.
Schema mention counts are lexical estimates, not oracle schema links.
"""
from functools import lru_cache
import math
import re

import sqlglot
from sqlglot import exp

DIALECTS={'sqlite':'sqlite','postgresql':'postgres','mysql':'mysql'}
ROLES={'SQL','Analysis','Report','Quality','Coordinator'}
ONLINE_KEYS={'question_chars','question_words','question_numbers','schema_chars','table_count','column_count',
             'foreign_key_count','estimated_related_tables','estimated_related_columns','aggregation_markers',
             'comparison_markers','time_markers','condition_markers','agent_role','branch_count'}


def _words(text):return set(re.findall(r'[a-z]+',text.casefold()))


def _terms(name):
    return {w[:-1] if w.endswith('s') and len(w)>3 else w for w in _words(name) if len(w)>2}


@lru_cache(maxsize=64)
def schema_facts(schema,dialect='sqlite'):
    if not isinstance(schema,str) or len(schema)>2_000_000 or dialect not in DIALECTS:raise ValueError('Bounded known SQL schema required')
    tables=[];columns=[];foreign_keys=0
    for statement in sqlglot.parse(schema,read=DIALECTS[dialect]):
        if statement is None:continue
        if not isinstance(statement,exp.Create) or statement.kind.upper()!='TABLE':raise ValueError('Schema features accept CREATE TABLE declarations only')
        declaration=statement.this
        if not isinstance(declaration,exp.Schema) or not isinstance(declaration.this,exp.Table):raise ValueError('Explicit table schema required')
        name=declaration.this.name;tables.append(name)
        for column in declaration.expressions:
            if isinstance(column,exp.ColumnDef):columns.append((name,column.name))
        foreign_keys+=sum(1 for _ in statement.find_all(exp.ForeignKey))
        foreign_keys+=sum(1 for c in statement.find_all(exp.ColumnConstraint) if isinstance(c.kind,exp.Reference))
    if not tables or len(set(tables))!=len(tables):raise ValueError('Nonempty unique table definitions required')
    return {'tables':tuple(tables),'columns':tuple(columns),'foreign_key_count':foreign_keys}


def online_features(*,question,schema,agent_role,branch_count,dialect='sqlite'):
    if not isinstance(question,str) or len(question)>100_000 or agent_role not in ROLES or type(branch_count) is not int or not 1<=branch_count<=64:raise ValueError('Bounded question/role/branch context required')
    facts=schema_facts(schema,dialect);words=_words(question);terms=_terms(question)
    def count(markers):return len(words&set(markers))
    return {'question_chars':len(question),'question_words':len(re.findall(r'\b\w+\b',question)),
            'question_numbers':len(re.findall(r'\b\d+(?:\.\d+)?\b',question)),
            'schema_chars':len(schema),'table_count':len(facts['tables']),'column_count':len(facts['columns']),
            'foreign_key_count':facts['foreign_key_count'],
            'estimated_related_tables':sum(bool(_terms(name)&terms) for name in facts['tables']),
            'estimated_related_columns':sum(bool(_terms(name)&terms) for _,name in facts['columns']),
            'aggregation_markers':count(('sum','total','average','mean','count','many','maximum','minimum','highest','lowest','percentage','ratio','median')),
            'comparison_markers':count(('above','below','higher','lower','greater','less','more','most','least','compare','exceed')),
            'time_markers':count(('day','days','date','dates','month','months','year','years','before','after','during','between','earliest','latest')),
            'condition_markers':count(('and','or','if','whose','where','with','without','between','excluding','include','only')),
            'agent_role':agent_role,'branch_count':branch_count}


def validate_online(features):
    if not isinstance(features,dict) or set(features)!=ONLINE_KEYS:raise ValueError('Exact online feature contract required; gold SQL/answers/labels are forbidden')
    if features['agent_role'] not in ROLES:raise ValueError('Unknown role')
    for key,value in features.items():
        if key=='agent_role':continue
        if type(value) is not int or value<0:raise ValueError('Finite nonnegative integer feature required')
    if not 1<=features['branch_count']<=64:raise ValueError('Branch bound')
    return features


def offline_gold_features(sql,dialect='sqlite'):
    if dialect not in DIALECTS or not isinstance(sql,str) or len(sql)>100_000:raise ValueError('Bounded known SQL required')
    statements=sqlglot.parse(sql,read=DIALECTS[dialect])
    if len(statements)!=1 or statements[0] is None:raise ValueError('One gold query required')
    tree=statements[0]
    if not isinstance(tree,exp.Query):raise ValueError('SELECT/query-only corpus expected')
    selections=list(tree.find_all(exp.Select));depth=0
    for node in selections:
        parent=node.parent;value=0
        while parent is not None:
            value+=isinstance(parent,exp.Select);parent=parent.parent
        depth=max(depth,value)
    aggregates={'SUM','COUNT','AVG','MIN','MAX','GROUP_CONCAT','STRING_AGG','ARRAY_AGG','JSON_AGG','STDDEV','VARIANCE'}
    return {'gt_join_count':sum(1 for _ in tree.find_all(exp.Join)),
            'gt_select_ancestor_depth':depth,'gt_subquery_count':sum(1 for _ in tree.find_all(exp.Subquery)),
            'gt_cte_count':sum(1 for _ in tree.find_all(exp.CTE)),
            'gt_aggregate_count':sum(1 for node in tree.find_all(exp.Func) if node.sql_name().upper() in aggregates),
            'gt_window_count':sum(1 for _ in tree.find_all(exp.Window)),
            'gt_table_count':len({t.sql(dialect=DIALECTS[dialect]) for t in tree.find_all(exp.Table)}),
            'gt_sql_chars':len(sql)}
