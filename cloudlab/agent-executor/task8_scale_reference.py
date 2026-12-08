"""Controller-only independent reference; never uploaded to actor sandboxes."""
from task7_data import CASES,PRODUCTS,ORDERS,ITEMS


def golden(copies):
    """Independent fixture arithmetic; no SQL or analysis-tool implementation."""
    orders={o[0]:o for o in ORDERS};products=dict(PRODUCTS);out={}
    for case in CASES:
        totals={};row_count=0
        for oid,pid,quantity,price in ITEMS:
            _,day,region,status=orders[oid]
            if status!='completed' or not case['start']<=day<=case['end']:continue
            key={'region':region,'day':day,'product':products[pid]}[case['dimension']]
            totals[key]=totals.get(key,0)+quantity*price*copies;row_count+=copies
        ordered=sorted(totals,key=lambda k:(-totals[k],k))
        out[case['id']]={'metrics_cents':{k:totals[k] for k in ordered},'top_group':ordered[0],
                         'total_cents':sum(totals.values()),'row_count':row_count}
    return out

