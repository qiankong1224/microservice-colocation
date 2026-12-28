"""Independent PostgreSQL fixture and integer reference from original sales data."""
import json
import statistics
from task7_data import PRODUCTS,ORDERS,ITEMS

COPIES=500
QUERIES={
 'aggregate':"SELECT o.region, SUM(i.quantity::bigint*i.unit_price_cents)::bigint, COUNT(*)::integer FROM sales.orders o JOIN sales.order_items i USING(order_id) WHERE o.status='completed' GROUP BY o.region ORDER BY o.region",
 'row_analysis':"SELECT o.order_id,o.day::text,o.region,p.name,i.quantity,i.unit_price_cents,i.quantity::bigint*i.unit_price_cents FROM sales.orders o JOIN sales.order_items i USING(order_id) JOIN sales.products p USING(product_id) WHERE o.status='completed' ORDER BY o.order_id,i.product_id"}


def quote(value):
    if type(value) is int:return str(value)
    return "'"+str(value).replace("'","''")+"'"


def seed_sql():
    values=lambda rows:','.join('('+','.join(map(quote,row))+')' for row in rows)
    return f"""CREATE SCHEMA sales;
CREATE TABLE sales.products(product_id integer PRIMARY KEY,name text NOT NULL);
CREATE TABLE sales.orders(order_id integer PRIMARY KEY,day date NOT NULL,region text NOT NULL,status text NOT NULL);
CREATE TABLE sales.order_items(order_id integer REFERENCES sales.orders,product_id integer REFERENCES sales.products,quantity integer NOT NULL,unit_price_cents integer NOT NULL,PRIMARY KEY(order_id,product_id));
INSERT INTO sales.products VALUES {values(PRODUCTS)};
INSERT INTO sales.orders SELECT b.id+100*c,b.day::date,b.region,b.status FROM (VALUES {values(ORDERS)}) b(id,day,region,status) CROSS JOIN generate_series(0,{COPIES-1}) c;
INSERT INTO sales.order_items SELECT b.id+100*c,b.pid,b.qty,b.price FROM (VALUES {values(ITEMS)}) b(id,pid,qty,price) CROSS JOIN generate_series(0,{COPIES-1}) c;
ANALYZE sales.orders;ANALYZE sales.order_items;ANALYZE sales.products;
"""


def reference(load):
    if load not in QUERIES:raise ValueError('Unknown fixed workload')
    orders={r[0]:r for r in ORDERS};products=dict(PRODUCTS)
    rows=[]
    for copy in range(COPIES):
        for oid,pid,qty,price in ITEMS:
            order=orders[oid]
            if order[3]=='completed':rows.append([oid+copy*100,order[1],order[2],products[pid],qty,price,qty*price])
    regions={}
    for row in rows:
        item=regions.setdefault(row[2],{'revenue_cents':0,'line_count':0});item['revenue_cents']+=row[6];item['line_count']+=1
    if load=='aggregate':return {'regions':regions}
    revenues=sorted(r[6] for r in rows);lower,remainder=divmod((len(revenues)-1)*95,100)
    p95=revenues[lower]+(revenues[min(lower+1,len(revenues)-1)]-revenues[lower])*remainder/100
    return {'regions':regions,'line_count':len(rows),'total_revenue_cents':sum(revenues),
            'mean_revenue_cents':round(sum(revenues)/len(rows),6),'median_revenue_cents':float(statistics.median(revenues)),
            'p95_revenue_cents':float(p95),'high_value_line_count':sum(v>p95 for v in revenues)}
