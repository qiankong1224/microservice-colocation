#!/usr/bin/env python3
"""Task 7: three-role analysis pipeline on Agent Executor (2026-12-01 run).

Each role runs as a separate sequential AX Task with its own gVisor sandbox.
This demonstrates functionality, not simultaneous placement or performance.
Role code and intermediate data are shipped into the sandbox as base64 so the
pipeline never depends on shared storage between roles.
"""
import argparse
import json
from ax_runtime import Session, add_arguments, terminate_on_signal

SQL = r'''
import csv, os, sqlite3, sys
rows = [
    ("2026-12-01","north","widget",120,3.50),
    ("2026-12-01","north","gadget",80,5.25),
    ("2026-12-01","south","widget",200,3.50),
    ("2026-12-01","south","gizmo",60,9.00),
    ("2026-12-02","north","widget",150,3.50),
    ("2026-12-02","south","gadget",90,5.25),
    ("2026-12-02","east","gizmo",40,9.00),
]
db = "/tmp/sales.db"
if os.path.exists(db): os.remove(db)
con = sqlite3.connect(db); cur = con.cursor()
cur.execute("CREATE TABLE sales(day TEXT, region TEXT, product TEXT, qty INT, price REAL)")
cur.executemany("INSERT INTO sales VALUES (?,?,?,?,?)", rows); con.commit()
cur.execute("SELECT day, region, product, qty, price FROM sales ORDER BY day, region")
w = csv.writer(sys.stdout)
for r in cur.fetchall(): w.writerow(r)
con.close()
'''

ANALYSIS = r'''
import csv, json, sys
rows = list(csv.reader(open(sys.argv[1])))
by_region, by_product, total = {}, {}, 0.0
for day, region, product, qty, price in rows:
    rev = int(qty) * float(price)
    total += rev
    by_region[region] = by_region.get(region, 0.0) + rev
    by_product[product] = by_product.get(product, 0.0) + rev
print(json.dumps({"total_revenue": round(total, 2),
                  "by_region": {k: round(v, 2) for k, v in sorted(by_region.items())},
                  "by_product": {k: round(v, 2) for k, v in sorted(by_product.items())}}))
'''

REPORT = r'''
import json, sys
d = json.load(open(sys.argv[1]))
lines = ["# Sales report", "", "Total revenue: %.2f" % d["total_revenue"], "",
         "| region | revenue |", "|---|---|"]
lines += ["| %s | %.2f |" % (k, v) for k, v in d["by_region"].items()]
lines += ["", "| product | revenue |", "|---|---|"]
lines += ["| %s | %.2f |" % (k, v) for k, v in d["by_product"].items()]
print("\n".join(lines))
'''



def stage(session, name, code, infile_data=None):
    task = session.task(name)
    try:
        session.upload(task, 'stage.py', code)
        args = ['python3', '/tmp/stage.py']
        if infile_data is not None:
            session.upload(task, 'input.txt', infile_data)
            args.append('/tmp/input.txt')
        return session.ax('ssh', task, '--', *args, timeout=120)
    finally:
        session.release(task)


def main(argv=None):
    parser = argparse.ArgumentParser(description='Fixed three-role AX pipeline; no LLM calls')
    add_arguments(parser)
    args = parser.parse_args(argv)
    # Sequential stages are a functional demo, never a placement performance comparison.
    if args.layout != 'local':
        parser.error('The sequential functional demo uses --layout local')
    with terminate_on_signal(), Session(args) as session:
        sql = stage(session, 'sql', SQL)
        analysis = stage(session, 'analysis', ANALYSIS, sql)
        summary = json.loads(analysis)
        if summary['total_revenue'] != 3437.5:
            raise ValueError('Golden revenue check failed')
        report = stage(session, 'report', REPORT, analysis)
        if 'Total revenue: 3437.50' not in report:
            raise ValueError('Report golden check failed')
        (session.out / 'report.md').write_text(report)
        print(report)


if __name__ == '__main__':
    main()
