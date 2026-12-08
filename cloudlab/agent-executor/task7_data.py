"""Small reproducible synthetic sales database. No expected answers in sandbox code."""
import sqlite3
from contextlib import closing

PRODUCTS = [(1, 'widget'), (2, 'gadget'), (3, 'gizmo'), (4, 'adapter')]
ORDERS = [
    (1,'2026-12-01','north','completed'), (2,'2026-12-01','south','completed'),
    (3,'2026-12-02','north','completed'), (4,'2026-12-02','south','completed'),
    (5,'2026-12-02','east','completed'), (6,'2026-12-03','west','completed'),
    (7,'2026-12-03','north','cancelled'), (8,'2026-12-03','east','completed'),
    (9,'2026-12-03','south','completed'), (10,'2026-12-04','west','completed'),
    (11,'2026-12-04','north','completed'), (12,'2026-12-04','east','cancelled'),
    (13,'2026-12-05','south','completed'), (14,'2026-12-05','north','completed'),
    (15,'2026-12-05','west','completed'),
]
# order_id, product_id, quantity, actual unit price in integer cents
ITEMS = [(1,1,120,350),(1,2,80,525),(2,1,200,350),(2,3,60,900),
         (3,1,150,350),(4,2,90,525),(5,3,40,900),(6,4,5,1200),(6,1,10,350),
         (7,3,1000,900),(8,2,4,525),(8,4,2,1200),(9,1,20,350),
         (10,3,3,900),(10,4,1,1200),(11,2,2,525),(11,1,1,350),
         (12,4,50,1200),(13,4,4,1200),(14,3,1,900),(15,1,7,350),(15,2,3,525)]
CASES = [
    {'id':'region','dimension':'region','start':'2026-12-01','end':'2026-12-03',
     'question':'统计2026年12月1日至3日（含首尾）已完成订单中，各区域的销售营收，指出最高的区域。排除取消订单，按实际成交单价乘数量计算。'},
    {'id':'product','dimension':'product','start':'2026-12-01','end':'2026-12-05',
     'question':'统计2026年12月1日至5日（含首尾）已完成订单中，各产品的销售营收，指出最高的产品。排除取消订单，按实际成交单价乘数量计算。'},
    {'id':'day','dimension':'day','start':'2026-12-01','end':'2026-12-05',
     'question':'统计2026年12月1日至5日（含首尾）每天已完成订单的销售营收，指出营收最高的日期。排除取消订单，按实际成交单价乘数量计算。'},
]
SCHEMA = '''orders(order_id INTEGER PRIMARY KEY, day TEXT YYYY-MM-DD, region TEXT, status TEXT completed|cancelled);
products(product_id INTEGER PRIMARY KEY, name TEXT);
order_items(order_id INTEGER, product_id INTEGER, quantity INTEGER, unit_price_cents INTEGER).
Join order_items.order_id = orders.order_id; order_items.product_id = products.product_id.
Return line-item rows, exactly columns group_key (region OR product name OR day) and
revenue_cents (quantity * unit_price_cents, integer). Analysis agent performs aggregation.
'''


def create_database(path):
    if path.exists():
        raise FileExistsError('Use a fresh per-run database path')
    with closing(sqlite3.connect(path)) as c:
        c.executescript('''CREATE TABLE orders(order_id INTEGER PRIMARY KEY, day TEXT, region TEXT, status TEXT);
CREATE TABLE products(product_id INTEGER PRIMARY KEY, name TEXT);
CREATE TABLE order_items(order_id INTEGER, product_id INTEGER, quantity INTEGER, unit_price_cents INTEGER);''')
        c.executemany('INSERT INTO orders VALUES (?,?,?,?)', ORDERS)
        c.executemany('INSERT INTO products VALUES (?,?)', PRODUCTS)
        c.executemany('INSERT INTO order_items VALUES (?,?,?,?)', ITEMS)
        c.commit()
    path.chmod(0o400)
