"""Constrained tools executed in AX sandboxes; never evaluate model Python/shell."""
from contextlib import closing
from pathlib import Path
import sqlite3
import time

from task7_data import SCHEMA

ROLES = ('coordinator', 'sql', 'analysis', 'report')


def tool_definition(role):
    definitions = {
        'coordinator': ('plan_workflow', 'Plan SQL extraction, Python aggregation and report in that order.',
            {'steps': {'type':'array','items':{'type':'object','properties':{
                'role':{'type':'string','enum':['sql','analysis','report']},
                'instruction':{'type':'string'}},'required':['role','instruction'],'additionalProperties':False}}}),
        'sql': ('query_sales', 'Execute one read-only SELECT on the synthetic sales database. ' + SCHEMA,
                {'sql':{'type':'string'}}),
        'analysis': ('aggregate_rows', 'Sum integer cents per group using the Python analysis tool.',
                     {'group_column':{'type':'string','enum':['group_key']},
                      'value_column':{'type':'string','enum':['revenue_cents']}}),
        'report': ('publish_report', 'Publish verified revenue facts only. Select a title and format; do not invent order counts, ratios, or free-text factual claims.',
                   {'title':{'type':'string','enum':['销售营收分析报告','营收汇总报告']},
                    'format':{'type':'string','enum':['table','list']},
                    'metrics_cents':{'type':'object','additionalProperties':{'type':'integer'}},
                    'top_group':{'type':'string'},'total_cents':{'type':'integer'}}),
    }
    name, description, properties = definitions[role]
    return {'type':'function','function':{'name':name,'description':description,
            'parameters':{'type':'object','properties':properties,
                          'required':list(properties),'additionalProperties':False}}}


def readonly_query(database, sql):
    if not isinstance(sql, str) or not 1 <= len(sql) <= 6000:
        raise ValueError('Invalid SQL length')
    started = time.monotonic()
    allowed_tables = {'orders','products','order_items'}
    allowed_functions = {'sum','count','date','round','coalesce','strftime','min','max','abs'}
    def authorizer(action, arg1, arg2, db, source):
        if action == sqlite3.SQLITE_SELECT:
            return sqlite3.SQLITE_OK
        if action == sqlite3.SQLITE_READ and arg1 in allowed_tables:
            return sqlite3.SQLITE_OK
        if action == sqlite3.SQLITE_FUNCTION and (arg2 or '').lower() in allowed_functions:
            return sqlite3.SQLITE_OK
        return sqlite3.SQLITE_DENY
    uri = Path(database).resolve().as_uri() + '?mode=ro'
    with closing(sqlite3.connect(uri, uri=True, timeout=1)) as c:
        c.execute('PRAGMA query_only=ON')
        c.set_authorizer(authorizer)
        c.set_progress_handler(lambda: int(time.monotonic()-started > 1), 1000)
        cursor = c.execute(sql)
        if [col[0] for col in cursor.description or []] != ['group_key','revenue_cents']:
            raise ValueError('SQL must return group_key,revenue_cents in that order')
        rows = cursor.fetchmany(201)
        if not 1 <= len(rows) <= 200:
            raise ValueError('Expected 1..200 line items')
        result = []
        for group, value in rows:
            if not isinstance(group, str) or not group or type(value) is not int or value < 0:
                raise ValueError('Expected string group and nonnegative integer cents')
            result.append({'group_key':group, 'revenue_cents':value})
        return result


def aggregate(rows, arguments):
    if arguments != {'group_column':'group_key','value_column':'revenue_cents'}:
        raise ValueError('Unsupported analysis tool parameters')
    if not isinstance(rows, list) or not 1 <= len(rows) <= 200:
        raise ValueError('Invalid analysis input')
    totals = {}
    for row in rows:
        if set(row) != {'group_key','revenue_cents'} or type(row['revenue_cents']) is not int:
            raise ValueError('Invalid line item')
        totals[row['group_key']] = totals.get(row['group_key'], 0) + row['revenue_cents']
    ordered = sorted(totals, key=lambda k: (-totals[k], k))
    return {'metrics_cents':{k:totals[k] for k in ordered},
            'top_group':ordered[0], 'total_cents':sum(totals.values())}


def execute_tool(role, arguments, context, database=None):
    expected = tool_definition(role)['function']['parameters']['required']
    if not isinstance(arguments, dict) or set(arguments) != set(expected):
        raise ValueError('Tool parameters differ from schema')
    if role == 'coordinator':
        steps = arguments['steps']
        if not isinstance(steps, list) or len(steps) != 3 or any(not isinstance(s,dict) for s in steps):
            raise ValueError('Need three workflow steps')
        if [s.get('role') for s in steps] != ['sql','analysis','report']:
            raise ValueError('Invalid workflow dependency order')
        if any(set(s) != {'role','instruction'} or not isinstance(s['instruction'],str)
               or not s['instruction'].strip() or len(s['instruction']) > 2000 for s in steps):
            raise ValueError('Invalid step instruction')
        return arguments
    if role == 'sql':
        return readonly_query(database, arguments['sql'])
    if role == 'analysis':
        return aggregate(context['rows'], arguments)
    metrics = arguments['metrics_cents']
    if not isinstance(metrics,dict) or not metrics or any(not isinstance(k,str) or type(v) is not int or v < 0 for k,v in metrics.items()):
        raise ValueError('Report amounts must be integer cents')
    if type(arguments['total_cents']) is not int or not isinstance(arguments['top_group'],str):
        raise ValueError('Invalid total or top-group type')
    facts = {k:arguments[k] for k in ('metrics_cents','top_group','total_cents')}
    if facts != context['analysis']:
        raise ValueError('Model report facts differ from actual analysis tool output')
    if arguments['title'] not in ('销售营收分析报告','营收汇总报告') or arguments['format'] not in ('table','list'):
        raise ValueError('Unsupported report title/format; unverified prose is not publishable')
    case = context['case']
    dimension = {'region':'区域','product':'产品','day':'日期'}[case['dimension']]
    lines = ['# '+arguments['title'],'',
             f'统计范围：{case["start"]} 至 {case["end"]}（含首尾），按{dimension}汇总。',
             '仅计入已完成订单，排除取消订单；营收按实际成交单价乘数量计算。金额以整数分计算，下方以元展示。','']
    def money(cents):
        return f'{cents//100}.{cents%100:02d}'
    metrics = context['analysis']['metrics_cents']
    if arguments['format'] == 'table':
        lines += ['| 分组 | 营收（元） |','|---|---:|']
        lines += [f'| {k} | {money(v)} |' for k,v in metrics.items()]
    else:
        lines += [f'- {k}：{money(v)} 元' for k,v in metrics.items()]
    lines += ['',f'合计：{money(facts["total_cents"])} 元。',
              f'最高分组：{facts["top_group"]}，营收 {money(metrics[facts["top_group"]])} 元。',
              '', '本报告仅发布已核验的营收字段；未测量订单笔数，不提供订单数、占比或经营因果判断。']
    return {**facts,'markdown':'\n'.join(lines)+'\n'}
